"""Corner Health's own sites, from its website, checked against Medicare's clinician directory.

The website list (pipeline/corner_web_sites.json, refreshed by fetch_corner_web.py) is the
main source. The Medicare directory is used as a cross-check:

The directory (Doctors and Clinicians national file) lists every clinician enrolled in
Medicare with the group they bill under and each practice address. We keep the addresses
listed under Corner Health's group and count clinicians at each; no names are kept.
Each site is placed at the centre of its ZIP code.
"""
import csv, json, collections, datetime, os, re
import polars as pl
from pathlib import Path
from config import RAW_DIR, ROOT
RAW, ROOT = Path(RAW_DIR), Path(ROOT)

ORG_PAC_ID = "5799223236"          # CORNER HEALTH MEDICAL GROUP P A
OUT = ROOT / "web" / "data" / "corner_sites.json"


def nice(t):
    t = re.sub(r"\s+-\s+", ", ", t.title())
    return re.sub(r"(\d)(St|Nd|Rd|Th)\b", lambda m: m.group(1) + m.group(2).lower(), t)


def main():
    src = RAW / "DAC_NationalDownloadableFile.csv"
    sites, everyone, org = collections.defaultdict(set), set(), None
    with open(src, encoding="latin-1", newline="") as f:
        for r in csv.DictReader(f):
            if r["org_pac_id"] != ORG_PAC_ID:
                continue
            org = r["Facility Name"].title()
            key = (nice(r["adr_ln_1"]), nice(r["adr_ln_2"]), r["City/Town"].title(), r["State"], r["ZIP Code"][:5], r["Telephone Number"])
            sites[key].add(r["NPI"]); everyone.add(r["NPI"])
    cen = {r["zcta"]: (r["lat"], r["lon"]) for r in pl.read_parquet(RAW / "zcta_centroids.parquet").iter_rows(named=True)}
    num = lambda a: (re.match(r"\D*(\d+)", a) or [None, ""])[1]
    cms = {(k[4], num(k[0])): len(v) for k, v in sites.items()}
    web = json.loads((Path(__file__).with_name("corner_web_sites.json")).read_text())
    # Street-level points from the Census geocoder, saved beside this script; an address it could not match sits at its ZIP centre.
    gp = Path(__file__).with_name("corner_geocodes.json")
    geo = json.loads(gp.read_text()) if gp.exists() else {}
    rows, seen = [], set()
    for w in web["sites"]:
        k = (w["zip"], num(w["addr"])); seen.add(k)
        exact = geo.get(w["zip"] + "|" + w["addr"])
        lat, lon = exact or cen.get(w["zip"], (None, None))
        rows.append({"practice": w["practice"], "addr": w["addr"], "city": w["city"], "st": w["st"], "zip": w["zip"], "n": w["n"], "ins": w["ins"],
                     "lat": round(lat, 5) if lat else None, "lon": round(lon, 5) if lon else None, "exact": bool(exact),
                     "cms": k in cms})          # the same address is also on the group's Medicare enrolment
    rows.sort(key=lambda r: (r["st"], -r["n"], r["city"], r["practice"]))
    only = [k for k in cms if k not in seen]
    out = {"org": org, "clinicians": web["providers"], "sites": rows, "as_of": web["as_of"],
           "medicare_directory": {"addresses": len(cms), "clinicians": len(everyone), "also_on_website": len(cms) - len(only), "not_on_website": len(only),
                                  "as_of": datetime.date.fromtimestamp(os.path.getmtime(src)).strftime("%B %Y")},
           "source": "Corner Health's website: each provider's booking page gives the practice, its address and the insurers it lists as in network. "
                     "Checked against the CMS Doctors and Clinicians file; addresses found only there are left out as possibly out of date. "
                     "Placed at the street address (Census geocoder) where it matched, otherwise at the ZIP centre."}
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    print(f"corner sites: {len(rows)} website addresses, {web['providers']} providers; Medicare directory {len(cms)} addresses, {len(only)} not on the website -> {OUT}")


if __name__ == "__main__":
    main()
