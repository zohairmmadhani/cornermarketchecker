"""Step 11: what moves Medicare Advantage insurers, measured by county.

Sources (public, cached in data/raw/access; step 10 fetches the ones it shares):
  - CMS HSD Reference File 2027: the network rules. Per county: its type, Medicare beneficiaries, the minimum
    number of primary-care providers a plan must contract and the maximum travel time and distance, plus the
    counties where CMS widened the primary-care limit ("Customization") because too few providers exist.
    The minimum is set from the county's Medicare population, not from a plan's own membership.
  - CMS Medicare Advantage ratebook 2027: the monthly county payment rate with a 5%, 3.5% and 0% quality bonus.
  - CMS 2026 and 2027 Star Ratings (overall and per measure, by contract) and CPSC enrolment by contract and
    county for December 2025 and December 2026.
  - CMS Landscape 2027 and the Census county adjacency file: insurers selling in a county's neighbours but not in it.
  - CMS Shared Savings Program participant list 2026, matched by practice name to the CMS doctor directory.
  - Census county population by age (kept by step 10): children, women 15-44, residents 85+.
  - CMS Provider of Services: nursing homes.

Limits carried into the site's wording:
  - Star ratings and the bonus are per contract. A contract spans many counties, so one county is a slice of it.
  - The bonus figure is the rise in Medicare's county payment rate (benchmark) when a contract reaches 4 stars.
    It is a ceiling: the plan's payment depends on its bid, and part must be spent on member benefits.
  - 2027 ratings set the bonus for payment year 2028; the 2027 ratebook is used for the size of the money.
  - Network rules count only the providers a plan has contracted. Plan networks are not public, so a county's
    total doctors against the minimum shows how thin the pool is, not whether any plan fails.
  - ACO practices are matched by exact legal name, so the counts are a floor.
"""
import csv
import io
import json
import os
import re
import subprocess
import zipfile

import openpyxl
import polars as pl

import config as C
from step5_payers import normalize_payer
import reference
from step10_access import A_DIR, _landscape, _norm_county, _rc

OUT = os.path.join(C.PROC_DIR, "incentives.json")
FILES = {
    "hsd_2027.xlsx": "https://www.cms.gov/files/document/2027-hsd-reference-file-updated-12-18-2026.xlsx",
    "ratebook_2027.zip": "https://www.cms.gov/files/zip/2027-ma-rate-book.zip",
    "stars_2026.zip": "https://www.cms.gov/files/zip/2026-star-ratings-data-tables.zip",
    "cpsc_2025_12.zip": "https://www.cms.gov/files/zip/monthly-enrollment-cpsc-december-2025.zip",
    "adjacency.txt": "https://www2.census.gov/geo/docs/reference/county_adjacency/county_adjacency2024.txt",
    "aco_participants_2026.csv": "https://data.cms.gov/sites/default/files/2026-01/453bc69c-61a4-4030-8d03-e33895fd1cfd/"
                                 "PY2026_Medicare_Shared_Savings_Program_Participants.csv",
}
# Part C measures a primary-care clinic moves directly: code -> (plain name, weight in the 2027 ratings).
PC_MEASURES = {
    "C01": ("breast cancer screening", 1), "C02": ("colorectal cancer screening", 1),
    "C08": ("medication review for older adults", 1), "C11": ("diabetes eye exam", 1),
    "C12": ("diabetes blood sugar controlled", 3), "C13": ("kidney check for diabetes", 1),
    "C14": ("blood pressure controlled", 3), "C18": ("statin use for heart disease", 1),
    "C19": ("follow-up after hospital stay", 1), "C20": ("follow-up after emergency visit", 1),
    "C21": ("getting needed care", 2), "C22": ("getting appointments quickly", 2), "C26": ("care coordination", 2),
}


# How a primary-care clinic touches each measure (CMS 2027 Star Ratings Technical Notes):
#   visit  = the score is a reading, test or follow-up contact recorded for the member, which a clinic visit produces
#   starts = the clinic orders or prescribes; the score moves when the screening, eye exam or pharmacy fill happens
#   survey = a sample of members is asked how easy care was to get; a clinic helps only indirectly
PC_HOW = {"C12": "visit", "C13": "visit", "C14": "visit", "C19": "visit", "C20": "visit", "C08": "visit",
          "C01": "starts", "C02": "starts", "C11": "starts", "C18": "starts",
          "C21": "survey", "C22": "survey", "C26": "survey"}
HOW_TEXT = {"visit": "a clinic visit counts", "starts": "clinic orders it, counts once done", "survey": "member survey"}


def measure_note(k: str, rate, cut) -> str:
    """'blood pressure controlled: 78 against a 4-star bar of 84, 6 points short (a clinic visit counts)'."""
    s = PC_MEASURES[k][0]
    if rate is not None and cut is not None and cut - rate >= 0.5:
        return f"{s} {rate:.0f}, {cut - rate:.0f} short of the 4-star bar of {cut:.0f} ({HOW_TEXT[PC_HOW[k]]})"
    return s + f" ({HOW_TEXT[PC_HOW[k]]})"


def fetch() -> None:
    os.makedirs(A_DIR, exist_ok=True)
    for name, url in FILES.items():
        p = os.path.join(A_DIR, name)
        if not os.path.exists(p):
            print(f"[step11] downloading {name}")
            subprocess.run(["curl", "-sSfL", "-o", p, url], check=True)


def _num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def network(name2fips: dict):
    """County network rules; also returns the SSA-code -> FIPS map used for the ratebook."""
    wb = openpyxl.load_workbook(os.path.join(A_DIR, "hsd_2027.xlsx"), read_only=True)
    ssa, out = {}, {}
    rows = list(wb["Minimum Provider #s"].iter_rows(values_only=True))
    i03 = next(i for i, x in enumerate(rows[2]) if x and str(x).strip() == "S03")
    for r in rows[3:]:
        if not r[0]:
            continue
        f = name2fips.get((str(r[1]).strip(), _norm_county(str(r[0]))))
        if not f:
            continue
        ssa[str(r[3]).strip()] = f
        out[f] = {"net_type": str(r[5]).strip(), "mcr": int(_num(r[4]) or 0), "net_min": int(_num(r[i03]) or 0)}
    rows = list(wb["Provider Time & Distance"].iter_rows(values_only=True))
    i03 = next(i for i, x in enumerate(rows[2]) if x and str(x).strip() == "S03")
    for r in rows[4:]:
        f = ssa.get(str(r[3]).strip()) if r[0] else None
        if f:
            out[f]["net_time"], out[f]["net_dist"] = int(_num(r[i03]) or 0), int(_num(r[i03 + 1]) or 0)
    # Standard limits by county type: anything longer is a limit CMS has lengthened for that county.
    BASE = {"Large Metro": 5, "Metro": 10, "Micro": 20, "Rural": 30, "CEAC": 60}
    for f, o in out.items():
        b = BASE.get(o["net_type"])
        if b and o.get("net_dist", 0) > b:
            o["net_custom"] = b
    for r in wb["Criteria Changes"].iter_rows(min_row=4, values_only=True):
        if r[5] and str(r[5]).strip() == "S03" and str(r[11]).strip() == "Customization":
            f = ssa.get(str(r[1]).strip())
            if f:
                out[f]["net_wider"] = [int(_num(r[9]) or 0), int(_num(r[7]) or 0)]   # miles: 2026, 2027
    return out, ssa


def rates(ssa: dict) -> dict:
    z = zipfile.ZipFile(os.path.join(A_DIR, "ratebook_2027.zip"))
    n = next(x for x in z.namelist() if x.endswith("CountyRate2027.csv"))
    out = {}
    for r in csv.reader(io.StringIO(z.read(n).decode("utf-8-sig"))):
        f = ssa.get(r[0].strip()) if r else None
        if f and len(r) >= 6 and _num(r[3]) is not None:
            r5, r0 = _num(r[3]), _num(r[5])
            out[f] = {"rate": round(r0 * 12), "bonus": round((r5 - r0) * 12)}   # $ per member per year
    return out


def _cpsc(path) -> pl.DataFrame:
    z = zipfile.ZipFile(path)
    e = next(n for n in z.namelist() if "Enrollment_Info" in n)
    c = next(n for n in z.namelist() if "Contract_Info" in n)
    enr = _rc(io.BytesIO(z.read(e))).select(
        pl.col("Contract Number").alias("contract"), pl.col("Plan ID").alias("plan"),
        pl.col("FIPS State County Code").alias("fips"),
        pl.col("Enrollment").cast(pl.Int64, strict=False).alias("enr")).filter(pl.col("enr").is_not_null())
    ci = _rc(io.BytesIO(z.read(c))).select(
        pl.col("Contract ID").alias("contract"), pl.col("Plan ID").alias("plan"), pl.col("Plan Type").alias("pt"),
        pl.col("Organization Type").alias("ot"), pl.col("Parent Organization").alias("parent")).unique(["contract", "plan"])
    m = enr.join(ci, on=["contract", "plan"], how="left").filter(
        ~(pl.col("pt").fill_null("").str.contains("PDP") | pl.col("ot").fill_null("").str.contains("Prescription Drug")))
    return (m.group_by("contract", "fips").agg(pl.col("enr").sum(), pl.col("parent").first())
             .with_columns(pl.col("parent").map_elements(normalize_payer, return_dtype=pl.Utf8).alias("payer")))


def star_tables():
    """Overall stars by contract for 2026 and 2027, and 2027 stars for the primary-care measures."""
    z6 = zipfile.ZipFile(os.path.join(A_DIR, "stars_2026.zip"))
    n = next(x for x in z6.namelist() if "Summary Ratings" in x and x.endswith(".xlsx"))
    wb = openpyxl.load_workbook(io.BytesIO(z6.read(n)), read_only=True)
    s26 = {str(r[0]).strip(): _num(r[10]) for r in wb.worksheets[0].iter_rows(min_row=3, values_only=True) if r[0]}
    z7 = zipfile.ZipFile(os.path.join(A_DIR, "stars_2027.zip"))
    n = next(x for x in z7.namelist() if "Summary Ratings" in x and x.endswith(".csv"))
    s27 = {r[0].strip(): _num(r[10]) for r in csv.reader(z7.read(n).decode("latin-1").splitlines()) if len(r) > 10}
    n = next(x for x in z7.namelist() if "Measure Stars" in x and x.endswith(".csv"))
    rows = list(csv.reader(z7.read(n).decode("latin-1").splitlines()))
    h = next(i for i, r in enumerate(rows) if any(c.startswith("C01:") for c in r))
    idx = {c[:3]: i for i, c in enumerate(rows[h]) if c[:3] in PC_MEASURES}
    meas = {}
    for r in rows[h + 1:]:
        if r and re.match(r"^[A-Z]\d{4}", r[0].strip()):
            meas[r[0].strip()] = {k: _num(r[i]) for k, i in idx.items() if i < len(r) and _num(r[i]) is not None}
    # each contract's score on those measures, and the score that earns 4 stars
    n = next(x for x in z7.namelist() if "Measure Data" in x and x.endswith(".csv"))
    rows = list(csv.reader(z7.read(n).decode("latin-1").splitlines()))
    h = next(i for i, r in enumerate(rows) if any(c.startswith("C01:") for c in r))
    idx = {c[:3]: i for i, c in enumerate(rows[h]) if c[:3] in PC_MEASURES}
    pct = lambda v: _num(str(v).replace("%", ""))
    rate = {}
    for r in rows[h + 1:]:
        if r and re.match(r"^[A-Z]\d{4}", r[0].strip()):
            rate[r[0].strip()] = {k: pct(r[i]) for k, i in idx.items() if i < len(r) and pct(r[i]) is not None}
    n = next(x for x in z7.namelist() if "Part C Cut Points" in x and x.endswith(".csv"))
    rows = list(csv.reader(z7.read(n).decode("latin-1").splitlines()))
    h = next(i for i, r in enumerate(rows) if any(c.startswith("C01:") for c in r))
    four = next(r for r in rows if r and r[0].strip().lower().startswith("4star"))
    cut4 = {}
    for i, c in enumerate(rows[h]):
        m = re.search(r">=\s*([\d.]+)", four[i]) if c[:3] in PC_MEASURES and i < len(four) else None
        if m:
            cut4[c[:3]] = float(m.group(1))
    return s26, s27, meas, rate, cut4


def aco_presence(zip2fips: dict) -> dict:
    """ACO practices located through the doctor directory, by exact legal-name match."""
    norm = lambda s: re.sub(r"\b(LLC|INC|PC|PA|PLLC|LLP|LTD|CORP|CORPORATION|PLC|MD|THE)\b", "", re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper())).split()
    key = lambda s: " ".join(norm(s))
    par = _rc(os.path.join(A_DIR, "aco_participants_2026.csv"), truncate_ragged_lines=True)
    par = par.rename({c: c.strip().lstrip("\ufeff") for c in par.columns})
    name2aco = {}
    for lbn, aco in par.select("Par_LBN", "ACO_Name").iter_rows():
        k = key(lbn)
        if len(k) >= 6:
            name2aco.setdefault(k, aco.strip())
    dac = pl.read_parquet(os.path.join(C.RAW_DIR, "ext", "dac_small_now.parquet"), columns=["npi", "spec", "fac", "zip"])
    dac = dac.filter(pl.col("fac").is_not_null()).with_columns(
        pl.col("fac").map_elements(key, return_dtype=pl.Utf8).alias("k"), pl.col("zip").str.slice(0, 5).alias("z"))
    dac = dac.filter(pl.col("k").is_in(list(name2aco)))
    pc = set(s.upper() for s in C.PRIMARY_CARE_SPECIALTIES) | {"NURSE PRACTITIONER", "PHYSICIAN ASSISTANT"}
    agg = {}
    for npi, spec, k, zc in dac.select("npi", "spec", "k", "z").unique(["npi", "k", "z"]).iter_rows():
        f = zip2fips.get(zc)
        if f:
            a = agg.setdefault(f, {}).setdefault(name2aco[k], [set(), set()])
            a[0].add(npi)
            if (spec or "").upper() in pc:
                a[1].add(npi)
    print(f"[step11] ACO practices: {len(name2aco):,} participant names, {dac['k'].n_unique():,} found in the doctor directory")
    return {f: sorted(([n, len(v[0]), len(v[1])] for n, v in d.items()), key=lambda x: -x[2])[:6] for f, d in agg.items()}


def main() -> None:
    fetch()
    geo = json.load(open(os.path.join(C.GEO_DIR, "us_counties.geojson")))
    name2fips = {(f["properties"]["st"], _norm_county(f["properties"]["NAME"])): f["properties"]["GEOID"]
                 for f in geo["features"]}
    counties: dict = {}
    c = lambda f: counties.setdefault(f, {})

    # Connecticut: Medicare still reports by the 8 old counties; the map uses the 9 planning regions.
    ct_old = {("CT", _norm_county(n)): f for n, f in (("Fairfield", "09001"), ("Hartford", "09003"), ("Litchfield", "09005"),
              ("Middlesex", "09007"), ("New Haven", "09009"), ("New London", "09011"), ("Tolland", "09013"), ("Windham", "09015"))}
    net, ssa = network({**name2fips, **ct_old})
    rb = rates(ssa)
    e26 = _cpsc(os.path.join(C.RAW_DIR, "cpsc.zip"))
    old_m = dict(e26.filter(pl.col("fips").is_in(list(ct_old.values()))).group_by("fips").agg(pl.col("enr").sum()).iter_rows())
    acc = {}
    for old, region, share in reference.ct_county_to_region().iter_rows():
        w = share * old_m.get(old, 0)
        if w and old in rb:
            a = acc.setdefault(region, [0.0, 0.0, 0.0]); a[0] += w; a[1] += w * rb[old]["rate"]; a[2] += w * rb[old]["bonus"]
    for old in ct_old.values():       # the network rule is set per old county, so it is not carried to regions
        net.pop(old, None); rb.pop(old, None)
    for region, a in acc.items():     # payment rate: the old counties' rates, weighted by the members each sends to the region
        rb[region] = {"rate": round(a[1] / a[0]), "bonus": round(a[2] / a[0])}
    e26r = reference.ct_regionize(e26, "fips", "enr")
    for f, v in net.items():
        c(f).update(v)
    for f, v in rb.items():
        c(f).update(v)
    print(f"[step11] network rules for {len(net):,} counties ({sum(1 for v in net.values() if 'net_wider' in v)} with a widened "
          f"primary-care limit); payment rates for {len(rb):,}")

    # --- stars, members and the bonus line ---
    s26, s27, meas, mrate, cut4 = star_tables()
    e25 = _cpsc(os.path.join(A_DIR, "cpsc_2025_12.zip"))
    # Evidence: did higher-rated contracts gain members over the year their 2026 rating was on show?
    t25 = dict(e25.group_by("contract").agg(pl.col("enr").sum()).iter_rows())
    t26 = dict(e26.group_by("contract").agg(pl.col("enr").sum()).iter_rows())
    band = {}
    for k in set(t25) | set(t26):
        s = s26.get(k)
        if s is not None:
            b = band.setdefault("4+" if s >= 4 else "under4", [0, 0, 0])
            b[0] += t25.get(k, 0); b[1] += t26.get(k, 0); b[2] += 1
    rated = [(s27.get(k), n) for k, n in t26.items() if s27.get(k) is not None]
    tot = sum(n for _, n in rated)
    evidence = {
        "period": "December 2025 to December 2026, by each contract's 2026 overall star rating",
        "under_4_stars": {"contracts": band["under4"][2], "members_dec_2025": band["under4"][0], "members_dec_2026": band["under4"][1],
                          "percent_change": round(100 * (band["under4"][1] / band["under4"][0] - 1), 1)},
        "4_stars_or_more": {"contracts": band["4+"][2], "members_dec_2025": band["4+"][0], "members_dec_2026": band["4+"][1],
                            "percent_change": round(100 * (band["4+"][1] / band["4+"][0] - 1), 1)},
        "percent_of_rated_members_in_4_plus_star_contracts_2027": round(100 * sum(n for s, n in rated if s >= 4) / tot, 1),
        "percent_of_rated_members_in_3_5_star_contracts_2027": round(100 * sum(n for s, n in rated if s == 3.5) / tot, 1),
        "contracts_that_fell_below_4_in_2027": sum(1 for k in t26 if (s26.get(k) or 0) >= 4 and s27.get(k) is not None and s27[k] < 4),
        "members_in_contracts_that_fell_below_4": sum(n for k, n in t26.items() if (s26.get(k) or 0) >= 4 and s27.get(k) is not None and s27[k] < 4),
        "caveat": "Insurers also move members between contracts, so part of the shift is the insurers' own doing. "
                  "It still shows members ending up in 4-star contracts and leaving lower-rated ones.",
    }
    print(f"[step11] stars and members: under 4 {evidence['under_4_stars']['percent_change']}%, "
          f"4+ {evidence['4_stars_or_more']['percent_change']}%")

    per = {}
    for contract, f, n, _, payer in e26r.iter_rows():
        if s27.get(contract) is None or not n:
            continue
        p = per.setdefault(f, {}).setdefault(payer, {"m": 0, "sw": 0.0, "low": 0, "half": 0, "ms": {}, "mw": {}, "rs": {}, "rw": {}})
        for k, v in mrate.get(contract, {}).items():
            p["rs"][k] = p["rs"].get(k, 0) + n * v; p["rw"][k] = p["rw"].get(k, 0) + n
        p["m"] += n; p["sw"] += n * s27[contract]
        if s27[contract] < 4:
            p["low"] += n
        if s27[contract] == 3.5:
            p["half"] += n
        for k, v in meas.get(contract, {}).items():
            p["ms"][k] = p["ms"].get(k, 0) + n * v; p["mw"][k] = p["mw"].get(k, 0) + n
    n_gap = 0
    nat = {}          # every insurer's national position on stars
    for f, d in per.items():
        bonus = rb.get(f, {}).get("bonus", 0)
        for payer, p in d.items():
            a = nat.setdefault(payer, {"m": 0, "low": 0, "half": 0, "usd": 0, "counties": 0, "ms": {}, "mw": {}, "rs": {}, "rw": {}})
            for k in p["rs"]:
                a["rs"][k] = a["rs"].get(k, 0) + p["rs"][k]; a["rw"][k] = a["rw"].get(k, 0) + p["rw"][k]
            a["m"] += p["m"]; a["low"] += p["low"]; a["half"] += p["half"]; a["usd"] += p["low"] * bonus
            a["counties"] += p["low"] > 0
            for k in p["ms"]:
                a["ms"][k] = a["ms"].get(k, 0) + p["ms"][k]; a["mw"][k] = a["mw"].get(k, 0) + p["mw"][k]
        rows = []
        for payer, p in sorted(d.items(), key=lambda kv: -kv[1]["m"])[:8]:
            avg = {k: p["ms"][k] / p["mw"][k] for k in p["ms"] if p["mw"][k] >= 0.5 * p["m"]}
            weak = sorted((k for k, v in avg.items() if v <= 2.5), key=lambda k: (-PC_MEASURES[k][1], avg[k]))[:4]
            rows.append([payer, p["m"], round(p["sw"] / p["m"], 2), p["low"], p["half"], weak, p["low"] * bonus,
                         {k: round(p["rs"][k] / p["rw"][k], 1) for k in weak if p["rw"].get(k)}])
        cc = c(f)
        cc["stars"] = rows       # [insurer, rated members, average stars, members under 4, members at 3.5, weak measures, bonus $ at stake, {weak measure: its members' average score}]
        cc["m_low"] = sum(p["low"] for p in d.values())
        cc["m_half"] = sum(p["half"] for p in d.values())
        cc["m_rated"] = sum(p["m"] for p in d.values())
        cc["bonus_gap"] = cc["m_low"] * bonus
        n_gap += cc["bonus_gap"]
    insurers, mall = [], {}
    for payer, a in sorted(nat.items(), key=lambda kv: -kv[1]["low"]):
        avg = {k: a["ms"][k] / a["mw"][k] for k in a["ms"] if a["mw"][k] >= 0.5 * a["m"]}
        for k in a["ms"]:
            x = mall.setdefault(k, [0.0, 0]); x[0] += a["ms"][k]; x[1] += a["mw"][k]
        if a["low"] >= 10000:
            insurers.append({"insurer": payer, "rated_members": a["m"], "members_in_plans_under_4_stars": a["low"],
                             "percent_under_4_stars": round(100 * a["low"] / a["m"], 1), "of_which_at_3_5_stars": a["half"],
                             "counties_with_such_members": a["counties"], "ceiling_on_extra_payment_at_4_stars_dollars_a_year": a["usd"],
                             "weakest_primary_care_measures": [f"{PC_MEASURES[k][0]} ({avg[k]:.1f} stars, weight {PC_MEASURES[k][1]})"
                                                               for k in sorted(avg, key=lambda k: avg[k])[:4]],
                             "weak_measures_a_clinic_visit_counts_toward": [
                                 measure_note(k, a["rs"][k] / a["rw"][k], cut4[k])
                                 for k in sorted((k for k in avg if PC_HOW[k] == "visit" and a["rw"].get(k) and k in cut4
                                                  and cut4[k] - a["rs"][k] / a["rw"][k] >= 0.5),
                                                 key=lambda k: (-PC_MEASURES[k][1], avg[k]))[:4]]})
    measures_nat = sorted(({"measure": PC_MEASURES[k][0], "weight": PC_MEASURES[k][1], "member_weighted_average_stars": round(v[0] / v[1], 2),
                            "score_that_earns_4_stars": cut4.get(k), "how_a_clinic_touches_it": HOW_TEXT[PC_HOW[k]]}
                           for k, v in mall.items() if v[1]), key=lambda r: r["member_weighted_average_stars"])
    print(f"[step11] members in contracts under 4 stars x county bonus: ${n_gap/1e9:.1f} billion a year")

    # --- insurers selling next door but not here ---
    adj = {}
    with open(os.path.join(A_DIR, "adjacency.txt"), encoding="latin-1") as fh:
        next(fh)
        for line in fh:
            p = line.rstrip("\n").split("|")
            if len(p) >= 4 and p[1] != p[3]:
                adj.setdefault(p[1], set()).add(p[3])
    l27 = _landscape("2027", name2fips)
    sells = {}
    for f, p in l27.select("fips", "payer").unique().iter_rows():
        sells.setdefault(f, set()).add(p)
    cp = pl.read_parquet(os.path.join(C.PROC_DIR, "county_payers.parquet"))
    mem, ctot = {}, {}
    for f, p, n in cp.iter_rows():
        mem[(f, p)] = n; ctot[f] = ctot.get(f, 0) + n
    big = {p for p, n in cp.group_by("payer").agg(pl.col("members").sum()).iter_rows() if n >= 100000}
    n_gaps = 0
    for f, here in sells.items():
        nb = [x for x in adj.get(f, ()) if x in sells]
        if len(nb) < 2 or not ctot.get(f):
            continue
        rows = []
        for p in big:
            if p in here:
                continue
            on = [x for x in nb if p in sells[x]]
            if len(on) >= 2 and len(on) >= 0.6 * len(nb):
                sh = [mem.get((x, p), 0) / ctot[x] for x in on if ctot.get(x)]
                if sh and sum(sh) / len(sh) >= 0.03:
                    est = round(ctot[f] * sum(sh) / len(sh))
                    rows.append([p, len(on), len(nb), round(100 * sum(sh) / len(sh), 1), est, est * rb.get(f, {}).get("rate", 0)])
        if rows:
            c(f)["gap"] = sorted(rows, key=lambda r: -r[4])[:4]   # [insurer, neighbours selling, neighbours, avg share there %, est. members, est. $ a year]
            n_gaps += 1
    print(f"[step11] {n_gaps:,} counties where a large insurer sells in most neighbours but not there")

    # --- doctor groups paid on cost and quality, by county ---
    z = pl.read_parquet(os.path.join(C.RAW_DIR, "zcta_county_shares.parquet")).sort("share", descending=True).unique("zcta", keep="first")
    for f, rows in aco_presence(dict(z.select("zcta", "county_fips").iter_rows())).items():
        c(f)["aco"] = rows
        c(f)["aco_pc"] = sum(r[2] for r in rows)

    # --- who lives there (the Toronto list: children, women's health, the very old) and nursing homes ---
    a = _rc(os.path.join(A_DIR, "age.csv")).filter(pl.col("YEAR") == "7")
    for st, co, pop, u5, a513, a1417, w, o85 in a.select("STATE", "COUNTY", "POPESTIMATE", "UNDER5_TOT", "AGE513_TOT", "AGE1417_TOT",
                                                         "AGE1544_FEM", "AGE85PLUS_TOT").iter_rows():
        pop = int(pop)
        if pop:
            kids = int(u5) + int(a513) + int(a1417)
            c(st + co).update({"kids": kids, "kids_share": round(100 * kids / pop, 1), "women1544": int(w),
                               "women_share": round(100 * int(w) / pop, 1), "p85": int(o85), "p85_share": round(100 * int(o85) / pop, 1)})
    q = _rc(os.path.join(A_DIR, "pos_iqies.csv")).filter((pl.col("prvdr_type_id") == "20") & (pl.col("pgm_trmntn_cd").str.strip_chars() == "00"))
    for f, n in q.select((pl.col("fips_state_cd").fill_null("").str.zfill(2) + pl.col("fips_cnty_cd").fill_null("").str.zfill(3)).alias("f")
                         ).group_by("f").len().iter_rows():
        if len(f) == 5:
            c(f)["nh_n"] = n

    # --- state totals ---
    states = {}
    for f, d in counties.items():
        st = C.STATE_FIPS.get(f[:2])
        if st in C.STATES:
            s = states.setdefault(st, {"m_low": 0, "m_half": 0, "m_rated": 0, "bonus_gap": 0, "net_wider": 0, "gap_counties": 0,
                                       "_pop": 0, "_kids": 0, "_w": 0, "_85": 0, "_rate": 0, "_mcr": 0})
            for k in ("m_low", "m_half", "m_rated", "bonus_gap"):
                s[k] += d.get(k, 0)
            s["net_wider"] += "net_wider" in d; s["gap_counties"] += "gap" in d
            if d.get("kids_share"):
                pop = d["kids"] / (d["kids_share"] / 100) if d["kids_share"] else 0
                s["_pop"] += pop; s["_kids"] += d["kids"]; s["_w"] += d["women1544"]; s["_85"] += d["p85"]
            if d.get("rate") and d.get("mcr"):
                s["_rate"] += d["rate"] * d["mcr"]; s["_mcr"] += d["mcr"]
    for st, s in states.items():
        pop = s.pop("_pop"); k, w, o, r, m = s.pop("_kids"), s.pop("_w"), s.pop("_85"), s.pop("_rate"), s.pop("_mcr")
        s["rates"] = {"kids_share": round(100 * k / pop, 1) if pop else None, "women_share": round(100 * w / pop, 1) if pop else None,
                      "p85_share": round(100 * o / pop, 1) if pop else None, "rate": round(r / m) if m else None,
                      "pct_low": round(100 * s["m_low"] / s["m_rated"], 1) if s["m_rated"] else None}
    for f, d in counties.items():
        st = C.STATE_FIPS.get(f[:2])
        if st in states and "net_custom" in d:
            states[st]["net_custom"] = states[st].get("net_custom", 0) + 1
    json.dump({"counties": counties, "states": states, "evidence": evidence, "insurers": insurers[:25], "measures_national": measures_nat,
               "measures": {k: {"name": v[0], "weight": v[1], "cut4": cut4.get(k), "how": PC_HOW[k]} for k, v in PC_MEASURES.items()},
               "meta": {"network_year": "2027", "rate_year": "2027", "stars_year": "2027", "members": "December 2026"}},
              open(OUT, "w"))
    print(f"[step11] wrote incentives.json: {len(counties):,} counties, {len(states)} states")


if __name__ == "__main__":
    main()
