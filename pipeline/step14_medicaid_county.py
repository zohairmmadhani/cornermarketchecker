"""Step 14: Medicaid plan members by county, for states that publish them.

Runs after step 4, on the state files. For each county it adds
  mcdc      [[plan, members], ...] largest first (general managed-care plans, 1+ members)
  mcdc_asof the month the count is for
  mcdc_all  everyone in Medicaid managed care in the county (all programmes)

Florida: AHCA Medicaid Monthly Enrollment Report workbook, sheet COUNTY-MMA (members by
plan and county of residence). Other states publish no county-by-plan file we can read:
Arizona posts county totals and plan totals separately; Ohio and Texas were not reachable.
"""
import json
import os
import re
import subprocess
from pathlib import Path

import config as C

WEB = Path(__file__).resolve().parent.parent / "web" / "data"
RAW = os.path.join(C.RAW_DIR, "medicaid")
FL_URL = "https://ahca.myflorida.com/file/medicaid/ENR_202611.xls"
FL_PLANS = {"AET": "Aetna Better Health", "FCC": "Florida Community Care", "FCC (ICMC)": "Florida Community Care",
            "HUM": "Humana Medical Plan", "MOL": "Molina Healthcare of Florida", "PRS": "AmeriHealth Caritas Florida",
            "CCP": "Community Care Plan", "SHP": "Simply Healthcare Plans", "SUN": "Sunshine State Health Plan",
            "URA": "UnitedHealthcare of Florida"}
key = lambda s: re.sub(r"[^A-Z]", "", (s or "").upper().replace("COUNTY", "")).replace("SAINT", "ST")


def florida() -> dict:
    import xlrd
    f = os.path.join(RAW, "FL_enrolment.xls")
    if not os.path.exists(f):
        os.makedirs(RAW, exist_ok=True)
        subprocess.run(["curl", "-sSfL", "-A", "Mozilla/5.0", "-o", f, FL_URL], check=True)
    s = xlrd.open_workbook(f).sheet_by_name("COUNTY-MMA")
    asof = str(s.cell_value(1, 0)).replace("As of ", "").strip()
    head = [str(x).strip() for x in s.row_values(3)]
    end = next(i for i, h in enumerate(head) if h.startswith("MMAC") and "TOTAL" in h)      # general plans sit before this column
    tot = next(i for i, h in enumerate(head) if h.startswith("MMA TOTAL"))
    out = {}
    for r in range(5, s.nrows):
        v = s.row_values(r)
        name = str(v[0]).strip()
        if not name or name.startswith(("PLAN", "*")):
            if name.startswith("PLAN"):
                break
            continue
        plans = {}
        for i in range(2, end):
            n = int(v[i] or 0)
            if n >= 1 and head[i] in FL_PLANS:
                plans[FL_PLANS[head[i]]] = plans.get(FL_PLANS[head[i]], 0) + n
        out[key("MIAMI-DADE" if name == "DADE" else name)] = {
            "plans": sorted(([p, n] for p, n in plans.items() if n >= 11), key=lambda x: -x[1]), "all": int(v[tot] or 0), "asof": asof}
    return out


def main() -> None:
    for st, fn in (("FL", florida),):
        f = WEB / "states" / f"{st}.json"
        s = json.loads(f.read_text())
        rows, hit = fn(), 0
        for c in s["counties"]:
            q = c["properties"]
            r = rows.get(key(q.get("NAME")))
            for k in ("mcdc", "mcdc_asof", "mcdc_all"):
                q.pop(k, None)
            if r:
                q["mcdc"], q["mcdc_asof"], q["mcdc_all"] = r["plans"], r["asof"], r["all"]
                hit += 1
        f.write_text(json.dumps(s, separators=(",", ":")))
        print(f"[step14] {st}: Medicaid members by plan for {hit} of {len(s['counties'])} counties")


if __name__ == "__main__":
    main()
