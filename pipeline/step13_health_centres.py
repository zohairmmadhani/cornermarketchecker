"""Step 13: community health centre sites by ZIP code, with address and phone.

Source: HRSA Health Center Service Delivery and Look-Alike Sites (data.hrsa.gov), active sites.
Kept: permanent sites that are not inside a school and are open 20+ hours a week (or hours
unknown). Health centres see patients whatever their cover, on a sliding fee scale, so they
are both the existing safety net in a place and a referral partner for a new clinic.

Writes data/processed/health_centres.json: {state: {zip: [[site, organisation, address, town, phone, hours a week]]}}.
"""
import json
import os
import subprocess

import polars as pl

import config as C

URL = "https://data.hrsa.gov/DataDownload/DD_Files/Health_Center_Service_Delivery_and_LookAlike_Sites.csv"
RAW = os.path.join(C.RAW_DIR, "access", "hrsa_sites.csv")


def main() -> None:
    os.makedirs(os.path.dirname(RAW), exist_ok=True)
    if not os.path.exists(RAW):
        print("[step13] downloading HRSA health centre sites")
        subprocess.run(["curl", "-sSfL", "-o", RAW, URL], check=True)
    d = pl.read_csv(RAW, infer_schema_length=0, truncate_ragged_lines=True)
    d = d.filter((pl.col("Site Status Description") == "Active") & (pl.col("Health Center Location Type Description") == "Permanent")
                 & (pl.col("Health Center Service Delivery Site Location Setting Description") != "Co-located with School"))
    out, n = {}, 0
    for site, org, ad, city, st, z, ph, hrs in d.select(
            "Site Name", "Health Center Name", "Site Address", "Site City", "Site State Abbreviation", "Site Postal Code",
            "Site Telephone Number", "Operating Hours per Week").iter_rows():
        try:
            h = float(hrs) if hrs else None
        except ValueError:
            h = None
        if st not in C.STATES or not z or (h is not None and h < 20):
            continue
        out.setdefault(st, {}).setdefault(z[:5], []).append(
            [(site or "").strip(), (org or "").strip().title(), (ad or "").strip(), (city or "").strip(), (ph or "").strip(), int(h) if h else None])
        n += 1
    for st in out:
        for z in out[st]:
            out[st][z].sort(key=lambda r: -(r[5] or 0))
    json.dump(out, open(os.path.join(C.PROC_DIR, "health_centres.json"), "w"), separators=(",", ":"))
    print(f"[step13] {n:,} health centre sites in {sum(len(v) for v in out.values()):,} ZIP codes")


if __name__ == "__main__":
    main()
