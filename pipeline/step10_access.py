"""Step 10: closures, shortage areas, who is growing, and what insurers plan for next year.

Everything here is by county. Sources (all public, cached in data/raw/access):
  - CMS Provider of Services files (hospitals; rural health clinics and federally qualified health centres):
    which sites are active, which left Medicare since 2023, and the reason CMS recorded.
    The reason is CMS's own category. "Closed or merged" is one code: the file does not say which.
    It carries no patient volumes, so it cannot show that a site closed for lack of patients.
  - HRSA primary-care Health Professional Shortage Areas (HPSA): designated geographic or population areas.
  - Census county population estimates by age (2020 to 2025): residents 65+ and total, and their growth.
  - Census Building Permits Survey, county annual file (2025): new housing units permitted.
  - CMS Medicare Advantage Landscape files for 2026 and 2027: which insurers sell plans in each county
    next year, who is entering or leaving, plan star ratings, and plans that cap enrolment.
  - CMS 2027 Star Ratings measure stars: "Getting Appointments and Care Quickly" and "Getting Needed Care".
  - CMS Shared Savings Program ACO list (2026): the doctor groups paid on cost and quality, by state,
    with the public contact CMS publishes for each.

Limits carried into the site's wording:
  - A plan being sold in a county says nothing about how many members it has there or which doctors it uses.
  - "Entering" = sells a Medicare Advantage plan in the county in 2027 and sold none in 2026.
  - Star ratings are per contract, which usually spans many counties and often several states.
"""
import csv
import json
import os
import re
import subprocess
import unicodedata
import zipfile

import polars as pl

import config as C
from step5_payers import normalize_payer

A_DIR = os.path.join(C.RAW_DIR, "access")
OUT = os.path.join(C.PROC_DIR, "access.json")
SINCE = "2023-01-01"

FILES = {
    "pos_hospital.csv": "https://data.cms.gov/sites/default/files/2026-10/e5a8afbb-a1f4-4d3b-bdb9-3968e194da0e/"
                        "Hospital_and_other.DATA.Q3_2026.csv",
    "pos_iqies.csv": "https://data.cms.gov/sites/default/files/2026-10/d7e32873-6bf0-4719-9048-376972900d5c/"
                     "POS_iQIES.DATA.Q3_2026.csv",
    "hpsa_pc.csv": "https://data.hrsa.gov/DataDownload/DD_Files/BCD_HPSA_FCT_DET_PC.csv",
    "age.csv": "https://www2.census.gov/programs-surveys/popest/datasets/2020-2025/counties/asrh/"
               "cc-est2025-agesex-all.csv",
    "permits.txt": "https://www2.census.gov/econ/bps/County/co2025a.txt",
    "landscape_2026.zip": "https://www.cms.gov/files/zip/cy2026-landscape-202609.zip",
    "landscape_2027.zip": "https://www.cms.gov/files/zip/cy2027-landscape-202612.zip",
    "stars_2027.zip": "https://www.cms.gov/files/zip/2027-star-ratings-data-tables-oct-8-2026.zip",
    "aco_2026.csv": "https://data.cms.gov/sites/default/files/2026-04/358ddf60-c203-41ef-a0c6-a62a79f466ee/"
                    "PY2026_Medicare_Shared_Savings_Program_Organizations.csv",
}
POS_VINTAGE, PERMIT_YEAR, AGE_YEARS = "Q3 2026", "2025", ("2020", "2025")

# CMS program-termination codes.
REASON = {"01": "closed or merged", "02": "left Medicare over payment", "03": "left ahead of removal",
          "04": "left Medicare, other reason", "05": "removed for failing health and safety rules",
          "06": "removed for breaking its agreement", "07": "changed provider type"}
HOSP_SUB = {"01": "hospital", "11": "critical access hospital", "28": "rural emergency hospital"}


def fetch() -> None:
    os.makedirs(A_DIR, exist_ok=True)
    for name, url in FILES.items():
        p = os.path.join(A_DIR, name)
        if not os.path.exists(p):
            print(f"[step10] downloading {name}")
            subprocess.run(["curl", "-sSfL", "-o", p, url], check=True)


def _rc(path, **kw):
    return pl.read_csv(path, infer_schema_length=0, encoding="utf8-lossy", **kw)


def _iso(col):
    """POS dates are YYYYMMDD in one file and MM/DD/YYYY in the other."""
    c = pl.col(col).fill_null("").str.strip_chars()
    return (pl.when(c.str.contains("/"))
              .then(c.str.slice(6, 4) + "-" + c.str.slice(0, 2) + "-" + c.str.slice(3, 2))
              .when(c.str.len_chars() == 8)
              .then(c.str.slice(0, 4) + "-" + c.str.slice(4, 2) + "-" + c.str.slice(6, 2))
              .otherwise(pl.lit("")))


def sites() -> pl.DataFrame:
    h = _rc(os.path.join(A_DIR, "pos_hospital.csv")).filter(pl.col("PRVDR_CTGRY_SBTYP_CD").is_in(list(HOSP_SUB)))
    h = h.select(pl.col("FAC_NAME").alias("name"), pl.col("CITY_NAME").alias("city"), pl.col("ZIP_CD").alias("zip"),
                 (pl.col("FIPS_STATE_CD").fill_null("") + pl.col("FIPS_CNTY_CD").fill_null("")).alias("fips"),
                 pl.col("PRVDR_CTGRY_SBTYP_CD").replace_strict(HOSP_SUB, default="hospital").alias("kind"),
                 pl.col("PGM_TRMNTN_CD").str.strip_chars().alias("code"), _iso("TRMNTN_EXPRTN_DT").alias("ended"),
                 pl.col("CRTFD_BED_CNT").cast(pl.Int64, strict=False).alias("beds"))
    q = _rc(os.path.join(A_DIR, "pos_iqies.csv")).filter(pl.col("prvdr_type_id").is_in(["9", "15"]))
    q = q.select(pl.col("fac_name").alias("name"), pl.col("city_name").alias("city"), pl.col("zip_cd").alias("zip"),
                 (pl.col("fips_state_cd").fill_null("").str.zfill(2)
                  + pl.col("fips_cnty_cd").fill_null("").str.zfill(3)).alias("fips"),
                 pl.col("prvdr_type_id").replace_strict({"9": "rural health clinic", "15": "community health centre"},
                                                        default="clinic").alias("kind"),
                 pl.col("pgm_trmntn_cd").str.strip_chars().alias("code"), _iso("trmntn_exprtn_dt").alias("ended"),
                 pl.lit(None, dtype=pl.Int64).alias("beds"))
    # In 2020-23 surgery centres and freestanding emergency rooms could enrol as one-bed "hospitals";
    # those enrolments ended with the public health emergency (May 2023) and are not hospital closures.
    h = h.filter(pl.col("beds").fill_null(0) > 2)
    return pl.concat([h, q]).filter(pl.col("fips").str.len_chars() == 5)


def hpsa() -> dict:
    h = _rc(os.path.join(A_DIR, "hpsa_pc.csv")).filter(
        (pl.col("HPSA Status") == "Designated")
        & pl.col("Designation Type").is_in(["HPSA Geographic", "HPSA Geographic High Needs", "HPSA Population"]))
    out = {}
    for r in h.select("Common State County FIPS Code", "Designation Type", "HPSA Component Type Description",
                      "HPSA Score").iter_rows():
        f, typ, comp, score = r
        if not f or len(f) != 5:
            continue
        geo = typ != "HPSA Population"
        rank = 3 if (geo and comp == "Single County") else 2 if geo else 1
        cur = out.get(f, (0, 0))
        try:
            sc = int(float(score))
        except (TypeError, ValueError):
            sc = 0
        out[f] = (max(cur[0], rank), max(cur[1], sc))
    kind = {3: "whole county", 2: "part of the county", 1: "a population group, such as low-income residents"}
    return {f: {"hpsa": kind[r], "hpsa_score": s} for f, (r, s) in out.items()}


def age() -> dict:
    a = _rc(os.path.join(A_DIR, "age.csv")).filter(pl.col("YEAR").is_in(["2", "7"]))
    a = a.select((pl.col("STATE") + pl.col("COUNTY")).alias("fips"), "YEAR",
                 pl.col("POPESTIMATE").cast(pl.Int64), pl.col("AGE65PLUS_TOT").cast(pl.Int64).alias("p65"))
    d = {}
    for f, y, pop, p65 in a.iter_rows():
        d.setdefault(f, {})[y] = (pop, p65)
    out = {}
    for f, v in d.items():
        if "2" in v and "7" in v and v["2"][0] and v["2"][1]:
            out[f] = {"p65": v["7"][1], "p65_share": round(100 * v["7"][1] / v["7"][0], 1),
                      "p65_growth": round(100 * (v["7"][1] / v["2"][1] - 1), 1),
                      "pop_growth": round(100 * (v["7"][0] / v["2"][0] - 1), 1),
                      "p65_added": v["7"][1] - v["2"][1], "pop25": v["7"][0], "p65_20": v["2"][1], "pop20": v["2"][0]}
    return out


def permits() -> dict:
    out = {}
    with open(os.path.join(A_DIR, "permits.txt"), encoding="latin-1") as fh:
        for row in list(csv.reader(fh))[3:]:
            if len(row) < 18 or not row[1].strip().isdigit():
                continue
            units = sum(int(row[i] or 0) for i in (7, 10, 13, 16))   # 1-unit, 2-unit, 3-4 unit, 5+ unit
            out[row[1].strip().zfill(2) + row[2].strip().zfill(3)] = units
    return out


def _norm_county(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().replace("&", "and")
    s = re.sub(r"\b(county|parish|borough|census area|municipality|city and borough|municipio)\b", "", s)
    s = re.sub(r"\bst\.? ", "saint ", s).replace("ste. ", "sainte ")
    return re.sub(r"[^a-z]", "", s)


def _landscape(year: str, name2fips: dict) -> pl.DataFrame:
    z = zipfile.ZipFile(os.path.join(A_DIR, f"landscape_{year}.zip"))
    n = next(x for x in z.namelist() if x.endswith(".csv"))
    tmp = os.path.join(A_DIR, f"landscape_{year}.csv")
    if not os.path.exists(tmp):
        open(tmp, "wb").write(z.read(n))
    d = _rc(tmp).filter(pl.col("Contract Category Type") != "PDP")
    cap = "Enrollment Capacity Limit Accepted"
    d = d.select(pl.col("State Territory Abbreviation").alias("st"), pl.col("County Name").alias("county"),
                 pl.col("Contract ID").str.strip_chars().alias("contract"),
                 pl.col("Parent Organization Name").alias("parent"),
                 (pl.col("Special Needs Plan (SNP) Indicator") == "Yes").alias("snp"),
                 pl.col("SNP Type").alias("snp_type"),
                 pl.col("Overall Star Rating").cast(pl.Float64, strict=False).alias("star"),
                 ((pl.col(cap) == "Yes") if cap in d.columns else pl.lit(False)).alias("capped"),
                 (pl.col("Sanctioned Plan") == "Yes").alias("sanctioned"))
    d = d.with_columns(pl.col("parent").map_elements(normalize_payer, return_dtype=pl.Utf8).alias("payer"),
                       pl.struct("st", "county").map_elements(
                           lambda r: name2fips.get((r["st"], _norm_county(r["county"]))), return_dtype=pl.Utf8
                       ).alias("fips"))
    miss = d.filter(pl.col("fips").is_null() & pl.col("st").is_in(C.STATES)).select("st", "county").unique()
    if miss.height:
        print(f"[step10] landscape {year}: {miss.height} county names not matched, e.g. {miss.head(5).rows()}")
    return d.filter(pl.col("fips").is_not_null())


def stars() -> dict:
    """Contract -> (appointments star, needed-care star) from the 2027 measure stars table."""
    z = zipfile.ZipFile(os.path.join(A_DIR, "stars_2027.zip"))
    n = next(x for x in z.namelist() if "Measure Stars" in x and x.endswith(".csv"))
    rows = list(csv.reader(z.read(n).decode("latin-1").splitlines()))
    hdr = next(i for i, r in enumerate(rows) if any(c.startswith("C22:") for c in r))
    names = rows[hdr]
    i22 = next(i for i, c in enumerate(names) if c.startswith("C22:"))
    i21 = next(i for i, c in enumerate(names) if c.startswith("C21:"))
    out = {}
    for r in rows[hdr + 1:]:
        if len(r) <= max(i21, i22) or not re.match(r"^[A-Z]\d{4}", r[0].strip()):
            continue
        def num(v):
            try:
                return int(float(v))
            except ValueError:
                return None
        out[r[0].strip()] = (num(r[i22].strip()), num(r[i21].strip()))
    return out


def acos() -> dict:
    a = _rc(os.path.join(A_DIR, "aco_2026.csv"), truncate_ragged_lines=True)
    a = a.rename({c: c.strip().lstrip("\ufeff") for c in a.columns})
    out = {}
    for r in a.iter_rows(named=True):
        rec = {"name": (r.get("aco_name") or "").strip(),
               "track": "enhanced (takes the most financial risk)" if r.get("enhanced_track") == "1"
                        else "basic" + (f", level {r['basic_track_level']}" if r.get("basic_track_level") not in (None, "N/A") else ""),
               "low_revenue": r.get("low_revenue_aco") == "1",
               "address": (r.get("aco_address") or "").strip(),
               "contact": (r.get("aco_public_name") or "").strip(), "email": (r.get("aco_public_email") or "").strip(),
               "phone": (r.get("aco_public_phone") or "").strip(), "states_served": 0}
        sts = [s.strip() for s in re.split(r"[,;/ ]+", r.get("aco_service_area") or "") if s.strip()]
        rec["states_served"] = len(sts)
        for s in sts:
            if s in C.STATES:
                out.setdefault(s, []).append(rec)
    for s in out:
        out[s].sort(key=lambda x: (x["states_served"], x["name"]))
    return out


def main() -> None:
    fetch()
    geo = json.load(open(os.path.join(C.GEO_DIR, "us_counties.geojson")))
    name2fips = {(f["properties"]["st"], _norm_county(f["properties"]["NAME"])): f["properties"]["GEOID"]
                 for f in geo["features"]}
    counties: dict = {}
    c = lambda f: counties.setdefault(f, {})

    # --- sites: active counts and closures since 2023 ---
    s = sites()
    act = s.filter(pl.col("code") == "00")
    for f, kind, n in act.group_by("fips", "kind").len().iter_rows():
        key = "hosp_n" if "hospital" in kind else "rhc_n" if kind == "rural health clinic" else "chc_n"
        c(f)[key] = c(f).get(key, 0) + n
    shut = s.filter(pl.col("code").is_in(list(REASON)) & (pl.col("code") != "07") & (pl.col("ended") >= SINCE)).sort(
        "ended", descending=True)
    for r in shut.iter_rows(named=True):
        d = c(r["fips"])
        d.setdefault("shut", []).append([r["name"].strip().title(), (r["city"] or "").strip().title(), r["zip"],
                                         r["kind"], r["ended"][:7], REASON[r["code"]], r["beds"]])
    for d in counties.values():
        if "shut" in d:
            d["shut_n"] = len(d["shut"])
            d["shut_hosp"] = sum(1 for x in d["shut"] if "hospital" in x[3])
            d["shut"] = d["shut"][:10]
    print(f"[step10] sites: {act.height:,} active, {shut.height:,} left Medicare since {SINCE}: "
          f"{dict(shut.group_by('kind').len().iter_rows())}")

    # --- shortage areas, age, permits ---
    for f, v in hpsa().items():
        c(f).update(v)
    ages = age()
    for f, v in ages.items():
        c(f).update({k: v[k] for k in ("p65", "p65_share", "p65_growth", "pop_growth", "p65_added")})
    for f, u in permits().items():
        c(f)["permits"] = u
        if f in ages and ages[f]["pop25"]:
            c(f)["permits_per1k"] = round(1000 * u / ages[f]["pop25"], 1)

    # --- Medicare Advantage plans on sale: 2027 against 2026 ---
    st22 = stars()
    l26, l27 = _landscape("2026", name2fips), _landscape("2027", name2fips)
    had = {}
    for f, p in l26.select("fips", "payer").unique().iter_rows():
        had.setdefault(f, set()).add(p)
    now = {}
    for r in l27.iter_rows(named=True):
        e = now.setdefault(r["fips"], {}).setdefault(r["payer"], {"plans": 0, "snp": 0, "dsnp": 0, "stars": [], "cap": 0,
                                                                  "sanc": 0, "contracts": set()})
        e["plans"] += 1; e["snp"] += r["snp"]; e["dsnp"] += (r["snp_type"] or "").startswith("Dual")
        e["cap"] += r["capped"]; e["sanc"] += r["sanctioned"]; e["contracts"].add(r["contract"])
        if r["star"] is not None:
            e["stars"].append(r["star"])
    n_in = n_out = 0
    for f in set(had) | set(now):
        d, cur, old = c(f), now.get(f, {}), had.get(f, set())
        rows = []
        for p, e in sorted(cur.items(), key=lambda kv: -kv[1]["plans"]):
            ap = [st22[k][0] for k in e["contracts"] if k in st22 and st22[k][0]]
            rows.append([p, e["plans"], min(e["stars"]) if e["stars"] else None, max(e["stars"]) if e["stars"] else None,
                         round(sum(ap) / len(ap), 1) if ap else None, int(p not in old), e["cap"], e["dsnp"]])
        d["ma27"] = rows                       # [insurer, plans, lowest star, highest star, appointments star, new, capped plans, D-SNP plans]
        d["ma_in"] = [r[0] for r in rows if r[5]]
        d["ma_out"] = sorted(old - set(cur))
        d["ma27_n"] = len(rows)
        d["ma_low_star"] = sum(1 for r in rows if r[2] is not None and r[2] < 4)
        n_in += len(d["ma_in"]); n_out += len(d["ma_out"])
    print(f"[step10] Medicare Advantage 2027: {len(now):,} counties, {n_in:,} insurer entries, {n_out:,} exits")

    # --- state totals, for comparing a county with its state ---
    by_state = {}
    for f, d in counties.items():
        st = C.STATE_FIPS.get(f[:2])
        if st in C.STATES:
            by_state.setdefault(st, []).append(f)
    states = {}
    acos_by = acos()
    for st, fl in by_state.items():
        a = [ages[f] for f in fl if f in ages]
        p65, p65o = sum(x["p65"] for x in a), sum(x["p65_20"] for x in a)
        pop, popo = sum(x["pop25"] for x in a), sum(x["pop20"] for x in a)
        per = sum(counties[f].get("permits", 0) for f in fl)
        states[st] = {
            "rates": {"p65_share": round(100 * p65 / pop, 1) if pop else None,
                      "p65_growth": round(100 * (p65 / p65o - 1), 1) if p65o else None,
                      "pop_growth": round(100 * (pop / popo - 1), 1) if popo else None,
                      "permits_per1k": round(1000 * per / pop, 1) if pop else None},
            "shut_n": sum(counties[f].get("shut_n", 0) for f in fl),
            "shut_hosp": sum(counties[f].get("shut_hosp", 0) for f in fl),
            "hpsa_whole": sum(1 for f in fl if counties[f].get("hpsa") == "whole county"),
            "ma_in_counties": sum(1 for f in fl if counties[f].get("ma_in")),
            "ma_out_counties": sum(1 for f in fl if counties[f].get("ma_out")),
            "acos": acos_by.get(st, []),
        }
    json.dump({"counties": counties, "states": states,
               "meta": {"pos": POS_VINTAGE, "since": SINCE, "permits_year": PERMIT_YEAR, "age_years": list(AGE_YEARS),
                        "ma_years": ["2026", "2027"], "stars_year": "2027", "aco_year": "2026"}},
              open(OUT, "w"))
    print(f"[step10] wrote access.json: {len(counties):,} counties, {len(states)} states, "
          f"{sum(len(v['acos']) for v in states.values()):,} ACO-state rows")


if __name__ == "__main__":
    main()
