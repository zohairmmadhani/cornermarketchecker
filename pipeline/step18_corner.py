"""Corner Health's own sites, from Medicare's public clinician directory.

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
    rows = []
    for (a1, a2, city, st, z, ph), who in sites.items():
        lat, lon = cen.get(z, (None, None))
        rows.append({"addr": a1 + (", " + a2 if a2 else ""), "city": city, "st": st, "zip": z, "phone": ph or None, "n": len(who),
                     "lat": round(lat, 4) if lat else None, "lon": round(lon, 4) if lon else None,
                     "hub": len(who) >= 10})      # one office address shared by many clinicians, not a neighbourhood clinic
    rows.sort(key=lambda r: (r["st"], -r["n"], r["city"]))
    out = {"org": org, "clinicians": len(everyone), "sites": rows,
           "as_of": datetime.date.fromtimestamp(os.path.getmtime(src)).strftime("%B %Y"),
           "source": "CMS Doctors and Clinicians national file: addresses listed under the group's Medicare enrolment. Placed at ZIP centre."}
    OUT.write_text(json.dumps(out, separators=(",", ":")))
    print(f"corner sites: {len(rows)} addresses, {len(everyone)} clinicians -> {OUT}")


if __name__ == "__main__":
    main()
