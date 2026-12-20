"""
Download and shrink the public files that step6_signals.py reads.

Each output is cached in data/raw/ext; delete a file to fetch it again.
  dac_small_{2024-12,2025-12,now}.parquet  doctor directory snapshots (Care Compare archive + current file)
  svc_small_{2022,2024}.parquet            Medicare by Provider and Service: office visits, wellness visits
  urgent_care.parquet                      NPPES organisations with the urgent-care taxonomy
  gv_county_2024.json                      Medicare Geographic Variation, county level, 2024
"""
from __future__ import annotations
import json
import os
import subprocess
import requests
import polars as pl
import config as C

X = os.path.join(C.RAW_DIR, "ext")
DAC_ARCHIVE = ("https://data.cms.gov/provider-data/sites/default/files/dataset-archives/theme/"
               "doctors-clinicians/doctors-clinicians_{d}.zip")
DAC_SNAPS = {"2024-12": "2024-12-12", "2025-12": "2025-12-18"}
SVC = {
    "2022": "https://data.cms.gov/sites/default/files/2025-11/53fb2bae-4913-48dc-a6d4-d8c025906567/"
            "MUP_PHY_R25_P05_V20_D22_Prov_Svc.csv",
    "2024": "https://data.cms.gov/sites/default/files/2026-05/b5ebab5a-f490-418a-9bce-4b9f31419356/"
            "PHY_R26_P05_V10_D24_Prov_Svc.csv",
}
NPPES = "https://download.cms.gov/nppes/NPPES_Data_Dissemination_December_2026_V2.zip"
GV_API = "https://data.cms.gov/data-api/v1/dataset/6219697b-8f6c-4164-bed4-cd9317c58ebc/data"

EM = [f"992{n:02d}" for n in (2, 3, 4, 5, 11, 12, 13, 14, 15)]
AWV = ["G0402", "G0438", "G0439"]
CCM = ["99490", "99491", "99487", "99489", "99439", "99437"]
DAC_COLS = {"NPI": "npi", "Cred": "cred", "pri_spec": "spec", "Facility Name": "fac",
            "org_pac_id": "org", "num_org_mem": "orgn", "adr_ln_1": "adr", "City/Town": "city",
            "State": "state", "ZIP Code": "zip", "Provider Last Name": "last",
            "Provider First Name": "first"}


def _get(url, path):
    if not os.path.exists(path):
        print(f"[fetch_signals] downloading {url}")
        subprocess.run(["curl", "-sSfL", "-g", "-o", path, url], check=True)


def svc():
    for y, url in SVC.items():
        out = os.path.join(X, f"svc_small_{y}.parquet")
        if os.path.exists(out):
            continue
        raw = os.path.join(X, f"svc_{y}.csv")
        _get(url, raw)
        (pl.scan_csv(raw, infer_schema_length=0)
           .filter(pl.col("HCPCS_Cd").is_in(EM + AWV + CCM))
           .select(pl.col("Rndrng_NPI").alias("npi"), pl.col("Rndrng_Prvdr_Type").alias("ptype"),
                   pl.col("Rndrng_Prvdr_Zip5").alias("zip5"),
                   pl.col("Rndrng_Prvdr_State_Abrvtn").alias("state"), pl.col("HCPCS_Cd").alias("code"),
                   pl.col("Place_Of_Srvc").alias("pos"),
                   pl.col("Tot_Benes").cast(pl.Float64, strict=False).alias("benes"),
                   pl.col("Tot_Srvcs").cast(pl.Float64, strict=False).alias("srvcs"))
           .collect(engine="streaming").write_parquet(out))
        os.remove(raw)


def dac():
    srcs = {k: DAC_ARCHIVE.format(d=d) for k, d in DAC_SNAPS.items()}
    srcs["now"] = os.path.join(C.RAW_DIR, "DAC_NationalDownloadableFile.csv")
    for tag, src in srcs.items():
        out = os.path.join(X, f"dac_small_{tag}.parquet")
        if os.path.exists(out):
            continue
        f = src
        if src.startswith("http"):
            z = os.path.join(X, f"dac_{tag}.zip")
            _get(src, z)
            f = os.path.join(X, f"dac_{tag}.csv")
            with open(f, "wb") as fh:
                subprocess.run(["unzip", "-p", z, "DAC_NationalDownloadableFile.csv"], stdout=fh, check=True)
        df = pl.scan_csv(f, infer_schema_length=0, encoding="utf8-lossy")
        have = df.collect_schema().names()
        ren = {k: v for k, v in DAC_COLS.items() if k in have}
        (df.select([pl.col(k).alias(v) for k, v in ren.items()]).unique()
           .collect(engine="streaming").write_parquet(out))
        if f != src:
            os.remove(f)


def urgent():
    out = os.path.join(X, "urgent_care.parquet")
    if os.path.exists(out):
        return
    z = os.path.join(X, "nppes.zip")
    _get(NPPES, z)
    name = next(n for n in subprocess.run(["unzip", "-Z1", z], capture_output=True, text=True).stdout.split()
                if n.startswith("npidata_pfile_") and not n.endswith("fileheader.csv"))
    f = os.path.join(X, "npidata.csv")
    with open(f, "wb") as fh:
        subprocess.run(["unzip", "-p", z, name], stdout=fh, check=True)
    tx = [f"Healthcare Provider Taxonomy Code_{i}" for i in range(1, 16)]
    (pl.scan_csv(f, infer_schema_length=0)
       .filter((pl.col("Entity Type Code") == "2")
               & (pl.col("NPI Deactivation Date").is_null() | (pl.col("NPI Deactivation Date") == ""))
               & pl.any_horizontal([pl.col(c) == "261QU0200X" for c in tx]))
       .select(pl.col("NPI").alias("npi"),
               pl.col("Provider Organization Name (Legal Business Name)").alias("name"),
               pl.col("Provider Other Organization Name").alias("dba"),
               pl.col("Provider Business Practice Location Address City Name").alias("city"),
               pl.col("Provider Business Practice Location Address State Name").alias("state"),
               pl.col("Provider Business Practice Location Address Postal Code").str.slice(0, 5).alias("zip5"))
       .collect(engine="streaming").write_parquet(out))
    os.remove(f)


def geo_variation():
    out = os.path.join(X, "gv_county_2024.json")
    if os.path.exists(out):
        return
    rows, off = [], 0
    while True:
        r = requests.get(GV_API, params={"filter[BENE_GEO_LVL]": "County", "filter[YEAR]": "2024",
                                         "filter[BENE_AGE_LVL]": "All", "size": 5000, "offset": off},
                         timeout=180)
        r.raise_for_status()
        page = r.json()
        rows += page
        if len(page) < 5000:
            break
        off += 5000
    json.dump(rows, open(out, "w"))


def main() -> None:
    os.makedirs(X, exist_ok=True)
    svc(); dac(); urgent(); geo_variation()
    print("[fetch_signals] inputs ready")


if __name__ == "__main__":
    main()
