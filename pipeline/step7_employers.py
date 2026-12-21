"""
Step 7 - employers: who pays for care through work, by county and ZIP code.

Inputs (downloaded once into data/raw/emp/):
  cbp22co.zip, cbp19co.zip   Census County Business Patterns: jobs and workplaces by size, 2019 and 2022
  acsdt5y2023-*.dat          ACS 5-year 2023 tables: B27010 coverage by age, B23025 employment,
                             B19013 household income, C16002 households with limited English
  F_5500_2024_Latest.zip     Department of Labor Form 5500 filings: employer health plans (100+ members)
  data/raw/ext/worksite_raw.parquet  registry organisations named like workplace / occupational clinics

Output: data/processed/employers.json  {"counties": {...}, "zips": {...}, "notes": {...}}
"""
from __future__ import annotations
import io
import json
import os
import re
import subprocess
import zipfile
import polars as pl
import config as C
import reference

E_DIR = os.path.join(C.RAW_DIR, "emp")
OUT = os.path.join(C.PROC_DIR, "employers.json")
ACS = "https://www2.census.gov/programs-surveys/acs/summary_file/2023/table-based-SF/data/5YRData/acsdt5y2023-{t}.dat"
CBP = "https://www2.census.gov/programs-surveys/cbp/datasets/{y}/cbp{yy}co.zip"
F5500 = "https://www.askebsa.dol.gov/FOIA%20Files/2024/Latest/F_5500_2024_Latest.zip"
FILES = {"b27010.dat": ACS.format(t="b27010"), "b23025.dat": ACS.format(t="b23025"),
         "b19013.dat": ACS.format(t="b19013"), "c16002.dat": ACS.format(t="c16002"),
         "cbp22co.zip": CBP.format(y=2022, yy=22), "cbp19co.zip": CBP.format(y=2019, yy=19),
         "f5500_2024.zip": F5500}


def fetch() -> None:
    os.makedirs(E_DIR, exist_ok=True)
    for f, url in FILES.items():
        p = os.path.join(E_DIR, f)
        if not os.path.exists(p):
            print(f"[step7] downloading {url}")
            subprocess.run(["curl", "-sSfL", "-g", "-o", p, url], check=True)


def _acs(name: str, cols: list[str]) -> pl.DataFrame:
    d = pl.read_csv(os.path.join(E_DIR, name), separator="|", infer_schema_length=0, columns=["GEO_ID"] + cols)
    return d.with_columns([pl.col(c).cast(pl.Float64, strict=False) for c in cols])


def coverage() -> pl.DataFrame:
    """Under-65 coverage: employer-based (alone or with other cover), Medicaid, none."""
    e = lambda *n: [f"B27010_E{i:03d}" for i in n]
    tot, emp, mcd, none = e(2, 18, 34), e(4, 11, 12, 20, 27, 28, 36, 43, 44), e(7, 13, 23, 29, 39, 46), e(17, 33, 50)
    d = _acs("b27010.dat", sorted(set(tot + emp + mcd + none)))
    s = lambda cs: pl.sum_horizontal([pl.col(c) for c in cs])
    d = d.select("GEO_ID", s(tot).alias("u65"), s(emp).alias("emp_c"), s(mcd).alias("mcd_c"), s(none).alias("unins_c"))
    inc = _acs("b19013.dat", ["B19013_E001"]).rename({"B19013_E001": "income"})
    lep = _acs("c16002.dat", ["C16002_E001", "C16002_E004", "C16002_E007", "C16002_E010", "C16002_E013"])
    lep = lep.select("GEO_ID", pl.when(pl.col("C16002_E001") > 0).then(
        (100 * (pl.col("C16002_E004") + pl.col("C16002_E007") + pl.col("C16002_E010")
                + pl.col("C16002_E013")) / pl.col("C16002_E001")).round(1)).otherwise(None).alias("lep"))
    wk = _acs("b23025.dat", ["B23025_E004"]).rename({"B23025_E004": "workers"})
    return d.join(inc, on="GEO_ID", how="left").join(lep, on="GEO_ID", how="left").join(wk, on="GEO_ID", how="left")


def cbp(year: int) -> dict:
    yy = str(year)[2:]
    z = zipfile.ZipFile(os.path.join(E_DIR, f"cbp{yy}co.zip"))
    d = pl.read_csv(io.BytesIO(z.read(z.namelist()[0])), infer_schema_length=0)
    d = d.filter(pl.col("naics").str.starts_with("------"))
    n = lambda c: pl.col(c).cast(pl.Int64, strict=False).fill_null(0)
    big = [c for c in ("n500_999", "n1000") if c in d.columns]
    d = d.select((pl.col("fipstate") + pl.col("fipscty")).alias("fips"), n("emp").alias("emp"), n("est").alias("est"),
                 (n("n100_249") + n("n250_499") + sum(n(c) for c in big)).alias("est100"),
                 sum(n(c) for c in big).alias("est500"))
    return {r["fips"]: r for r in d.iter_rows(named=True)}


def _phone(s) -> str:
    d = re.sub(r"\D", "", s or "")
    return f"({d[:3]}) {d[3:6]}-{d[6:10]}" if len(d) == 10 else ""


# What kind of sponsor files the plan. Only "employer" and "health_provider" are single employers whose staff
# are mostly local; the others pool workers from many companies, so they are poor first calls for a local clinic.
PEO = re.compile(r"INSPERITY|TRINET|JUSTWORKS|VENSURE|PAYCHEX|ADP TOTALSOURCE|TOTALSOURCE|QUESTCO|OASIS|"
                 r"EMPLOYEE SOLUTIONS|\bPEO\b|PROFESSIONAL EMPLOYER|STAFFING|EMPLOYERS RESOURCE|CHAMBER OF COMMERCE|"
                 r"ASSOCIATION HEALTH|AMERICAN FARM BUREAU|BENEFIT TRUST OF")
UNION = re.compile(r"TEAMSTERS|\bLOCAL\s*\d|\bUNION\b|\bIBEW\b|UFCW|SEIU|CARPENTERS|LABORERS|PLUMBERS|PIPEFITTERS|"
                   r"ELECTRICAL WORKERS|OPERATING ENGINEERS|IRONWORKERS|IRON WORKERS|BRICKLAYERS|PAINTERS|SHEET METAL|"
                   r"WELFARE FUND|HEALTH FUND|TRUST FUND|JOINT BOARD|BENEFIT FUND|HEALTH AND WELFARE")
PROVIDER = re.compile(r"HOSPITAL|MEDICAL CENTER|HEALTH SYSTEM|HEALTHCARE SYSTEM|HEALTH CARE SYSTEM|COMMUNITY HEALTH|"
                      r"HEALTH CENTER|BEHAVIORAL|CLINIC\b|CLINICS\b|PHYSICIANS|MEDICAL GROUP|HEALTH SERVICES|"
                      r"HEALTHCARE ASSOCIATION|HEALTH ASSOCIATION|REGIONAL HEALTH|HEALTH NETWORK|MEDICAL ASSOCIATES|"
                      r"^(?!.*UNITED ?HEALTH)(?!.*HEALTH ?CARE SERVICE CORP)[A-Z .&'-]+ HEALTH ?CARE(,? INC\.?| CORP)?$|NURSING|SENIOR LIVING")


def sponsor_kind(name: str, ent: str, cb: str) -> str:
    n = (name or "").upper()
    if ent == "1" or UNION.search(n):
        return "union_or_multiemployer_fund"
    if PEO.search(n):
        return "staffing_or_pooled_plan"
    if ent == "3":
        return "multiple_employer_plan"
    if PROVIDER.search(n):
        return "health_provider"
    return "employer"


def health_plans(main_cty: dict) -> dict:
    z = zipfile.ZipFile(os.path.join(E_DIR, "f5500_2024.zip"))
    name = next(n for n in z.namelist() if n.lower().endswith(".csv") and "layout" not in n.lower())
    d = pl.read_csv(io.BytesIO(z.read(name)), infer_schema_length=0, encoding="utf8-lossy", truncate_ragged_lines=True)
    d = d.filter(pl.col("TYPE_WELFARE_BNFT_CODE").fill_null("").str.contains("4A"))
    zipc = pl.when(pl.col("SPONS_DFE_LOC_US_ZIP").fill_null("") != "").then(pl.col("SPONS_DFE_LOC_US_ZIP")) \
             .otherwise(pl.col("SPONS_DFE_MAIL_US_ZIP")).str.slice(0, 5)
    city = pl.when(pl.col("SPONS_DFE_LOC_US_CITY").fill_null("") != "").then(pl.col("SPONS_DFE_LOC_US_CITY")) \
             .otherwise(pl.col("SPONS_DFE_MAIL_US_CITY"))
    addr = pl.when(pl.col("SPONS_DFE_LOC_US_ADDRESS1").fill_null("") != "").then(pl.col("SPONS_DFE_LOC_US_ADDRESS1")) \
             .otherwise(pl.col("SPONS_DFE_MAIL_US_ADDRESS1"))
    d = d.select(pl.col("SPONS_DFE_EIN").alias("ein"), pl.col("SPONSOR_DFE_NAME").alias("name"), zipc.alias("zip"),
                 city.alias("city"), addr.alias("addr"), pl.col("SPONS_DFE_PHONE_NUM").alias("phone"),
                 pl.col("TYPE_PLAN_ENTITY_CD").fill_null("").alias("ent"),
                 pl.col("COLLECTIVE_BARGAIN_IND").fill_null("").alias("cb"),
                 pl.max_horizontal(pl.col("TOT_ACTIVE_PARTCP_CNT").cast(pl.Int64, strict=False),
                                   pl.col("TOT_PARTCP_BOY_CNT").cast(pl.Int64, strict=False)).fill_null(0).alias("lives"))
    # One row per employer: its largest health plan.
    d = d.sort("lives", descending=True).unique(subset="ein", keep="first")
    out = {}
    for r in d.iter_rows(named=True):
        c = main_cty.get(r["zip"])
        if not c or not r["lives"]:
            continue
        k = out.setdefault(c, {"hp_n": 0, "hp_lives": 0, "top": []})
        k["hp_n"] += 1; k["hp_lives"] += r["lives"]
        ad = (r["addr"] or "").title() if re.search(r"\d", r["addr"] or "") else ""   # "Legal Department" is not an address
        k["top"].append((r["lives"], r["name"], (r["city"] or "").title(), ad, _phone(r["phone"]),
                         sponsor_kind(r["name"], r["ent"], r["cb"])))
    for k in out.values():
        k["top"] = [[n, c, l, a, ph, kd] for l, n, c, a, ph, kd in sorted(k["top"], reverse=True)[:8]]
    return out


WORKSITE_VENDORS = re.compile(r"MARATHON HEALTH|CROSSOVER HEALTH|PREMISE HEALTH|EVERSIDE|VERA WHOLE HEALTH|PALADINA|"
                              r"ACTIVATE HEALTHCARE|CAREATC|NEXT LEVEL HEALTH|PROXIMITY HEALTH|"
                              r"\b(ON|NEAR)[- ]?SITE (HEALTH|CARE|CLINIC|MEDICAL|PRIMARY)|"
                              r"WORKSITE|WORK SITE|EMPLOYEE HEALTH|WORKPLACE HEALTH")
NOT_WORKPLACE = re.compile(r"PSYCH|ALLERG|PODIATR|\bEYE\b|VISION|OPTOM|INFUSION|\bIV\b|DERMA|WOUND|SLEEP|"
                           r"MOBILE X|VACCIN|SENIOR|NURSING HOME|ASSISTED|SNF|PEDIATRIC|SCHOOL")
OCC = re.compile(r"OCCUPATIONAL|CONCENTRA|WORKCARE|U\.?S\.? HEALTHWORKS")
NOT_CARE = re.compile(r"PHARMAC|DENTAL|DME|SUPPLY|LAB\b|LABORATOR|IMAGING|RADIOLOG|AMBULANCE|TRANSPORT|"
                      r"HOME HEALTH|HOSPICE|THERAPY|REHAB|STAFFING|DIALYSIS|SLEEP|HEARING")


# Clinics and primary-care / occupational-medicine clinicians only (not therapy, psychiatry, imaging).
CARE_TAX = re.compile(r"261Q|207Q|207R|208D|363L|363A|2083")


def worksite(main_cty: dict) -> dict:
    p = os.path.join(C.RAW_DIR, "ext", "worksite_raw.parquet")
    if not os.path.exists(p):
        return {}
    d = pl.read_parquet(p)
    out = {}
    for r in d.iter_rows(named=True):
        nm = f"{r['name'] or ''} | {r['dba'] or ''}".upper()
        if NOT_CARE.search(nm) or not CARE_TAX.match(r["tax"] or ""):
            continue
        kind = ("ws" if WORKSITE_VENDORS.search(nm) and not NOT_WORKPLACE.search(nm)
                else ("occ" if OCC.search(nm) else None))
        c = main_cty.get(r["zip5"])
        if kind and c:
            k = out.setdefault(c, {"ws": 0, "occ": 0, "clin": []})
            k[kind] += 1
            nm = r["dba"] if r["dba"] and r["dba"] != "<UNAVAIL>" else r["name"]
            # Up to 40 workplace clinics and 8 occupational sites named, so workplace clinics are never crowded out by occupational sites.
            if sum(1 for x in k["clin"] if x[3] == kind) < (40 if kind == "ws" else 8):
                k["clin"].append([nm, (r["city"] or "").title(), r["zip5"], kind])
    for k in out.values():
        k["clin"].sort(key=lambda x: x[3] != "ws")
    return out


def zip_towns() -> dict:
    """ZIP -> the town most clinicians there list as their city (Care Compare), to name ZIPs in plain words."""
    p = os.path.join(C.RAW_DIR, "ext", "dac_small_now.parquet")
    if not os.path.exists(p):
        return {}
    d = pl.read_parquet(p).select(pl.col("zip").cast(pl.Utf8).str.slice(0, 5).alias("z"), pl.col("city"))
    d = d.filter(pl.col("city").is_not_null()).group_by("z", "city").len().sort("len", descending=True).unique("z", keep="first")
    return {z: (c or "").title() for z, c in zip(d["z"].to_list(), d["city"].to_list())}


def main() -> None:
    fetch()
    zc = reference.zcta_county()
    main_cty = dict(zip(zc["zcta"].to_list(), zc["county_fips"].to_list()))
    cov = coverage()
    c22, c19 = cbp(2022), cbp(2019)
    hp = health_plans(main_cty)
    ws = worksite(main_cty)
    pct = lambda a, b: round(100 * a / b, 1) if a is not None and b else None
    fin = lambda v: v if isinstance(v, (int, float)) and v == v else None
    counties = {}
    for r in cov.filter(pl.col("GEO_ID").str.starts_with("0500000US")).iter_rows(named=True):
        f = r["GEO_ID"][-5:]
        k = {"u65": int(r["u65"] or 0), "cov_emp": pct(r["emp_c"], r["u65"]), "cov_mcd": pct(r["mcd_c"], r["u65"]),
             "cov_none": pct(r["unins_c"], r["u65"]), "income": int(r["income"]) if r["income"] and r["income"] > 0 else None,
             "lep": fin(r["lep"]), "workers": int(r["workers"] or 0),
             # raw counts, for whole-state rates
             "u65_emp": int(r["emp_c"] or 0), "u65_mcd": int(r["mcd_c"] or 0), "u65_none": int(r["unins_c"] or 0)}
        counties[f] = k
    for f, r in c22.items():
        k = counties.setdefault(f, {})
        k.update(jobs=r["emp"], est=r["est"], est100=r["est100"], est500=r["est500"])
        o = c19.get(f)
        if o and o["emp"] >= 1000 and r["emp"]:
            k["jobs19"] = o["emp"]; k["job_growth"] = pct(r["emp"] - o["emp"], o["emp"])
        if k.get("workers") and r["emp"]:
            k["jobs_per_worker"] = round(r["emp"] / k["workers"], 2)
    for f, v in hp.items():
        counties.setdefault(f, {}).update(v)
    for f, v in ws.items():
        counties.setdefault(f, {}).update(v)
    towns = zip_towns()
    zips = {}
    for r in cov.filter(pl.col("GEO_ID").str.starts_with("860Z200US")).iter_rows(named=True):
        if not r["u65"] or r["u65"] < 200:
            continue
        zips[r["GEO_ID"][-5:]] = [int(r["u65"]), pct(r["emp_c"], r["u65"]), pct(r["mcd_c"], r["u65"]),
                                  pct(r["unins_c"], r["u65"]), int(r["income"]) if r["income"] and r["income"] > 0 else None,
                                  fin(r["lep"]), main_cty.get(r["GEO_ID"][-5:]), towns.get(r["GEO_ID"][-5:])]
    json.dump({"counties": counties, "zips": zips}, open(OUT, "w"), allow_nan=False)
    print(f"[step7] wrote employers.json: {len(counties):,} counties, {len(zips):,} ZIP codes, "
          f"{sum(v.get('hp_n', 0) for v in counties.values()):,} employer health plans, "
          f"{sum(v.get('ws', 0) for v in counties.values()):,} workplace clinics, "
          f"{sum(v.get('occ', 0) for v in counties.values()):,} occupational-health sites")


if __name__ == "__main__":
    main()
