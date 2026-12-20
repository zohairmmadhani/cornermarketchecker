"""Step 8: Medicaid managed-care plans by state, and the counties each one serves.

Source: CMS Medicaid Managed Care Enrollment Report (data.medicaid.gov), 2024 tables:
  - Table 4, "Managed Care Enrollment by Program and Plan": each plan's program, statewide enrolment,
    parent company and the service area as the state wrote it (county names, "Statewide" or a region name).
  - Table 5, "Share of Medicaid Enrollees in Managed Care": total Medicaid enrolment per state and the share
    in any / comprehensive managed care.

Limits, carried into the site's wording:
  - Enrolment is statewide per plan, not per county. A county's plans are the ones whose service area names it
    (or are statewide); how many members each has in that county is not published nationally.
  - Where a state wrote a region name (e.g. Texas "Harris SDA", Ohio "Central") the plan is kept at state level
    with that text, and is not tied to counties, except a Texas SDA, which is expanded to all its counties (TX_SDA).
  - Only comprehensive managed-care plans and primary-care case management are kept: dental-only, transport,
    PACE and behavioural-health-only plans are left out.
"""
import json
import os
import re
import urllib.request

import polars as pl

import config as C
import reference

M_DIR = os.path.join(C.RAW_DIR, "medicaid")
OUT = os.path.join(C.PROC_DIR, "medicaid.json")
BASE = "https://download.medicaid.gov/data/"
FILES = {"plans": "managed-care-enrollment-by-program-and-plan2024-table4.csv",
         "share": "share-of-medicaid-enrollees-in-managed-care.2024-table5.csv"}
YEAR = "2024"


def fetch() -> None:
    os.makedirs(M_DIR, exist_ok=True)
    for f in FILES.values():
        p = os.path.join(M_DIR, f)
        if not os.path.exists(p):
            print(f"[step8] downloading {f}")
            urllib.request.urlretrieve(BASE + f, p)


def _num(s):
    s = re.sub(r"[^\d.]", "", s or "")
    return int(float(s)) if s else None


def _norm(s: str) -> str:
    s = (s or "").upper().replace("SAINT ", "ST ").replace("ST. ", "ST ").replace(".", "")
    s = re.sub(r"\b(COUNTY|COUNTIES|PARISH|PARISHES|BOROUGH|CENSUS AREA|CITY AND BOROUGH|MUNICIPIO|PLANNING REGION)\b", "", s)
    s = re.sub(r"[^A-Z ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


ALIASES = {"DADE": "MIAMI DADE", "S CRUZ": "SANTA CRUZ", "LAPAZ": "LA PAZ", "HARTNETT": "HARNETT",
           "DESOTO": "DE SOTO", "DE SOTO": "DESOTO"}
NYC = ["36005", "36047", "36061", "36081", "36085"]
# Florida's 11 Statewide Medicaid Managed Care regions (AHCA), by county name.
FL_REGIONS = {
    "01": "Escambia, Okaloosa, Santa Rosa, Walton",
    "02": "Bay, Calhoun, Franklin, Gadsden, Gulf, Holmes, Jackson, Jefferson, Leon, Liberty, Madison, Taylor, Wakulla, Washington",
    "03": "Alachua, Bradford, Citrus, Columbia, Dixie, Gilchrist, Hamilton, Hernando, Lafayette, Lake, Levy, Marion, Putnam, "
          "Sumter, Suwannee, Union",
    "04": "Baker, Clay, Duval, Flagler, Nassau, St. Johns, Volusia",
    "05": "Pasco, Pinellas",
    "06": "Hardee, Highlands, Hillsborough, Manatee, Polk",
    "07": "Brevard, Orange, Osceola, Seminole",
    "08": "Charlotte, Collier, DeSoto, Glades, Hendry, Lee, Sarasota",
    "09": "Indian River, Martin, Okeechobee, Palm Beach, St. Lucie",
    "10": "Broward",
    "11": "Miami-Dade, Monroe",
}

SENIOR = re.compile(r"MLTSS|SENIOR|ELDER|LONG TERM|LONG-TERM|\bSSI\b|STAR\+PLUS|STAR PLUS|DUAL|FIDE|\bSNP\b|MYCARE|"
                    r"MEDICARE|\bABD\b|\bAGED\b|LTSS|NURSING|INTEGRATED CARE", re.I)
SPECIAL = re.compile(r"BEHAVIORAL|\bBH\b|MENTAL|\bSMI\b|RBHA|I/DD|DEVELOPMENTAL|STAR KIDS|STAR HEALTH|FOSTER|"
                     r"CHILDREN'S MEDICAL|HIV|SPECIAL NEEDS CHILD|SUBSTANCE|HEALTH AND RECOVERY|TAILORED|SPECIALTY|CLEAR HEALTH ALLIANCE", re.I)


def group(program: str, plan: str) -> str:
    t = f"{program} | {plan}"
    if SPECIAL.search(t):
        return "specialised"
    if SENIOR.search(program) and not re.search(r"\bMMA\b|MEDICAID MANAGED CARE", program, re.I):
        return "seniors_and_disability"
    return "general"


# Texas Medicaid service delivery areas (HHSC STAR/STAR+PLUS maps); counties outside them form the rural areas (MRSA).
TX_SDA = {
    "BEXAR": "Atascosa, Bandera, Bexar, Comal, Guadalupe, Kendall, Medina, Wilson",
    "DALLAS": "Collin, Dallas, Ellis, Hunt, Kaufman, Navarro, Rockwall",
    "EL PASO": "El Paso, Hudspeth",
    "HARRIS": "Austin, Brazoria, Fort Bend, Galveston, Harris, Matagorda, Montgomery, Waller, Wharton",
    "HIDALGO": "Cameron, Duval, Hidalgo, Jim Hogg, Maverick, McMullen, Starr, Webb, Willacy, Zapata",
    "JEFFERSON": "Chambers, Hardin, Jasper, Jefferson, Liberty, Newton, Orange, Polk, San Jacinto, Tyler, Walker",
    "LUBBOCK": "Carson, Crosby, Deaf Smith, Floyd, Garza, Hale, Hockley, Hutchinson, Lamb, Lubbock, Lynn, Potter, Randall, Swisher, Terry",
    "NUECES": "Aransas, Bee, Brooks, Calhoun, Goliad, Jim Wells, Kenedy, Kleberg, Live Oak, Nueces, Refugio, San Patricio, Victoria",
    "TARRANT": "Denton, Hood, Johnson, Parker, Tarrant, Wise",
    "TRAVIS": "Bastrop, Burnet, Caldwell, Fayette, Hays, Lee, Travis, Williamson",
}


def _tx_mrsa_regions(fips: list) -> dict:
    """Approximate Texas MRSA region (WEST, NORTHEAST or CENTRAL) for each rural county, from its position.
    HHSC's maps: West is the Panhandle, Permian Basin and Big Country; Northeast is East Texas; Central is the rest."""
    g = json.load(open(os.path.join(C.GEO_DIR, "us_counties.geojson")))
    box = {}
    for f in g["features"]:
        k = f["properties"].get("GEOID")
        if k not in fips:
            continue
        xs, ys = [], []
        def walk(x):
            if isinstance(x[0], (int, float)):
                xs.append(x[0]); ys.append(x[1])
            else:
                for y in x:
                    walk(y)
        walk(f["geometry"]["coordinates"])
        box[k] = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
    out = {}
    for k, (lon, lat) in box.items():
        out[k] = "WEST" if lon < -99.6 else "NORTHEAST" if lon > -96.8 and lat > 31.0 else "CENTRAL"
    return out


def counties_for(area: str, st: str, by_name: dict) -> tuple:
    """-> ("all", None) | ("counties", [fips]) | ("region", None)."""
    a = area or ""
    if re.search(r"statewide|all counties", a, re.I):
        return "all", None
    # Florida writes its 11 Medicaid regions as codes; all 11 means statewide, otherwise expand the regions.
    m = re.search(r"Region Codes?:\s*([\d,\s]+)", a, re.I)
    if m:
        codes = {c.zfill(2) for c in re.findall(r"\d+", m.group(1))}
        if len(codes) >= 11:
            return "all", None
        if st == "FL":
            names = ", ".join(FL_REGIONS[c] for c in sorted(codes) if c in FL_REGIONS)
            return "counties", sorted({by_name[_norm(n)] for n in names.split(", ") if _norm(n) in by_name})
    out = []
    if st == "NY" and re.search(r"new york city|\bNYC\b|five boroughs", a, re.I):
        out += NYC
        a = re.sub(r"new york city|\bNYC\b|five boroughs", ",", a, flags=re.I)
    toks = [t for t in re.split(r",|;|/|&|\band\b|\(|\)|:", a, flags=re.I) if t.strip()]
    hit = miss = 0
    for t in toks:
        sda = bool(re.search(r"\bSDA\b|SERVICE DELIVERY AREA", t, re.I))
        n = _norm(re.sub(r"\bSDA\b|SERVICE DELIVERY AREA|primary service area", "", t, flags=re.I))
        if not n or re.fullmatch(r"\d+|\d+ COUNTIES|COUNTIES", n):
            continue
        n = ALIASES.get(n, n)
        if st == "TX" and n in TX_SDA:
            out += [by_name[_norm(x)] for x in TX_SDA[n].split(", ") if _norm(x) in by_name]; hit += 1
            continue
        f = by_name.get(n) or by_name.get(ALIASES.get(n, ""))
        if f:
            out.append(f); hit += 1
        else:
            miss += 1
    n_more = sum(int(x) for x in re.findall(r"(\d+)\s+count", a, re.I))
    if n_more and len(set(out)) + n_more >= len(set(by_name.values())) - 1:
        return "all", None
    if out and hit >= miss:
        # "New York City, 42 Counties": only part of the area could be tied to named counties.
        return ("counties_partly_named" if n_more else "counties"), sorted(set(out))
    return "region", None


def main() -> None:
    fetch()
    names = reference.county_names()
    code_to_f2 = {v: k for k, v in C.STATE_FIPS.items()}
    by_state = {}
    for f, n in names.items():
        by_state.setdefault(f[:2], {})[_norm(n)] = f
    name_to_code = {v.upper(): k for k, v in C.STATE_NAMES.items()}

    d = pl.read_csv(os.path.join(M_DIR, FILES["plans"]), infer_schema_length=0)
    d = d.rename({c: c.strip() for c in d.columns}).filter(pl.col("Year") == YEAR)
    d = d.filter(pl.col("Program Name").str.contains(r"\((Comprehensive MCO|PCCM)"))
    share = pl.read_csv(os.path.join(M_DIR, FILES["share"]), infer_schema_length=0).filter(pl.col("Year") == YEAR)

    blank = lambda: {"enrollees": None, "managed_care_pct": None, "comprehensive_pct": None, "plans": []}
    states = {}
    for r in share.iter_rows(named=True):
        st = name_to_code.get(re.sub(r"\d+$", "", (r["State"] or "").strip()).upper())
        if st:
            pc = lambda k: (float(re.sub(r"[^\d.]", "", r[k] or "")) if re.search(r"\d", r[k] or "") else None)
            states[st] = blank()
            states[st].update(enrollees=_num(r["Total Medicaid Enrollees"]),
                              managed_care_pct=pc("Percent of all Medicaid enrollees (Any)"),
                              comprehensive_pct=pc("Percent of all Medicaid enrollees (Comprehensive)"))
    tmp = {}
    for r in d.iter_rows(named=True):
        st = name_to_code.get((r["State"] or "").strip().upper())
        enrol = _num(r["Total Enrollment"])
        if not st or not enrol:
            continue
        area = re.sub(r"\s+", " ", (r["Geographic Region"] or "").strip())
        kind, cty = counties_for(area, st, by_state.get(code_to_f2.get(st), {}))
        prog = re.sub(r"\s*\((Comprehensive MCO|PCCM)[^)]*\)?\)?\s*$", "", r["Program Name"] or "").strip()
        tmp.setdefault(st, []).append(({"plan": (r["Plan Name"] or "").strip(),
                                        "parent": (r["Parent Organization"] or "").strip() or None,
                                        "program": prog, "members": enrol,
                                        "group": group(prog, r["Plan Name"]),
                                        "area": area[:160], "area_kind": kind}, cty))
    # Texas: a plan for a Medicaid Rural Service Area (MRSA) serves rural counties outside the service delivery areas.
    # The file names only the MRSA region, so tie it to counties not named in any SDA, marked as "possibly".
    tx = tmp.get("TX", [])
    sda_cty = {f for p, c in tx if c and "SDA" in p["area"] for f in c}
    rural = [f for f in names if f[:2] == code_to_f2["TX"] and f not in sda_cty]
    region = _tx_mrsa_regions(rural)
    for p, c in tx:
        if "MRSA" in p["area"]:
            want = {r for r in ("WEST", "CENTRAL", "NORTHEAST") if re.search(r"MRSA\)?\s*" + r, p["area"], re.I)}
            p["area_kind"] = "counties_partly_named" if c else "rural_service_area"
            tmp["TX"][tmp["TX"].index((p, c))] = (p, sorted(set((c or []) + [f for f in rural if region.get(f) in want])))
    county_plans = {}
    for st, lst in tmp.items():
        lst.sort(key=lambda x: -x[0]["members"])
        s = states.setdefault(st, blank())
        s["plans"] = [p for p, _ in lst]
        f2 = code_to_f2.get(st)
        for i, (p, cty) in enumerate(lst):
            if p["area_kind"] == "all":
                cty = [f for f in names if f[:2] == f2]
            for f in cty or []:
                county_plans.setdefault(f, []).append(i)
    json.dump({"year": int(YEAR), "states": states, "county_plans": county_plans}, open(OUT, "w"))
    n = sum(len(s["plans"]) for s in states.values())
    kinds = {}
    for s in states.values():
        for p in s["plans"]:
            kinds[p["area_kind"]] = kinds.get(p["area_kind"], 0) + 1
    print(f"[step8] wrote medicaid.json: {len(states)} states, {n} plans {kinds}, {len(county_plans):,} counties with plans")


if __name__ == "__main__":
    main()
