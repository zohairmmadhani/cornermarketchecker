"""
Step 6 - market signals beyond solo-doctor wind-downs.

Six county facts, each from a public CMS or Census file:

  1. Practices absorbed by a larger group: a practice in an older doctor
     directory that is no longer listed, with most of its clinicians now
     listed under one other organisation (the buyer is named).
     Also: primary-care physicians who were in a practice of 1-2 clinicians
     and are now in a group of 25+.
  2. Primary-care visits billed in a facility setting (hospital outpatient
     rates) - share of office visits billed with the "facility" place of
     service, 2022 vs 2024.
  3. Dual-eligible special-needs plan (D-SNP) members by county and insurer.
  4. Annual wellness visits per 100 traditional-Medicare patients, 2022 vs
     2024 (by where the billing clinician practises), and per solo doctor.
  5. Practice locations no longer listed: a location (organisation + ZIP)
     with primary-care clinicians in the older directory that is not listed
     now, and was not absorbed or re-registered at the same ZIP.
  6. Emergency visits per 1,000 traditional-Medicare patients (county) and
     urgent-care centres per 100,000 residents.

Inputs (data/raw/ext, made by the download step):
  dac_small_2024-12.parquet, dac_small_2025-12.parquet, dac_small_now.parquet,
  svc_small_2022.parquet, svc_small_2024.parquet, urgent_care.parquet,
  gv_county_2024.json; plus data/raw/cpsc.zip and data/raw/partb_full_2024.csv.

Output: data/processed/signals.json  (county, doctor, insurer and state blocks)
"""
from __future__ import annotations
import io
import json
import os
import re
import zipfile
import polars as pl
import config as C
import reference
from step5_payers import normalize_payer

EXT = os.path.join(C.RAW_DIR, "ext")
OUT = os.path.join(C.PROC_DIR, "signals.json")

SNAP_OLD = {"2024-12": "2024-12-03", "2025-12": "2025-11-19"}

PC_SPECS = {"FAMILY PRACTICE", "INTERNAL MEDICINE", "GENERAL PRACTICE", "GERIATRIC MEDICINE",
            "NURSE PRACTITIONER"}
PC_PHYS = {"FAMILY PRACTICE", "INTERNAL MEDICINE", "GENERAL PRACTICE", "GERIATRIC MEDICINE"}
PC_PTYPES = {"Family Practice", "Internal Medicine", "General Practice", "Geriatric Medicine",
             "Nurse Practitioner"}
EM_CODES = {"99202", "99203", "99204", "99205", "99211", "99212", "99213", "99214", "99215"}
AWV_CODES = {"G0402", "G0438", "G0439"}

# Organisation names that say "hospital or health system". Name-based only.
HOSP_WORDS = re.compile(
    r"\b(?:HOSPITAL|HEALTH ?SYSTEM|HEALTHCARE SYSTEM|MEDICAL CENTER|MEDICAL CENTRE|UNIVERSITY|"
    r"REGIONAL HEALTH|HEALTH NETWORK|HONORHEALTH|BANNER|DIGNITY|ADVENTHEALTH|"
    r"ATRIUM|ASCENSION|PROVIDENCE|SUTTER|INTERMOUNTAIN|NORTHWELL|BAYLOR|KAISER|MAYO|CLEVELAND CLINIC|"
    r"TRINITY|COMMONSPIRIT|HCA|TENET|SANFORD|ESSENTIA|GEISINGER|OCHSNER|SPECTRUM|COREWELL|"
    r"MERCY|\bST\b\.? |\bSAINT\b|BAPTIST|METHODIST|PRESBYTERIAN|ADVOCATE|AURORA)")
# Names that are not hospitals even when a hospital word appears (management companies,
# rehab and therapy billers), and sites that are not one physical clinic.
NOT_HOSP = re.compile(r"MANAGEMENT|REHAB|THERAPY|PHYSIOTHERAPY")
NOT_SITE = re.compile(r"TELEHEALTH|TELEMED|VIRTUAL|TELE-HEALTH|ONLINE")
# Groups whose internists work in hospitals, nursing homes or ERs, not neighbourhood primary care.
NOT_CLINIC = re.compile(r"HOSPITALIST|WOUND|DIALYSIS|HOSPICE|ANESTHES|RADIOLOG|HOSPITAL MEDICINE|INPATIENT|POST.?ACUTE|SKILLED NURSING|EMERGENCY|"
                        r"PLUSHCARE|THEORIA|COGENT|SOUND PHYSICIANS|EAGLE HOSPITAL|TEAMHEALTH|"
                        r"TELEHEALTH|TELEMED|VIRTUAL|TELE-HEALTH|ONLINE|"
                        r"SUICIDE|CRISIS|BEHAVIORAL|BEHAVIOURAL|COUNSEL|MENTAL|PSYCHIATR|RECOVERY|ADDICTION|SUBSTANCE|DETOX")
LARGE_GROUP = 25
MIN_PC_SHARE = 0.25     # a "group" a doctor joined must be at least a quarter primary care


# Words too common in practice names to show two names belong to the same organisation.
GENERIC = set("""HEALTH HEALTHCARE SYSTEM SYSTEMS MEDICAL MEDICINE GROUP GROUPS INC LLC PC PA PLLC LLP LP LTD CORP
CORPORATION COMPANY CO CENTER CENTERS CENTRE PHYSICIAN PHYSICIANS CLINIC CLINICS CARE PRIMARY ASSOCIATES FAMILY
PRACTICE PRACTICES OF THE AND AT IN FOR SERVICES SERVICE PARTNERS NETWORK MANAGEMENT SPECIALISTS SPECIALTY
INTERNAL HOSPITAL HOSPITALS MEMORIAL REGIONAL COMMUNITY GENERAL PROFESSIONAL PROFESSIONALS PROVIDERS
SENIOR SENIORS WELLNESS NORTH SOUTH EAST WEST CENTRAL NEW ST SAINT UNIVERSITY AMERICA AMERICAN NATIONAL
FOUNDATION ALLIANCE ADULT ADULTS CONSULTANTS SOLUTIONS OUTPATIENT AMBULATORY EMERGENCY DEPARTMENT ROOM
THERAPY PHYSICAL ORTHOPAEDIC ORTHOPEDIC""".split())
GENERIC |= {s.upper() for s in C.STATE_NAMES.values()} | {w for s in C.STATE_NAMES.values() for w in s.upper().split()}


def _first_word(s: str):
    """The first distinctive word of a name (the brand), or None."""
    return next((w for w in re.findall(r"[A-Z]{3,}", (s or "").upper()) if w not in GENERIC), None)


def is_rename(old: str, new: str, moved: int, new_before: int) -> bool:
    """Same organisation under a new name: the new organisation is mostly the old practice's own
    clinicians, both names start with the same distinctive word (the brand), and no hospital or health-system word was added."""
    fo, fn = _first_word(old), _first_word(new)
    if new_before > moved or not fo or fo != fn:
        return False
    return not (hosp_name(new) and not hosp_name(old))


def hosp_name(s: str) -> bool:
    s = (s or "").upper()
    return bool(HOSP_WORDS.search(s)) and not NOT_HOSP.search(s)


def _main_county() -> dict:
    zc = reference.zcta_county()
    return dict(zip(zc["zcta"].to_list(), zc["county_fips"].to_list()))


def _num(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def load_dirs():
    old = {k: pl.read_parquet(os.path.join(EXT, f"dac_small_{k}.parquet")) for k in SNAP_OLD}
    now = pl.read_parquet(os.path.join(EXT, "dac_small_now.parquet"))
    def prep(d):
        return d.with_columns(pl.col("zip").str.slice(0, 5).alias("zip5"),
                              pl.col("orgn").cast(pl.Int64, strict=False).alias("orgn"),
                              pl.col("org").fill_null(""))
    return {k: prep(v) for k, v in old.items()}, prep(now)


# ---------------------------------------------------------------- 1. absorbed
def absorptions(old: dict, now: pl.DataFrame, mc: dict):
    now_orgs = set(now.filter(pl.col("org") != "")["org"].unique().to_list())
    now_np = (now.filter(pl.col("org") != "").select("npi", "org", "fac").unique(["npi", "org"]))
    now_names = dict(now.filter(pl.col("org") != "").group_by("org").agg(pl.col("fac").first())
                     .iter_rows())
    now_size = dict(now.filter(pl.col("org") != "").group_by("org")
                    .agg(pl.col("npi").n_unique()).iter_rows())
    events, renames = {}, {}
    for snap in ("2024-12", "2025-12"):    # later snapshot overwrites: newest event wins
        d = old[snap].filter(pl.col("org") != "")
        size_then = dict(d.group_by("org").agg(pl.col("npi").n_unique()).iter_rows())
        g = d.group_by("org").agg(
            pl.col("fac").first().alias("name"),
            pl.col("npi").n_unique().alias("n"),
            pl.col("npi").filter(pl.col("spec").is_in(PC_SPECS)).n_unique().alias("pc"),
            pl.col("zip5").mode().sort().first().alias("zip5"),
            pl.col("zip5").n_unique().alias("sites"),
            pl.col("state").mode().sort().first().alias("state"),
        ).filter((pl.col("n") >= 3) & (pl.col("pc") >= 1) & ~pl.col("org").is_in(list(now_orgs)))
        members = d.filter(pl.col("org").is_in(g["org"].to_list())).select("org", "npi", "spec").unique(["org", "npi"])
        moved = members.join(now_np.rename({"org": "new_org"}), on="npi", how="inner")
        cnt = (moved.group_by(["org", "new_org"]).agg(
                    pl.col("npi").n_unique().alias("moved"),
                    pl.col("npi").filter(pl.col("spec").is_in(PC_SPECS)).n_unique().alias("pc_moved"))
                    .sort(["moved", "pc_moved", "new_org"], descending=[True, True, False])
                    .group_by("org", maintain_order=True).first())
        g = g.join(cnt, on="org", how="inner").filter(
            (pl.col("moved") >= 3) & (pl.col("moved") >= 0.5 * pl.col("n")) & (pl.col("pc_moved") >= 2))
        for r in g.iter_rows(named=True):
            buyer = now_names.get(r["new_org"], "")
            if NOT_CLINIC.search((r["name"] or "").upper()) or NOT_CLINIC.search((buyer or "").upper()):
                continue
            if is_rename(r["name"], buyer, int(r["moved"]), int(size_then.get(r["new_org"], 0))):
                renames[r["org"]] = {"from": snap, "name": (r["name"] or "").strip(), "now": (buyer or "").strip(),
                                     "moved": int(r["moved"]), "state": r["state"], "county": mc.get(r["zip5"])}
                events.pop(r["org"], None)
                continue
            renames.pop(r["org"], None)
            events[r["org"]] = {
                "from": snap, "name": (r["name"] or "").strip(), "buyer": (buyer or "").strip(),
                "buyer_size": int(now_size.get(r["new_org"], 0)),
                "clinicians": int(r["n"]), "moved": int(r["moved"]), "pc_moved": int(r["pc_moved"]),
                "sites": int(r["sites"]), "state": r["state"], "county": mc.get(r["zip5"]),
                "hospital_name": hosp_name(buyer),
            }
    return list(events.values()), list(renames.values())


def solo_to_group(old: dict, now: pl.DataFrame, mc: dict):
    """Primary-care MD/DOs in a 1-2 clinician practice in Dec 2024, now in a group of 25+."""
    o = old["2024-12"].filter(pl.col("spec").is_in(PC_PHYS) & pl.col("cred").is_in(["MD", "DO"]))
    small = (o.group_by("npi").agg(pl.col("orgn").max().alias("mx"))
               .filter(pl.col("mx").is_null() | (pl.col("mx") <= 2)))
    # share of each current organisation's clinicians who are in primary care
    pcs = (now.filter(pl.col("org") != "").unique(["org", "npi"]).group_by("org")
              .agg(pl.col("spec").is_in(PC_SPECS).mean().alias("pc_share")))
    n = now.filter(pl.col("npi").is_in(small["npi"].to_list())).join(pcs, on="org", how="left")
    # still listed in a small practice (or with no group): did not join a group
    still_small = set(n.filter(pl.col("orgn").is_null() | (pl.col("orgn") <= 2))["npi"].to_list())
    n = (n.filter(~pl.col("npi").is_in(list(still_small)) & (pl.col("orgn") >= LARGE_GROUP)
                  & (pl.col("pc_share") >= MIN_PC_SHARE)
                  & ~pl.col("fac").fill_null("").str.to_uppercase().str.contains(r"REHAB|THERAPY|PHYSIOTHERAPY"))
          .sort(["pc_share", "orgn", "org"], descending=[True, True, False]).unique("npi", keep="first"))
    rows = []
    for r in n.iter_rows(named=True):
        rows.append({"npi": r["npi"], "county": mc.get(r["zip5"]), "group": (r["fac"] or "").strip(),
                     "size": int(r["orgn"]), "hospital_name": hosp_name(r["fac"])})
    return rows


# ---------------------------------------------------------------- 5. closures
def closures(old: dict, now: pl.DataFrame, absorbed_orgs: set, mc: dict, benes: dict):
    d = old["2025-12"].filter(pl.col("org") != "")
    now_loc = set(zip(now["org"].to_list(), now["zip5"].to_list()))
    now_npi_zip = set(zip(now["npi"].to_list(), now["zip5"].to_list()))
    now_npi = set(now["npi"].to_list())
    npi_orgs = {}
    for a, b in now.filter(pl.col("org") != "").select("npi", "org").unique().iter_rows():
        npi_orgs.setdefault(a, set()).add(b)
    locs = d.group_by(["org", "zip5"]).agg(
        pl.col("fac").first().alias("name"), pl.col("city").first().alias("city"),
        pl.col("state").first().alias("state"),
        pl.col("npi").unique().alias("npis"),
        pl.col("npi").filter(pl.col("spec").is_in(PC_SPECS)).unique().alias("pc_npis"))
    # a primary-care site: 2+ primary-care clinicians, at least half the site's clinicians,
    # and no more than 50 in all (bigger listings are billing addresses, not one clinic)
    locs = locs.filter((pl.col("pc_npis").list.len() >= 2)
                       & (pl.col("pc_npis").list.len() >= 0.5 * pl.col("npis").list.len())
                       & (pl.col("npis").list.len() <= 50))
    out = []
    for r in locs.iter_rows(named=True):
        if (r["org"], r["zip5"]) in now_loc or r["org"] in absorbed_orgs or NOT_CLINIC.search((r["name"] or "").upper()):
            continue
        npis = r["npis"]
        same_zip = sum(1 for x in npis if (x, r["zip5"]) in now_npi_zip)
        if same_zip >= 0.5 * len(npis):      # re-registered at the same ZIP: not a closure
            continue
        succ = {}
        for x in npis:
            for o in npi_orgs.get(x, ()):
                succ[o] = succ.get(o, 0) + 1
        if succ and max(succ.values()) >= 0.5 * len(npis):   # moved together: not a closure
            continue
        gone = sum(1 for x in npis if x not in now_npi)
        out.append({"name": (r["name"] or "").strip(), "city": (r["city"] or "").title(),
                    "zip": r["zip5"], "state": r["state"], "county": mc.get(r["zip5"]),
                    "clinicians": len(npis), "pc": len(r["pc_npis"]),
                    "unlisted": gone,
                    "patients": int(sum(benes.get(x, 0) for x in r["pc_npis"]))})
    return out


# ------------------------------------------------- 2+4. facility share, AWV
def billing(shares: pl.DataFrame):
    res = {}
    per_npi = {}
    for yr in ("2022", "2024"):
        s = pl.read_parquet(os.path.join(EXT, f"svc_small_{yr}.parquet"))
        em = s.filter(pl.col("ptype").is_in(PC_PTYPES) & pl.col("code").is_in(EM_CODES))
        npi_em = em.group_by(["npi", "zip5"]).agg(
            pl.col("srvcs").filter(pl.col("pos") == "F").sum().alias("f"),
            pl.col("srvcs").sum().alias("t"))
        awv = s.filter(pl.col("code").is_in(AWV_CODES)).group_by(["npi", "zip5"]).agg(
            pl.col("srvcs").sum().alias("awv"))
        per_npi[yr] = {
            "fshare": {r[0]: (r[1] / r[2] if r[2] else None) for r in
                       npi_em.group_by("npi").agg(pl.col("f").sum(), pl.col("t").sum()).iter_rows()},
            "em": {r[0]: r[1] for r in npi_em.group_by("npi").agg(pl.col("t").sum()).iter_rows()},
            "awv": {r[0]: r[1] for r in awv.group_by("npi").agg(pl.col("awv").sum()).iter_rows()},
        }
        def spread(df, cols):
            return (df.join(shares.rename({"zcta": "zip5"}).select("zip5", "county_fips", "share"),
                            on="zip5", how="inner")
                      .group_by("county_fips").agg([(pl.col(c) * pl.col("share")).sum().alias(c) for c in cols]))
        res[yr] = {
            "em": {r["county_fips"]: r for r in spread(npi_em, ["f", "t"]).iter_rows(named=True)},
            "awv": {r["county_fips"]: r["awv"] for r in spread(awv, ["awv"]).iter_rows(named=True)},
        }
    # clinicians who switched to mostly facility billing
    switch = []
    a, b = per_npi["2022"], per_npi["2024"]
    for npi, f24 in b["fshare"].items():
        f22 = a["fshare"].get(npi)
        if f22 is None or f24 is None:
            continue
        if a["em"].get(npi, 0) >= 100 and b["em"].get(npi, 0) >= 100 and f22 < 0.5 <= f24:
            switch.append(npi)
    return res, per_npi, switch


# ------------------------------------------- 2b. who delivers primary care
NP_PT, PA_PT = "Nurse Practitioner", "Physician Assistant"
MD_PT = {"Family Practice", "Internal Medicine", "General Practice", "Geriatric Medicine"}


def np_role(shares: pl.DataFrame) -> dict:
    """
    By county: the share of Medicare primary-care office visits (99202-99215)
    billed by nurse practitioners in 2022 and 2024, and how many NPs and
    physician assistants billed 50+ such visits in 2024 from a practice there.
    Office visits are counted where the clinician practises.
    """
    sh = shares.rename({"zcta": "zip5"}).select("zip5", "county_fips", "share")
    out = {}
    for yr in ("2022", "2024"):
        s = pl.read_parquet(os.path.join(EXT, f"svc_small_{yr}.parquet")).filter(
            pl.col("code").is_in(EM_CODES) & pl.col("ptype").is_in(MD_PT | {NP_PT, PA_PT}))
        per = s.group_by(["npi", "ptype", "zip5"]).agg(pl.col("srvcs").sum().alias("v"))
        cty = (per.join(sh, on="zip5", how="inner")
               .with_columns((pl.col("v") * pl.col("share")).alias("w"),
                             ((pl.col("v") >= 50).cast(pl.Float64) * pl.col("share")).alias("n"))
               .group_by("county_fips").agg(
                   pl.col("w").sum().alias("all"),
                   pl.col("w").filter(pl.col("ptype") == NP_PT).sum().alias("np"),
                   pl.col("n").filter(pl.col("ptype") == NP_PT).sum().alias("np_n"),
                   pl.col("n").filter(pl.col("ptype") == PA_PT).sum().alias("pa_n")))
        for r in cty.iter_rows(named=True):
            k = out.setdefault(r["county_fips"], {})
            if r["all"] >= 500:
                k["np" + yr[2:]] = round(r["np"] / r["all"] * 100, 1)
            if yr == "2024":
                k["np_n"] = int(round(r["np_n"] or 0)); k["pa_n"] = int(round(r["pa_n"] or 0))
                k["npv24"] = int(round(r["np"] or 0)); k["pcv24"] = int(round(r["all"] or 0))
    return out


# ---------------------------------------------------------------- 3. D-SNP
def dsnp():
    z = zipfile.ZipFile(os.path.join(C.RAW_DIR, "cpsc.zip"))
    enr_name = next(n for n in z.namelist() if "Enrollment_Info" in n)
    con_name = next(n for n in z.namelist() if "Contract_Info" in n)
    rc = lambda n: pl.read_csv(io.BytesIO(z.read(n)), infer_schema_length=0, encoding="utf8-lossy")
    ci = rc(con_name).filter(pl.col("SNP Plan") == "Yes").filter(
        pl.col("Plan Name").str.to_uppercase().str.contains(r"D-SNP|DSNP|SNP-DE|DUAL|MEDI-MEDI|FIDE|HIDE"))
    ci = ci.select(pl.col("Contract ID").alias("contract"), pl.col("Plan ID").alias("plan"),
                   pl.col("Parent Organization").alias("parent"))
    enr = rc(enr_name).select(
        pl.col("Contract Number").alias("contract"), pl.col("Plan ID").alias("plan"),
        pl.col("FIPS State County Code").alias("fips"), pl.col("Enrollment").alias("enr"),
    ).filter(pl.col("enr") != "*").with_columns(pl.col("enr").cast(pl.Int64, strict=False)) \
     .filter(pl.col("enr").is_not_null() & (pl.col("fips").str.len_chars() == 5))
    d = enr.join(ci, on=["contract", "plan"], how="inner").with_columns(
        pl.col("parent").map_elements(normalize_payer, return_dtype=pl.Utf8).alias("payer"))
    d = d.with_columns(pl.col("fips").replace(C.COUNTY_FIPS_RENAMED) if hasattr(C, "COUNTY_FIPS_RENAMED") else pl.col("fips"))
    d = reference.ct_regionize(d.group_by(["fips", "payer"]).agg(pl.col("enr").sum()), "fips", "enr")
    by_cty = {r[0]: int(r[1]) for r in d.group_by("fips").agg(pl.col("enr").sum()).iter_rows()}
    by_cp = {}
    for r in d.group_by(["fips", "payer"]).agg(pl.col("enr").sum()).iter_rows():
        by_cp.setdefault(r[0], {})[r[1]] = int(r[2])
    return by_cty, by_cp


# ------------------------------------------------------- 6. ER, urgent care
def geo_variation():
    rows = json.load(open(os.path.join(EXT, "gv_county_2024.json")))
    out = {}
    for r in rows:
        cd = (r.get("BENE_GEO_CD") or "").zfill(5)
        if not cd.isdigit() or cd.endswith("000"):
            continue
        def f(k):
            v = r.get(k)
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        out[cd] = {"er": f("ER_VISITS_PER_1000_BENES"), "ma_rate": f("MA_PRTCPTN_RATE"),
                   "ffs": f("BENES_OM_CNT") or f("BENES_FFS_CNT"), "benes": f("BENES_TOTAL_CNT")}
    return out


def urgent_care(mc: dict):
    u = pl.read_parquet(os.path.join(EXT, "urgent_care.parquet"))
    out = {}
    for r in u.iter_rows(named=True):
        c = mc.get(r["zip5"])
        if c:
            out[c] = out.get(c, 0) + 1
    return out


def main() -> None:
    mc = _main_county()
    shares = reference.zcta_county_shares()
    old, now = load_dirs()
    pb = pl.read_csv(os.path.join(C.RAW_DIR, "partb_full_2024.csv"), infer_schema_length=0,
                     columns=["Rndrng_NPI", "Tot_Benes", "Bene_Dual_Cnt"])
    benes = {r[0]: (_num(r[1]) or 0) for r in pb.select("Rndrng_NPI", "Tot_Benes").iter_rows()}
    dual = {r[0]: (_num(r[2]), _num(r[1])) for r in pb.iter_rows()}

    ab, rn = absorptions(old, now, mc)
    print(f"[step6] renamed or re-registered (left out): {len(rn):,}")
    print(f"[step6] absorbed practices: {len(ab):,}; with hospital-type buyer name: "
          f"{sum(1 for x in ab if x['hospital_name']):,}")
    s2g = solo_to_group(old, now, mc)
    print(f"[step6] solo/small primary-care physicians now in a group of {LARGE_GROUP}+: {len(s2g):,}")
    absorbed_names = {(x["name"], x["state"]) for x in ab + rn}
    d25 = old["2025-12"].filter(pl.col("org") != "").select("org", "fac", "state").unique("org")
    absorbed_orgs = {r[0] for r in d25.iter_rows() if ((r[1] or "").strip(), r[2]) in absorbed_names}
    cl = closures(old, now, absorbed_orgs, mc, benes)
    print(f"[step6] practice locations no longer listed: {len(cl):,}")
    bill, per_npi, switch = billing(shares)
    print(f"[step6] primary-care clinicians who switched to mostly facility billing: {len(switch):,}")
    ds_cty, ds_cp = dsnp()
    print(f"[step6] D-SNP members: {sum(ds_cty.values()):,} in {len(ds_cty):,} counties")
    gv = geo_variation()
    uc = urgent_care(mc)
    pop = dict(reference.county_population().iter_rows())

    switch_cty = {}
    npi_zip = {}
    s24 = pl.read_parquet(os.path.join(EXT, "svc_small_2024.parquet")).select("npi", "zip5").unique("npi")
    npi_zip = dict(s24.iter_rows())
    for npi in switch:
        c = mc.get(npi_zip.get(npi))
        if c:
            switch_cty[c] = switch_cty.get(c, 0) + 1

    counties = {}
    def cget(c):
        return counties.setdefault(c, {})
    for x in ab:
        if x["county"]:
            k = cget(x["county"]); k["absorbed"] = k.get("absorbed", 0) + 1
            k["absorbed_clin"] = k.get("absorbed_clin", 0) + x["moved"]
            if x["hospital_name"]:
                k["absorbed_hosp"] = k.get("absorbed_hosp", 0) + 1
    for x in s2g:
        if x["county"]:
            k = cget(x["county"]); k["to_group"] = k.get("to_group", 0) + 1
    for x in cl:
        if x["county"]:
            k = cget(x["county"]); k["closed"] = k.get("closed", 0) + 1
            k["closed_clin"] = k.get("closed_clin", 0) + x["clinicians"]
            k["closed_pat"] = k.get("closed_pat", 0) + x["patients"]
    for c in set(bill["2022"]["em"]) | set(bill["2024"]["em"]):
        k = cget(c)
        for yr, key in (("2022", "fac22"), ("2024", "fac24")):
            e = bill[yr]["em"].get(c)
            if e and e["t"] >= 500:
                k[key] = round(e["f"] / e["t"] * 100, 1)
            if e and yr == "2024":
                k["fe24"] = int(round(e["f"])); k["te24"] = int(round(e["t"]))
    for c, n in switch_cty.items():
        cget(c)["fac_switch"] = n
    for c, g in gv.items():
        k = cget(c)
        if g["er"] is not None:
            k["er"] = round(g["er"])
            if g["benes"]:
                k["bn"] = int(g["benes"]); k["ern"] = int(round(g["er"] * g["benes"] / 1000))
                if g["ma_rate"] is not None:
                    k["man"] = int(round(g["ma_rate"] * g["benes"]))
        if g["ma_rate"] is not None:
            k["ma_rate"] = round(g["ma_rate"] * 100, 1)
        ffs = g["ffs"]
        if ffs and bill["2024"]["awv"].get(c) is not None:
            k["ffsn"] = int(ffs); k["awvn24"] = int(round(bill["2024"]["awv"][c]))
        if ffs and ffs >= 500:
            for yr, key in (("2022", "awv22"), ("2024", "awv24")):
                a = bill[yr]["awv"].get(c)
                if a is not None:
                    k[key] = round(a / ffs * 100, 1)
    for c, v in np_role(shares).items():
        cget(c).update(v)
    for c, n in ds_cty.items():
        cget(c)["dsnp"] = n
    for c, n in uc.items():
        k = cget(c); k["uc"] = n
        if pop.get(c):
            k["uc_per100k"] = round(n / pop[c] * 100000, 1)

    # per solo doctor (only the NPIs the map shows are written; step4 filters)
    doctors = {}
    pin_npis = set(pl.read_parquet(os.path.join(C.PROC_DIR, "vulnerable_pcps.parquet"))["NPI"].cast(pl.Utf8).to_list())
    for npi in pin_npis:
        dv = dual.get(npi)
        doctors[npi] = {"awv22": int(per_npi["2022"]["awv"].get(npi, 0)),
                        "awv24": int(per_npi["2024"]["awv"].get(npi, 0)),
                        "dual_pct": (round(dv[0] / dv[1] * 100) if dv and dv[0] is not None and dv[1] else None)}

    json.dump({
        "now": C.read_vintage().get("care_compare", {}).get("modified"),
        "snapshots": SNAP_OLD,
        "counties": counties,
        "absorptions": ab, "renames": rn, "closures": cl, "to_group": s2g,
        "dsnp_by_county_payer": ds_cp,
        "doctors": doctors,
        "facility_switch_total": len(switch),
    }, open(OUT, "w"))
    C.update_vintage(
        dac_archive={"name": "CMS Doctors and Clinicians national file — archived releases "
                             "(2024-12-03, 2025-11-19)", "modified": "2025-11-19",
                     "url": "https://data.cms.gov/provider-data/archived-data/doctors-clinicians",
                     "landing": "https://data.cms.gov/provider-data/archived-data/doctors-clinicians"},
        partb_service={"name": "CMS Medicare Physician & Other Practitioners — by Provider and Service "
                               "(2022 and 2024)", "modified": "2024",
                       "url": "https://data.cms.gov/provider-summary-by-type-of-service/medicare-physician-other-practitioners/medicare-physician-other-practitioners-by-provider-and-service",
                       "landing": "https://data.cms.gov/provider-summary-by-type-of-service/medicare-physician-other-practitioners/medicare-physician-other-practitioners-by-provider-and-service"},
        geo_variation={"name": "CMS Medicare Geographic Variation — by National, State & County (2024)",
                       "modified": "2024",
                       "url": "https://data.cms.gov/summary-statistics-on-use-and-payments/medicare-geographic-comparisons/medicare-geographic-variation-by-national-state-county",
                       "landing": "https://data.cms.gov/summary-statistics-on-use-and-payments/medicare-geographic-comparisons/medicare-geographic-variation-by-national-state-county"},
        nppes={"name": "CMS NPPES national provider registry (December 2026) — urgent-care organisations",
               "modified": "2026-12",
               "url": "https://download.cms.gov/nppes/NPI_Files.html",
               "landing": "https://download.cms.gov/nppes/NPI_Files.html"},
    )
    print(f"[step6] wrote signals.json: {len(counties):,} counties, {len(doctors):,} clinicians")


if __name__ == "__main__":
    main()
