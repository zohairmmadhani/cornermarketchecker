"""
What a primary-care visit pays, by county.

Sources
  - CMS Physician Fee Schedule relative value file (latest January release): relative
    values, the conversion factor, geographic indices and the county list for each pricing area.
  - CMS hospital outpatient Addendum B: national rate for G0463 (hospital clinic visit), the
    fee a hospital adds when the same visit is billed in a hospital outpatient department.
    The file sits behind a licence click-through, so the one rate used is recorded in HOSPITAL_CLINIC_VISIT.
  - KFF Medicaid-to-Medicare fee index (state Medicaid physician fees as a share of Medicare).

Output: data/processed/payment.json
  counties[fips] = {"pay": [area name, 99213, 99214, 99214 in a facility, G0439, G0438, 99490]}
  states[ST]     = {"mcd_pc": primary-care index, "mcd_all": all-services index}
Rates are what Medicare pays a physician; a nurse practitioner billing under their own
number is paid 85% of them.
"""
from __future__ import annotations
import csv, io, json, os, re, zipfile
import requests
import config as C

OUT = os.path.join(C.PROC_DIR, "payment.json")
PFS_PAGE = "https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files"
KFF = "https://www.kff.org/medicaid/state-indicator/medicaid-to-medicare-fee-index/"
# G0463, national unadjusted rate, October 2026 Addendum B (cms.gov hospital outpatient quarterly addenda).
HOSPITAL_CLINIC_VISIT = {"rate": 136.02, "period": "October 2026"}
CODES = ["99213", "99214", "G0439", "G0438", "99490"]
UA = {"User-Agent": "Mozilla/5.0 (data pipeline)"}
ALIAS = {"ORAGNGE": "ORANGE", "DADE": "MIAMI-DADE", "CONTR COSTA": "CONTRA COSTA"}


def _norm(s: str) -> str:
    s = s.upper().replace("SAINT ", "ST. ").replace("'", "").strip()
    s = re.sub(r"\s+(COUNTY|PARISH|CNTY|BOROUGH|CENSUS AREA|MUNICIPALITY)$", "", s)
    return ALIAS.get(s, s)


def _latest_zip() -> tuple[str, str]:
    html = requests.get(PFS_PAGE, headers=UA, timeout=60).text
    pages = sorted(set(re.findall(r'pfs-relative-value-files/(rvu\d\d[a-z])"', html)))
    for name in reversed(pages):
        sub = requests.get(f"{PFS_PAGE}/{name}", headers=UA, timeout=60).text
        m = re.search(r'href="(/files/zip/[^"]+\.zip)"', sub)
        if m:
            return name, "https://www.cms.gov" + m.group(1)
    raise RuntimeError("no fee schedule file found")


def main() -> None:
    name, url = _latest_zip()
    year = 2000 + int(name[3:5])
    path = os.path.join(C.RAW_DIR, "ext", f"pfs_{name}.zip")
    if not os.path.exists(path):
        open(path, "wb").write(requests.get(url, headers=UA, timeout=300).content)
    z = zipfile.ZipFile(path)
    pick = lambda pat: next(n for n in z.namelist() if re.search(pat, n, re.I))
    read = lambda n: list(csv.reader(io.TextIOWrapper(z.open(n), encoding="latin-1")))

    rv, cf = {}, None
    for r in read(pick(r"PPRRVU.*\.csv$")):
        if r and r[0] in CODES and not r[1]:
            rv[r[0]] = (float(r[5]), float(r[6]), float(r[8]), float(r[10]))   # work, office PE, facility PE, malpractice
            cf = float(r[27])
    # Pricing areas: (state, number) -> indices. Work index without the 1.0 floor.
    area = {}
    for r in read(pick(r"GPCI.*\.csv$")):
        if len(r) >= 8 and re.fullmatch(r"[A-Z]{2}", r[1].strip()):
            area[(r[1].strip(), r[2].strip())] = (r[3].strip().rstrip("*"), float(r[4]), float(r[6]), float(r[7]))

    def pay(code, a, facility=False):
        w, pe, fpe, mp = rv[code]
        return round((w * a[1] + (fpe if facility else pe) * a[2] + mp * a[3]) * cf, 2)

    # County list of each area. Named counties first; everything else is the state's "rest" area.
    name_st = {v.upper(): k for k, v in C.STATE_NAMES.items()}
    named, rest, st = {}, {}, None
    for r in read(pick(r"LOCCO.*\.csv$")):
        if len(r) < 5 or not re.fullmatch(r"\d{5}", r[0].strip()):
            continue
        st = name_st.get(r[2].strip().upper(), st) if r[2].strip() else st
        num, cty = r[1].strip(), r[4].upper()
        if st is None or (st, num) not in area:
            continue
        if cty.startswith("ALL "):
            rest[st] = num
            continue
        if st == "DC":   # one area spanning DC and named Maryland and Virginia suburbs
            rest["DC"] = num
            for s2, names in (("VA", ["ALEXANDRIA CITY", "ARLINGTON", "FAIRFAX", "FAIRFAX CITY", "FALLS CHURCH CITY"]),
                              ("MD", ["MONTGOMERY", "PRINCE GEORGES"])):
                for n in names:
                    named[(s2, n)] = ("DC", num)
            continue
        for n in re.split(r",|/|;| AND ", cty):
            n = _norm(n)
            if n:
                named[(st, n)] = (st, num)

    geo = json.load(open(os.path.join(C.GEO_DIR, "us_counties.geojson")))
    counties, miss = {}, 0
    for f in geo["features"]:
        p = f["properties"]
        s = p.get("st")
        key = named.get((s, _norm(p["NAME"]))) or ((s, rest[s]) if s in rest else None)
        if not key or key not in area:
            miss += 1
            continue
        a = area[key]
        counties[p["GEOID"]] = {"pay": [a[0].title().replace("Dc + Md/Va", "DC and Maryland/Virginia").replace(" Of ", " of ").replace(" Cnty", " County"), pay("99213", a), pay("99214", a), pay("99214", a, True),
                                        pay("G0439", a), pay("G0438", a), pay("99490", a)]}

    states = {}
    try:
        html = requests.get(KFF, headers=UA, timeout=60).text
        m = re.search(r'"gdocsObject":\[\["(\d{4})",(\[\[.*?\]\])\]', html)
        rows = json.loads(m.group(2))
        for r in rows[2:]:
            s = name_st.get(r[0].upper())
            if s and r[2] not in ("N/A", ""):
                states[s] = {"mcd_pc": float(r[2]), "mcd_all": float(r[1]) if r[1] not in ("N/A", "") else None}
        kff_year = int(m.group(1))
    except Exception as e:   # the index is a courtesy source; the build goes on without it
        print(f"[step16] Medicaid fee index not read: {e}")
        kff_year = None

    json.dump({"counties": counties, "states": states,
               "meta": {"fee_schedule_year": year, "release": name, "conversion_factor": cf,
                        "hospital_clinic_visit": HOSPITAL_CLINIC_VISIT, "medicaid_index_year": kff_year,
                        "np_share": 0.85}}, open(OUT, "w"))
    print(f"[step16] {len(counties):,} counties priced ({miss} unmatched), {len(states)} states with a Medicaid index, "
          f"{year} fee schedule, conversion factor {cf}")


if __name__ == "__main__":
    main()
