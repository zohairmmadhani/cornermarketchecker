"""
Step 4 - Assemble national layers, per-county need ranking, payer talking
points, target-state ranking, and per-state map files.

Outputs:
  web/data/summary.json              national + per-state stats, sources, targets
  web/data/us_states.geojson         state outlines (context + dropdown)
  web/data/states/<ST>.json          pins + hexes + counties + talking points
  data/processed/vulnerable_export.csv   national GTM list
"""
from __future__ import annotations
import json
import os
import numpy as np
import h3
import polars as pl
import config as C
import reference

EARTH_MI = 3958.7561


# --------------------------------------------------------------------------
# loading / positioning
# --------------------------------------------------------------------------
def load_pins() -> pl.DataFrame:
    vuln = pl.read_parquet(os.path.join(C.PROC_DIR, "vulnerable_pcps.parquet"))
    decay = pl.read_parquet(os.path.join(C.PROC_DIR, "volume_decay.parquet")).select(
        "NPI", "benes_base", "benes_latest", "benes_pct_change",
        "srvcs_pct_change", "winddown_status", "is_winddown")
    geo = pl.read_parquet(os.path.join(C.PROC_DIR, "geocodes.parquet")).with_columns(
        pl.col("addr_key").cast(pl.UInt32, strict=False))
    xwalk = reference.zcta_county().select(
        pl.col("zcta").alias("zip5"), "county_fips", "county_name")
    pins = (vuln.join(decay, on="NPI", how="left")
                .join(geo, on="addr_key", how="left")
                .join(xwalk, on="zip5", how="left"))
    # County: the one the geocoder returned for the street address, when it
    # is in the doctor's own state; otherwise the county holding most of the
    # ZIP code's residents.
    names = reference.county_names()
    st_fips = {v: k for k, v in C.STATE_FIPS.items()}
    if "geo_county_fips" in pins.columns:
        ok = (pl.col("geo_county_fips").is_not_null()
              & pl.col("geo_county_fips").is_in(list(names))
              & (pl.col("geo_county_fips").str.slice(0, 2)
                 == pl.col("state").replace_strict(st_fips, default="")))
        pins = pins.with_columns(
            pl.when(ok).then(pl.col("geo_county_fips")).otherwise(pl.col("county_fips")).alias("county_fips"))
        pins = pins.with_columns(
            pl.col("county_fips").replace_strict(names, default=None).alias("county_name"))
    pins = pins.with_columns(pl.col("is_winddown").fill_null(False))
    return pins.filter(pl.col("lat").is_not_null() & pl.col("lon").is_not_null())


def supply_and_pop():
    cents = reference.zcta_centroids().select("zcta", "lat", "lon")
    pop = reference.zcta_population()
    xwalk = reference.zcta_county().select("zcta", "county_fips", "county_name", "state")
    pop_pts = (cents.join(pop, on="zcta", how="inner")
                    .join(xwalk, on="zcta", how="left")
                    .filter(pl.col("population") > 0))
    by_zip = pl.read_parquet(os.path.join(C.PROC_DIR, "active_by_zip.parquet"))
    supply_pts = (by_zip.join(reference.zip_points(), left_on="zip5", right_on="zcta", how="inner")
                        .join(xwalk, left_on="zip5", right_on="zcta", how="left"))
    return supply_pts, pop_pts


# --------------------------------------------------------------------------
# per-pin saturation (numpy, bbox-prefiltered haversine)
# --------------------------------------------------------------------------
def _hav(lat1, lon1, lat2, lon2):
    p = np.pi / 180.0
    a = (0.5 - np.cos((lat2 - lat1) * p) / 2
         + np.cos(lat1 * p) * np.cos(lat2 * p) * (1 - np.cos((lon2 - lon1) * p)) / 2)
    return 2 * EARTH_MI * np.arcsin(np.sqrt(a))


def saturation(pins: pl.DataFrame, supply_pts: pl.DataFrame, pop_pts: pl.DataFrame):
    R = C.CATCHMENT_RADIUS_MI
    s_lat = supply_pts["lat"].to_numpy(); s_lon = supply_pts["lon"].to_numpy()
    s_cnt = supply_pts["active_pcps"].to_numpy()
    p_lat = pop_pts["lat"].to_numpy(); p_lon = pop_pts["lon"].to_numpy()
    p_pop = pop_pts["population"].to_numpy()
    dlat = R / 69.0 + 0.02
    nearby, catch = [], []
    for la, lo in zip(pins["lat"].to_numpy(), pins["lon"].to_numpy()):
        dlon = R / (69.0 * max(np.cos(la * np.pi / 180), 0.2)) + 0.02
        sm = (np.abs(s_lat - la) < dlat) & (np.abs(s_lon - lo) < dlon)
        if sm.any():
            d = _hav(la, lo, s_lat[sm], s_lon[sm])
            nearby.append(int(s_cnt[sm][d <= R].sum()))
        else:
            nearby.append(0)
        pm = (np.abs(p_lat - la) < dlat) & (np.abs(p_lon - lo) < dlon)
        if pm.any():
            d = _hav(la, lo, p_lat[pm], p_lon[pm])
            catch.append(int(p_pop[pm][d <= R].sum()))
        else:
            catch.append(0)
    nearby = [max(n - 1, 0) for n in nearby]  # exclude self
    per10k = [round(n / p * 10000, 2) if p > 0 else None for n, p in zip(nearby, catch)]
    return pins.with_columns(
        pl.Series("nearby_active_pcps", nearby),
        pl.Series("catchment_population", catch),
        pl.Series("pcps_per_10k", per10k),
    ).with_columns(
        (pl.col("nearby_active_pcps") < C.THIN_SUPPLY_THRESHOLD).alias("thin_local_supply")
    ).with_columns(
        pl.when(pl.col("is_winddown") & pl.col("thin_local_supply")).then(pl.lit("A"))
        .when(pl.col("is_winddown") | pl.col("thin_local_supply")).then(pl.lit("B"))
        .otherwise(pl.lit("C")).alias("priority_tier")
    )


# --------------------------------------------------------------------------
# county roll-up + need ranking
# --------------------------------------------------------------------------
def county_rollup(pins: pl.DataFrame, supply_pts, pop_pts) -> pl.DataFrame:
    cs = reference.county_supply()
    pins_cty = pins.group_by(["state", "county_fips", "county_name"]).agg(
        pl.len().alias("vulnerable"),
        pl.col("is_winddown").sum().alias("winddown"),
        (pl.col("priority_tier") == "A").sum().alias("tier_a"),
        pl.when(pl.col("is_winddown")).then(pl.col("benes_latest")).otherwise(0).sum().alias("medicare_at_risk"),
    )
    c = (pins_cty.join(cs, on="county_fips", how="left")
                 .with_columns(pl.col("active_pcps").fill_null(0), pl.col("population").fill_null(0)))
    return c


# --------------------------------------------------------------------------
# geojson helpers
# --------------------------------------------------------------------------
def _title(s): return (s or "").title()


def _round_coords(x, nd):
    if isinstance(x, (int, float)):
        return round(x, nd)
    if isinstance(x, list):
        return [_round_coords(v, nd) for v in x]
    return x


def _round_features(feats, nd=4):
    for f in feats:
        g = f.get("geometry")
        if g and "coordinates" in g:
            g["coordinates"] = _round_coords(g["coordinates"], nd)
    return feats


def pin_feature(r):
    name = f"{_title(r['first_name'])} {_title(r['last_name'])}".strip()
    pct = r["benes_pct_change"]
    band, band_label = decline_band(r["winddown_status"], pct)
    prov_pct = round(pct * 100, 1) if pct is not None else None
    lm = r.get("local_market_trend")
    # excess decline = how much steeper the provider fell than the local market
    excess = round(prov_pct - lm, 1) if (prov_pct is not None and lm is not None) else None
    # provider-specific if the provider fell clearly faster than its county market
    prov_specific = (excess is not None and excess <= -10) or r["winddown_status"] == "dropout_no_medicare"
    return {"type": "Feature",
            "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
            "properties": {
                "npi": r["NPI"], "name": name, "credential": r["credential"],
                "specialty": _title(r["pri_spec"]), "grad_year": r["grad_year"],
                "est_age": r["est_age"], "practice_type": r["practice_type"],
                "facility": r["facility_name"],
                "address": f"{_title(r['street1'])}, {_title(r['city'])}, {r['state']} {r['zip5']}",
                "city": _title(r["city"]), "state": r["state"], "zip": r["zip5"],
                "county": r["county_name"], "phone": r["phone"], "geo_source": r["geo_source"],
                "benes_base": r["benes_base"], "benes_latest": r["benes_latest"],
                "benes_pct_change": prov_pct,
                "winddown_status": r["winddown_status"], "is_winddown": bool(r["is_winddown"]),
                "nearby_active_pcps": r["nearby_active_pcps"],
                "catchment_population": r["catchment_population"],
                "pcps_per_10k": r["pcps_per_10k"],
                "thin_local_supply": bool(r["thin_local_supply"]),
                "decline_band": band, "band_label": band_label,
                "local_market_trend": lm, "excess_vs_market": excess,
                "provider_specific": bool(prov_specific),
                "priority_tier": r["priority_tier"]}}


def state_hexes(state, supply_pts, pop_pts) -> list[dict]:
    res = C.H3_RESOLUTION
    sp = supply_pts.filter(pl.col("state") == state)
    pp = pop_pts.filter(pl.col("state") == state)
    if pp.height == 0:
        return []
    def cell(df):
        return df.with_columns(pl.struct(["lat", "lon"]).map_elements(
            lambda s: h3.latlng_to_cell(s["lat"], s["lon"], res), return_dtype=pl.Utf8).alias("hex"))
    hp = cell(pp).group_by("hex").agg(pl.col("population").sum().alias("population"))
    hs = cell(sp).group_by("hex").agg(pl.col("active_pcps").sum().alias("pcp_count")) if sp.height else \
        pl.DataFrame(schema={"hex": pl.Utf8, "pcp_count": pl.Int64})
    hexes = hp.join(hs, on="hex", how="left").with_columns(pl.col("pcp_count").fill_null(0))
    feats = []
    for row in hexes.iter_rows(named=True):
        ring = [[lon, lat] for lat, lon in h3.cell_to_boundary(row["hex"])]
        ring.append(ring[0])
        feats.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]},
                      "properties": {"pcp_count": row["pcp_count"], "population": row["population"]}})
    return feats


# --------------------------------------------------------------------------
# talking points
# --------------------------------------------------------------------------
def talking_points(state, sp, counties) -> list[str]:
    name = C.STATE_NAMES[state]
    wind = sp.filter(pl.col("is_winddown"))
    n_vuln, n_wind = sp.height, wind.height
    tier_a = sp.filter(pl.col("priority_tier") == "A").height
    med_risk = int(wind["benes_latest"].fill_null(0).sum())
    # compliance hotspots: ZIPs with >=2 winding-down solo PCPs
    zc = (wind.group_by(["zip5", "city"]).agg(pl.len().alias("n"))
              .filter(pl.col("n") >= 2).sort("n", descending=True))
    comp_zip_n = zc.height
    top_zips = ", ".join(f"{_title(r['city'])} {r['zip5']}" for r in zc.head(3).iter_rows(named=True))
    short = counties.filter((pl.col("pcp_per_10k") < C.SHORTAGE_PCP_PER_10K)
                            & (pl.col("winddown") > 0)).sort("winddown", descending=True)
    top_short = ", ".join(r["county_name"] for r in short.head(3).iter_rows(named=True))
    # Facts only: every figure below comes from the data. No prices, rates or timelines.
    tp = []
    tp.append(
        f"**Doctors winding down:** {n_wind} of {n_vuln} solo PCPs age 66+ in {name}"
        + (f"; {comp_zip_n} ZIP code(s) have 2+ at once" + (f" ({top_zips})" if top_zips else "")
           if comp_zip_n else "") + ".")
    tp.append(f"**Medicare patients with those doctors:** {med_risk:,} (fee-for-service Medicare, CMS).")
    if top_short:
        tp.append(f"**Below the shortage line with doctors winding down:** {top_short}.")
    tp.append(f"**Thin local supply:** {tier_a} of the doctors winding down have fewer than "
              f"{C.THIN_SUPPLY_THRESHOLD} active PCPs within {C.CATCHMENT_RADIUS_MI:g} miles.")
    return tp


def all_county_supply() -> dict:
    """county FIPS -> {active PCPs, population, per-10k} for the choropleth + search."""
    out = {}
    for r in reference.county_supply().iter_rows(named=True):
        if r["county_fips"] is None:
            continue
        out[r["county_fips"]] = {"active": int(r["active_pcps"]), "pop": int(r["population"]),
                                 "per10k": r["pcp_per_10k"]}
    return out


def zip_to_county() -> dict:
    """zip5 -> county FIPS (national), for the clinic-site ZIP search."""
    zc = reference.zcta_county().select("zcta", "county_fips")
    return {r["zcta"]: r["county_fips"] for r in zc.iter_rows(named=True)
            if r["zcta"] and r["county_fips"]}


FIPS2 = {v: k for k, v in C.STATE_FIPS.items()}


def county_pcp_trend() -> dict:
    """
    county FIPS -> % change in FFS Medicare beneficiaries across ALL PCP
    physicians in the county (base->latest). This is the local-market
    baseline: fee-for-service volume falls everywhere as seniors shift to
    Medicare Advantage, so a solo doctor only counts as 'winding down' if
    their drop is steeper than this county trend.
    """
    ap = pl.read_parquet(os.path.join(C.PROC_DIR, "active_pcps.parquet"))
    xwalk = reference.zcta_county().select("zcta", "county_fips")
    ap = ap.join(xwalk, left_on="zip5", right_on="zcta", how="left")
    decay = pl.read_parquet(os.path.join(C.PROC_DIR, "volume_decay.parquet")) \
        .select("NPI", "benes_base", "benes_latest")
    g = (ap.join(decay, on="NPI", how="left")
           .group_by("county_fips")
           .agg(pl.col("benes_base").sum().alias("b"),
                pl.col("benes_latest").sum().alias("l"),
                pl.len().alias("n")))
    out = {}
    for r in g.iter_rows(named=True):
        if r["county_fips"] and r["b"]:
            out[r["county_fips"]] = round((r["l"] - r["b"]) / r["b"] * 100, 1)
    return out


# Decline bands: plain-language, criteria-visible replacement for A/B/C tiers.
def decline_band(status, pct_frac):
    if status == "dropout_no_medicare":
        return "stopped", "Stopped billing Medicare"
    if status == "insufficient_medicare_data" or pct_frac is None:
        return "nodata", "No Medicare data"
    if pct_frac <= -0.40:
        return "steep", "Steep decline (≥40% fewer)"
    if pct_frac <= -0.20:
        return "declining", "Declining (20–40% fewer)"
    if pct_frac < 0:
        return "slight", "Slight decline (<20%)"
    return "stable", "Stable or growing"


def payer_talking_points(payer, st, state_members, exposed, ec) -> list[str]:
    name = C.STATE_NAMES[st]
    top = ", ".join(f"{c['county'].replace(' County','')} ({c['members']:,} members, "
                    f"{c['winddown']} winding down)" for c in ec[:3])
    tp = [f"**{payer} exposure:** ~{state_members:,} {payer} Medicare Advantage members in {name}"
          + (f"; ~{exposed:,} live in counties where solo PCPs are winding down."
             if exposed else "; few sit in counties with active retirements yet.")]
    if top:
        tp.append(f"**Most exposed:** {top}.")
    if ec:
        tp.append(f"**Largest overlap for {payer}:** {ec[0]['county']} — "
                  f"{ec[0]['winddown']} solo PCPs winding down and {ec[0]['members']:,} {payer} members living in the county.")
    return tp


def build_state_payers(st, cty, cp_all, county_ma_tot) -> list[dict]:
    """Per major insurer in the state: members, exposed members, top exposed counties."""
    fips2 = FIPS2.get(st)
    if not fips2:
        return []
    cps = cp_all.filter(pl.col("county_fips").str.starts_with(fips2))
    if cps.height == 0:
        return []
    wd = cty.select("county_fips", "county_name", "winddown")
    cps = (cps.join(county_ma_tot, on="county_fips", how="left")
              .join(wd, on="county_fips", how="left")
              .with_columns(pl.col("winddown").fill_null(0)))
    sm = (cps.group_by("payer").agg(pl.col("members").sum().alias("state_members"))
             .sort("state_members", descending=True).head(10))
    exp = (cps.filter(pl.col("winddown") > 0).group_by("payer")
              .agg(pl.col("members").sum().alias("exposed")))
    exp_map = {r["payer"]: int(r["exposed"]) for r in exp.iter_rows(named=True)}
    out = []
    for r in sm.iter_rows(named=True):
        payer = r["payer"]
        exposed = exp_map.get(payer, 0)
        ec = (cps.filter((pl.col("payer") == payer) & (pl.col("winddown") > 0))
                 .with_columns((pl.col("members") / pl.col("ma_total") * 100).round(1).alias("share"))
                 .sort("members", descending=True).head(5))
        exposed_counties = [{"county": x["county_name"], "fips": x["county_fips"],
                             "members": int(x["members"]), "share": x["share"],
                             "winddown": int(x["winddown"])} for x in ec.iter_rows(named=True)]
        out.append({"name": payer, "state_members": int(r["state_members"]),
                    "exposed_members": exposed, "exposed_counties": exposed_counties,
                    "talking_points": payer_talking_points(payer, st, int(r["state_members"]),
                                                           exposed, exposed_counties)})
    return out


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
try:
    HC = json.load(open(os.path.join(C.PROC_DIR, "health_centres.json")))
except (OSError, ValueError):
    HC = {}


def main() -> None:
    pins = saturation(load_pins(), *supply_and_pop())
    cpt = county_pcp_trend()
    pins = pins.with_columns(
        pl.col("county_fips").replace_strict(cpt, default=None, return_dtype=pl.Float64)
        .alias("local_market_trend"))
    supply_pts, pop_pts = supply_and_pop()
    counties_all = county_rollup(pins, supply_pts, pop_pts)
    active_state = pl.read_parquet(os.path.join(C.PROC_DIR, "active_by_state.parquet"))
    pop_state = (reference.zcta_population().join(
        reference.zcta_county().select("zcta", "state"), on="zcta", how="left")
        .group_by("state").agg(pl.col("population").sum().alias("population")))

    print(f"[step4] pins positioned: {pins.height:,}")
    cp_all = reference.ct_regionize(pl.read_parquet(os.path.join(C.PROC_DIR, "county_payers.parquet")), "county_fips", "members")
    county_ma_tot = cp_all.group_by("county_fips").agg(pl.col("members").sum().alias("ma_total"))
    county_supply = all_county_supply()
    # Every county's largest Medicare Advantage insurers (five, plus up to ten with 1%+ share): [name, members, share of county MA %].
    ci = (cp_all.filter(pl.col("members") > 0).join(county_ma_tot, on="county_fips")
          .with_columns((pl.col("members") / pl.col("ma_total") * 100).round(1).alias("share"))
          .sort(["county_fips", "members"], descending=[False, True]))
    county_ins, county_ins_tot = {}, dict(county_ma_tot.iter_rows())
    for r in ci.iter_rows(named=True):
        lst = county_ins.setdefault(r["county_fips"], [])
        if len(lst) < 5 or (len(lst) < 10 and r["share"] >= 1):
            lst.append([r["payer"], int(r["members"]), r["share"]])
    us_counties = json.load(open(os.path.join(C.GEO_DIR, "us_counties.geojson")))
    counties_by_state: dict[str, list] = {}
    for f in us_counties["features"]:
        p = f["properties"]
        cs = county_supply.get(p.get("GEOID"), {})
        p["supply_per_10k"] = cs.get("per10k")
        p["active_pcps"] = cs.get("active", 0)
        p["population"] = cs.get("pop", 0)
        p["vulnerable"] = 0   # filled per-state below
        p["winddown"] = 0
        p["ma_members"] = int(county_ins_tot.get(p.get("GEOID"), 0))
        p["ins"] = county_ins.get(p.get("GEOID"), [])
        counties_by_state.setdefault(p["st"], []).append(f)

    RAW_KEYS = {"fe24", "te24", "bn", "ern", "man", "ffsn", "awvn24"}

    def state_rates(fips_list):
        """Whole-state rates: every county's counts added up, so big counties weigh in by size."""
        def tot(k):
            return sum(sig_c.get(cf, {}).get(k, 0) for cf in fips_list)
        def r(a, b, mult, nd=1):
            return round(a / b * mult, nd) if b else None
        act = sum(county_supply.get(cf, {}).get("active", 0) for cf in fips_list)
        pop = sum(county_supply.get(cf, {}).get("pop", 0) for cf in fips_list)
        return {"pcps_per_10k": r(act, pop, 1e4, 2), "awv24": r(tot("awvn24"), tot("ffsn"), 100),
                "er": r(tot("ern"), tot("bn"), 1000, 0), "fac24": r(tot("fe24"), tot("te24"), 100),
                "np24": r(tot("npv24"), tot("pcv24"), 100), "ma_rate": r(tot("man"), tot("bn"), 100)}

    sig = json.load(open(os.path.join(C.PROC_DIR, "signals.json")))
    sig_c = sig["counties"]
    for st_feats in counties_by_state.values():
        for f in st_feats:
            f["properties"].update({k: v for k, v in sig_c.get(f["properties"].get("GEOID"), {}).items()
                                    if k not in RAW_KEYS})
    sig_doc = sig["doctors"]

    # Employers (step 7): workforce, coverage of under-65s, large employer health plans, workplace clinics.
    emp_path = os.path.join(C.PROC_DIR, "employers.json")
    emp = json.load(open(emp_path)) if os.path.exists(emp_path) else {"counties": {}, "zips": {}}
    emp_c = emp["counties"]
    # Medicaid managed-care plans (step 8): per state, and which plans serve each county.
    mcd_path = os.path.join(C.PROC_DIR, "medicaid.json")
    mcd = json.load(open(mcd_path)) if os.path.exists(mcd_path) else {"states": {}, "county_plans": {}}
    # Access (step 10): closures, shortage areas, residents 65+, housing permits, 2027 Medicare Advantage plans.
    acc_path = os.path.join(C.PROC_DIR, "access.json")
    acc = json.load(open(acc_path)) if os.path.exists(acc_path) else {"counties": {}, "states": {}, "meta": {}}
    for st_feats in counties_by_state.values():
        for f in st_feats:
            f["properties"].update(acc["counties"].get(f["properties"].get("GEOID"), {}))
    # Incentives (step 11): network rules, payment rates, star ratings by insurer, neighbour gaps, ACO practices.
    inc_path = os.path.join(C.PROC_DIR, "incentives.json")
    inc = json.load(open(inc_path)) if os.path.exists(inc_path) else {"counties": {}, "states": {}}
    for st_feats in counties_by_state.values():
        for f in st_feats:
            f["properties"].update(inc["counties"].get(f["properties"].get("GEOID"), {}))
    # Payment (step 16) and local health and ZIP-level supply (step 17).
    def _opt(name, empty):
        fp = os.path.join(C.PROC_DIR, name)
        return json.load(open(fp)) if os.path.exists(fp) else empty
    pay = _opt("payment.json", {"counties": {}, "states": {}, "meta": {}})
    loc = _opt("local.json", {"counties": {}, "zips": {}, "meta": {}})
    for st_feats in counties_by_state.values():
        for f in st_feats:
            g = f["properties"].get("GEOID")
            f["properties"].update(pay["counties"].get(g, {}))
            f["properties"].update(loc["counties"].get(g, {}))

    def state_ph(fips_list):
        rows = [loc["counties"][cf]["ph"] for cf in fips_list if cf in loc["counties"]]
        w = sum(r[0] for r in rows)
        if not w:
            return None
        return [w] + [round(sum(r[0] * r[i] for r in rows if r[i] is not None) / max(1, sum(r[0] for r in rows if r[i] is not None)), 1)
                      for i in range(1, 5)]
    EMP_RAW = {"u65_emp", "u65_mcd", "u65_none", "top", "workers", "jobs19", "est", "clin"}
    for st_feats in counties_by_state.values():
        for f in st_feats:
            e = emp_c.get(f["properties"].get("GEOID"), {})
            f["properties"].update({k: v for k, v in e.items() if k not in EMP_RAW})
            if e.get("top"):
                f["properties"]["emps"] = e["top"][:5]
            if e.get("clin"):
                f["properties"]["clin"] = e["clin"]
            if e.get("u65_mcd"):
                f["properties"]["mcd_n"] = e["u65_mcd"]
            mp = mcd["county_plans"].get(f["properties"].get("GEOID"))
            if mp:
                f["properties"]["mcd_plans"] = mp
    zip_main = dict(zip(reference.zcta_county()["zcta"].to_list(), reference.zcta_county()["county_fips"].to_list()))
    _zc = reference.zcta_centroids()
    zip_ll = {z: (round(la, 3), round(lo, 3)) for z, la, lo in zip(_zc["zcta"].to_list(), _zc["lat"].to_list(), _zc["lon"].to_list())}

    def emp_rates(fips_list):
        def tot(k):
            return sum(emp_c.get(cf, {}).get(k, 0) or 0 for cf in fips_list)
        u, j, j19 = tot("u65"), tot("jobs"), sum(emp_c.get(cf, {}).get("jobs19", 0) or 0
                                                for cf in fips_list if emp_c.get(cf, {}).get("job_growth") is not None)
        jg = sum(emp_c.get(cf, {}).get("jobs", 0) or 0 for cf in fips_list if emp_c.get(cf, {}).get("job_growth") is not None)
        r = lambda a, b: round(100 * a / b, 1) if b else None
        return {"cov_emp": r(tot("u65_emp"), u), "cov_mcd": r(tot("u65_mcd"), u), "cov_none": r(tot("u65_none"), u),
                "jobs": j, "job_growth": r(jg - j19, j19), "est100": tot("est100"), "est500": tot("est500"),
                "jobs_per_worker": round(j / tot("workers"), 2) if tot("workers") else None,
                "hp_n": tot("hp_n"), "hp_lives": tot("hp_lives"), "ws": tot("ws"), "occ": tot("occ"),
                "lep": (round(sum((emp_c.get(cf, {}).get("lep") or 0) * (emp_c.get(cf, {}).get("u65") or 0) for cf in fips_list) / u, 1)
                        if u else None),
                "income": (round(sum((emp_c.get(cf, {}).get("income") or 0) * (emp_c.get(cf, {}).get("u65") or 0) for cf in fips_list
                                     if emp_c.get(cf, {}).get("income")) / u) if u else None)}

    vint = C.read_vintage()
    states_out = {}
    present_states = sorted(set(pins["state"].to_list()))

    for st in present_states:
        sp = pins.filter(pl.col("state") == st)
        cty = counties_all.filter(pl.col("state") == st)
        # per-county need list (worst first)
        need = (cty.sort(["winddown", "vulnerable"], descending=True)
                   .select("county_name", "county_fips", "vulnerable", "winddown", "tier_a",
                           "active_pcps", "population", "pcp_per_10k", "medicare_at_risk")
                   .head(12).to_dicts())
        tps = talking_points(st, sp, cty)
        # enrich this state's county features with vulnerable/winddown counts
        rb = {r["county_fips"]: r for r in cty.iter_rows(named=True)}
        for f in counties_by_state.get(st, []):
            r = rb.get(f["properties"].get("GEOID"))
            if r:
                f["properties"]["vulnerable"] = int(r["vulnerable"])
                f["properties"]["winddown"] = int(r["winddown"])
        # bbox
        la = sp["lat"].to_list(); lo = sp["lon"].to_list()
        bbox = [min(lo), min(la), max(lo), max(la)]
        payers = build_state_payers(st, cty, cp_all, county_ma_tot)
        fips2 = FIPS2.get(st, "")
        ds = sig["dsnp_by_county_payer"]
        for p in payers:
            tot, top = 0, []
            for cf, m in ds.items():
                if cf.startswith(fips2) and m.get(p["name"]):
                    tot += m[p["name"]]; top.append((m[p["name"]], cf))
            top.sort(reverse=True)
            p["dsnp_members"] = tot
            p["dsnp_counties"] = [{"fips": cf, "members": n} for n, cf in top[:5]]
        st_fips = {f["properties"].get("GEOID") for f in counties_by_state.get(st, [])}
        absorbed = sorted([{k: x[k] for k in ("name", "buyer", "buyer_size", "clinicians", "moved",
                                              "pc_moved", "sites", "hospital_name", "from")}
                           | {"fips": x["county"]} for x in sig["absorptions"] if x["county"] in st_fips],
                          key=lambda x: -x["moved"])
        closed = sorted([{k: x[k] for k in ("name", "city", "zip", "clinicians", "pc", "unlisted", "patients")}
                         | {"fips": x["county"]} for x in sig["closures"] if x["county"] in st_fips],
                        key=lambda x: -x["patients"])
        to_group = [{"fips": x["county"], "group": x["group"], "size": x["size"],
                     "hospital_name": x["hospital_name"]} for x in sig["to_group"] if x["county"] in st_fips]
        pin_feats = [pin_feature(r) for r in sp.iter_rows(named=True)]
        for f in pin_feats:
            f["properties"].update(sig_doc.get(str(f["properties"]["npi"]), {}))
        state_file = {
            "state": st, "name": C.STATE_NAMES[st],
            "pins": _round_features(pin_feats, 5),
            "counties": _round_features(counties_by_state.get(st, []), 3),
            "talking_points": tps, "payers": payers, "counties_need": need, "bbox": bbox,
            "absorbed": absorbed, "closed": closed, "to_group": to_group,
            "medicaid": mcd["states"].get(st),
            # Shared Savings Program ACOs serving the state, with the public contact CMS lists.
            "acos": (acc["states"].get(st) or {}).get("acos", []),
            # ZIP code: [residents under 65, % covered through work, % Medicaid, % uninsured,
            #            median household income, % households with limited English, county FIPS, town, lat, lon]
            "chc": HC.get(st, {}),
            "zipcov": {z: v + list(zip_ll.get(z, (None, None))) for z, v in emp["zips"].items() if zip_main.get(z) in st_fips},
            # ZIP code: [adults, % no checkup in the past year, % diabetes, % high blood pressure, % not screened
            #            for colorectal cancer, doctors, nurse practitioners, physician assistants, urgent-care centres]
            "ziploc": {z: loc["zips"][z] for z in emp["zips"] if zip_main.get(z) in st_fips and z in loc["zips"]},
        }
        json.dump(state_file, open(os.path.join(C.WEB_STATES, f"{st}.json"), "w"))

        apcp = int(active_state.filter(pl.col("state") == st)["active_pcps"].sum())
        spop = int(pop_state.filter(pl.col("state") == st)["population"].sum() or 0)
        n_wd = int(sp["is_winddown"].sum())
        med = int(sp.filter(pl.col("is_winddown"))["benes_latest"].fill_null(0).sum())
        est_patients = n_wd * C.EST_PANEL_SIZE
        if n_wd:
            lede = (f"{n_wd} solo doctors here are actively winding down — about {med:,} Medicare "
                    f"patients (and their larger full panels, ~{est_patients:,} people) will need a new "
                    f"primary-care home as they exit.")
        else:
            lede = (f"{sp.height} solo PCPs age ~66+ are on the watch list, but none show an active "
                    f"Medicare decline yet — a pipeline to monitor, not an immediate opening.")
        states_out[st] = {
            "name": C.STATE_NAMES[st], "fpa": st in C.FPA_STATES, "np_note": C.NP_RULE_NOTES.get(st),
            "corner_status": ("active" if st in C.CORNER_ACTIVE else
                              "expansion" if st in C.CORNER_EXPANSION else
                              "fpa" if st in C.FPA_STATES else "non_fpa"),
            "lede": lede,
            "est_patients_at_risk": est_patients,
            "vulnerable": sp.height,
            "winddown": int(sp["is_winddown"].sum()),
            "steep_stopped": int(sp.filter(
                (pl.col("benes_pct_change") <= -0.40)
                | (pl.col("winddown_status") == "dropout_no_medicare")).height),
            "provider_specific": int(sp.filter(
                pl.col("is_winddown") & (
                    ((pl.col("benes_pct_change") * 100 - pl.col("local_market_trend")) <= -10)
                    | (pl.col("winddown_status") == "dropout_no_medicare"))).height),
            "tier_a": sp.filter(pl.col("priority_tier") == "A").height,
            "tier_b": sp.filter(pl.col("priority_tier") == "B").height,
            "tier_c": sp.filter(pl.col("priority_tier") == "C").height,
            "thin": int(sp["thin_local_supply"].sum()),
            "active_pcps": apcp,
            "population": spop,
            "pcp_per_10k": round(apcp / spop * 10000, 2) if spop else None,
            "medicare_at_risk": int(sp.filter(pl.col("is_winddown"))["benes_latest"].fill_null(0).sum()),
            "compliance_zips": int(sp.filter(pl.col("is_winddown"))
                                   .group_by("zip5").len().filter(pl.col("len") >= 2).height),
            "signals": {
                "absorbed": len(absorbed), "absorbed_hosp": sum(1 for x in absorbed if x["hospital_name"]),
                "absorbed_clin": sum(x["moved"] for x in absorbed),
                "to_group": len(to_group), "closed": len(closed),
                "closed_pat": sum(x["patients"] for x in closed),
                "dsnp": sum(sig_c.get(cf, {}).get("dsnp", 0) for cf in st_fips),
                "pay": pay["states"].get(st), "ph": state_ph(st_fips),
                "uc": sum(sig_c.get(cf, {}).get("uc", 0) for cf in st_fips),
                "fac_switch": sum(sig_c.get(cf, {}).get("fac_switch", 0) for cf in st_fips),
                "np_n": sum(sig_c.get(cf, {}).get("np_n", 0) for cf in st_fips),
                "np_share": (round(100 * sum(sig_c.get(cf, {}).get("npv24", 0) for cf in st_fips)
                                   / max(1, sum(sig_c.get(cf, {}).get("pcv24", 0) for cf in st_fips)), 1)),
                "rates": state_rates(st_fips) | emp_rates(st_fips) | ((acc["states"].get(st) or {}).get("rates") or {})
                         | ((inc["states"].get(st) or {}).get("rates") or {}),
                **{k: v for k, v in (inc["states"].get(st) or {}).items() if k != "rates"},
                **{k: v for k, v in (acc["states"].get(st) or {}).items() if k not in ("rates", "acos")},
                "aco_n": len((acc["states"].get(st) or {}).get("acos", [])),
            },
            "shortage_counties": int(cty.filter((pl.col("pcp_per_10k") < C.SHORTAGE_PCP_PER_10K)
                                                & (pl.col("winddown") > 0)).height),
        }

    # ---- target-state ranking (FPA expansion priorities) ----
    rank = []
    for st, s in states_out.items():
        if s["corner_status"] in ("active",):
            continue
        if not s["fpa"]:
            continue
        rank.append((st, s["winddown"], s["tier_a"], s["shortage_counties"]))
    rank.sort(key=lambda x: (x[1], x[2], x[3]), reverse=True)
    targets = [{"state": st, "name": C.STATE_NAMES[st], "winddown": w,
                "tier_a": a, "shortage_counties": sc,
                "status": states_out[st]["corner_status"]} for st, w, a, sc in rank]

    national = {
        "states_covered": len(present_states),
        "vulnerable_total": pins.height,
        "winddown_total": int(pins["is_winddown"].sum()),
        "tier_a_total": pins.filter(pl.col("priority_tier") == "A").height,
        "active_pcps_total": int(active_state["active_pcps"].sum()),
        "medicare_at_risk_total": int(pins.filter(pl.col("is_winddown"))["benes_latest"].fill_null(0).sum()),
        "fpa_vulnerable": int(sum(s["vulnerable"] for s in states_out.values() if s["fpa"])),
        "np_share": round(100 * sum(v.get("npv24", 0) for v in sig_c.values())
                          / max(1, sum(v.get("pcv24", 0) for v in sig_c.values())), 1),
        "np_primary_care": sum(v.get("np_n", 0) for v in sig_c.values()),
        "rates": state_rates(list(county_supply.keys() | sig_c.keys())) | emp_rates(list(emp_c.keys())),
    }
    sources = [vint.get(k) for k in ("care_compare", "partb_latest", "partb_base", "ma_enrollment",
                                     "dac_archive", "partb_service", "geo_variation", "nppes")
               if vint.get(k)]
    sources += [
        {"name": f"U.S. Census ACS 5-year {C.ACS_YEAR} — population (table B01003)",
         "modified": f"{C.ACS_YEAR}", "url": C.ACS_POP_URL, "landing": C.ACS_LANDING},
        {"name": "U.S. Census ZCTA↔County Relationship File (2020)",
         "modified": "2020", "url": C.ZCTA_COUNTY_XWALK_URL, "landing": C.ACS_LANDING},
        {"name": "GeoNames US postal codes (CC BY 4.0) — county for hospital and PO-box ZIP codes with no Census ZIP area",
         "modified": "current", "url": C.GEONAMES_ZIP_URL, "landing": "https://www.geonames.org/"},
        {"name": "U.S. Census ZCTA↔County Relationship File (2010) — residents in each piece of a ZIP area",
         "modified": "2010", "url": C.ZCTA_COUNTY_REL10_URL, "landing": C.ACS_LANDING},
        {"name": f"CMS Physician Fee Schedule relative value file ({pay.get('meta', {}).get('release', '')}) — what a visit pays, by pricing area",
         "modified": str(pay.get("meta", {}).get("fee_schedule_year", "")), "release": pay.get("meta", {}).get("release"),
         "url": "https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files",
         "landing": "https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files"},
        {"name": "KFF Medicaid-to-Medicare fee index — state Medicaid physician fees as a share of Medicare",
         "modified": str(pay.get("meta", {}).get("medicaid_index_year", "")),
         "url": "https://www.kff.org/medicaid/state-indicator/medicaid-to-medicare-fee-index/",
         "landing": "https://www.kff.org/medicaid/state-indicator/medicaid-to-medicare-fee-index/"},
        {"name": "CDC PLACES — local estimates of adults without a routine checkup, diabetes, high blood pressure, screening (ZIP code and county)",
         "modified": str(loc.get("meta", {}).get("places_year", "")), "url": "https://data.cdc.gov/resource/qnzd-25i4",
         "landing": "https://www.cdc.gov/places/"},
    ]
    summary = {
        "generated": __import__("datetime").date.today().isoformat(),
        "methodology": {
            "vulnerable": f"solo MD/DO in family/internal/general practice, grad yr ≤ {C.GRAD_YEAR_CUTOFF}",
            "winddown": f"≥{int(abs(C.DECAY_FLAG_THRESHOLD)*100)}% fewer Medicare patients "
                        f"{vint.get('partb_base',{}).get('year','')}→{vint.get('partb_latest',{}).get('year','')}, "
                        f"or stopped billing",
            "thin_supply": f"<{C.THIN_SUPPLY_THRESHOLD} active PCPs within {C.CATCHMENT_RADIUS_MI} mi",
            "shortage_county": f"<{C.SHORTAGE_PCP_PER_10K} PCPs/10k (HRSA-style)",
            "county_assignment": "each solo doctor is placed in the county the Census geocoder returns for the "
                                 "street address (ZIP code's main county when the address is not matched); "
                                 "county residents are the ACS county figure; active PCPs are known by ZIP code, "
                                 "so a ZIP code crossing a county line is split by where its residents live "
                                 "(2010 Census split; Connecticut ZIP codes go to the planning region of their centre)",
            "targets": "FPA states ranked by winding-down solo PCPs",
            "absorbed": "a practice (3+ clinicians, 2+ in primary care) listed in the Dec 2024 or Nov 2025 doctor "
                        "directory and not listed now, with at least half its clinicians now listed under one "
                        "other organisation; 'hospital or health-system name' is matched on the new "
                        "organisation's name only. Renames are left out: when the new organisation is no bigger than the "
                        "group that moved and shares the old name's first distinctive word (Lee Memorial to Lee Health), "
                        "it is treated as the same practice re-registered",
            "to_group": "primary-care MD/DOs in a practice of 1-2 clinicians in Dec 2024 who are now listed only in groups of 25+ "
                        "(at least a quarter primary care, not rehab or therapy billers)",
            "facility_billing": "share of primary-care office visits (99202-99215) billed with the facility "
                                "place of service, by where the clinician practises; 2022 vs 2024; a switch = a "
                                "clinician with 100+ visits each year who went from under half to half or more",
            "closed": "a primary-care site (organisation + ZIP; 2-50 clinicians, at least half primary care) in "
                      "the Nov 2025 directory and not listed now, not absorbed, not re-registered at the same "
                      "ZIP, and whose clinicians did not move together to one organisation; patients = Medicare "
                      "patients its primary-care clinicians saw in 2024",
            "dsnp": "members of dual-eligible special-needs plans (Medicare + Medicaid), CMS CPSC enrollment",
            "np_share": "share of Medicare primary-care office visits (99202-99215) billed by nurse practitioners, "
                        "against family, internal, general and geriatric physicians, NPs and physician assistants, "
                        "counted where the clinician practises (2022 and 2024, Part B by provider and service); "
                        "NPs and PAs in primary care are those who billed 50+ such visits in 2024",
            "awv": "annual wellness visits (G0402, G0438, G0439) billed by clinicians practising in the county, "
                   "per 100 traditional-Medicare patients living there",
            "er": "emergency-department visits per 1,000 traditional-Medicare patients (all, not only avoidable), "
                  "CMS Geographic Variation 2024",
            "urgent_care": "organisations registered with the urgent-care taxonomy (261QU0200X) in NPPES, "
                           "per 100,000 residents",
        },
        "sources": sources,
        "access": acc.get("meta", {}),
        "payment": pay.get("meta", {}), "local": loc.get("meta", {}),
        "incentives": {k: inc.get(k) for k in ("evidence", "measures", "meta", "insurers", "measures_national")},
        "signal_dates": {"old": "3 Dec 2024 and 19 Nov 2025", "now": vint.get("care_compare", {}).get("modified")},
        "data_years": {
            "partb_base": vint.get("partb_base", {}).get("year"),
            "partb_latest": vint.get("partb_latest", {}).get("year"),
            "care_compare": vint.get("care_compare", {}).get("modified"),
            "acs": C.ACS_YEAR,
        },
        "national": national,
        "states": states_out,
        "state_list": sorted(present_states, key=lambda s: C.STATE_NAMES[s]),
        "targets": targets,
        "fpa_states": sorted(C.FPA_STATES),
        "corner_active": sorted(C.CORNER_ACTIVE), "corner_expansion": sorted(C.CORNER_EXPANSION),
    }
    json.dump(summary, open(os.path.join(C.WEB_DATA, "summary.json"), "w"), indent=1)
    # state outlines for the UI
    import shutil
    shutil.copy(os.path.join(C.GEO_DIR, "us_states.geojson"),
                os.path.join(C.WEB_DATA, "us_states.geojson"))

    # national GTM CSV
    export = pins.select(
        "state", pl.col("priority_tier").alias("tier"), pl.col("NPI").alias("npi"),
        "first_name", "last_name", "credential", pl.col("pri_spec").alias("specialty"),
        "grad_year", "est_age", "practice_type", "facility_name",
        pl.col("street1").alias("address"), "city", pl.col("zip5").alias("zip"),
        "county_name", "phone", "benes_base", "benes_latest",
        (pl.col("benes_pct_change") * 100).round(1).alias("benes_pct_change"),
        "winddown_status", "is_winddown", "nearby_active_pcps", "thin_local_supply",
        "pcps_per_10k", "lat", "lon", "geo_source",
    ).sort(["state", "tier", "benes_pct_change"])
    export.write_csv(os.path.join(C.PROC_DIR, "vulnerable_export.csv"))
    export.write_csv(os.path.join(C.WEB_DATA, "vulnerable_export.csv"))

    print(f"[step4] national: {json.dumps(national)}")
    print(f"[step4] states covered: {len(present_states)}; wrote {len(states_out)} state files")
    print(f"[step4] top targets: {[t['state'] for t in targets[:8]]}")


if __name__ == "__main__":
    main()
