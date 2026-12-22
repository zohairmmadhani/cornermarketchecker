"""
Local health need and who is practising, by ZIP code and county.

Sources
  - CDC PLACES (model-based estimates from the BRFSS survey), ZIP-code and county releases:
    adults with no routine checkup in the past year, diagnosed diabetes, high blood pressure,
    and adults 45-75 not up to date on colorectal screening.
  - Medicare Part B billing by clinician (already downloaded for step 6): primary-care
    doctors, nurse practitioners and physician assistants who billed 50+ office visits in
    the latest year from a practice in the ZIP code.
  - Urgent-care centres by ZIP code (already downloaded for step 6).

Output: data/processed/local.json
  zips[zip]      = [adults, % no checkup, % diabetes, % high blood pressure, % not screened,
                    doctors, nurse practitioners, physician assistants, urgent-care centres]
  counties[fips] = {"ph": [adults, % no checkup, % diabetes, % high blood pressure, % not screened]}
"""
from __future__ import annotations
import io, json, os
import polars as pl
import requests
import config as C
from step6_signals import EXT, EM_CODES, MD_PT, NP_PT, PA_PT

OUT = os.path.join(C.PROC_DIR, "local.json")
SETS = {"zip": "qnzd-25i4", "county": "swc5-untb"}
MEASURES = ["CHECKUP", "DIABETES", "BPHIGH", "COLON_SCREEN"]


def _places(kind: str) -> pl.DataFrame:
    path = os.path.join(EXT, f"places_{kind}.csv")
    if not os.path.exists(path):
        r = requests.get(f"https://data.cdc.gov/resource/{SETS[kind]}.csv", timeout=600, params={
            "$select": "locationid,measureid,data_value,totalpop18plus,year",
            "$where": "measureid in(" + ",".join(f"'{m}'" for m in MEASURES) + ") AND datavaluetypeid='CrdPrv'",
            "$limit": 2000000})
        r.raise_for_status()
        open(path, "wb").write(r.content)
    return pl.read_csv(path, schema_overrides={"locationid": pl.Utf8}, infer_schema_length=0).with_columns(
        pl.col("data_value").cast(pl.Float64, strict=False), pl.col("totalpop18plus").cast(pl.Float64, strict=False))


def _rows(df: pl.DataFrame, width: int) -> dict:
    out = {}
    for r in df.iter_rows(named=True):
        if r["data_value"] is None:
            continue
        k = r["locationid"].zfill(width)
        o = out.setdefault(k, [int(r["totalpop18plus"] or 0), None, None, None, None])
        v = r["data_value"]
        i = MEASURES.index(r["measureid"])
        o[1 + i] = round(100 - v, 1) if r["measureid"] in ("CHECKUP", "COLON_SCREEN") else v
    return out


def main() -> None:
    z = _places("zip")
    year = z["year"].max()
    zips = _rows(z, 5)
    counties = {k: {"ph": v} for k, v in _rows(_places("county"), 5).items()}

    s = pl.read_parquet(os.path.join(EXT, "svc_small_2024.parquet")).filter(
        pl.col("code").is_in(EM_CODES) & pl.col("ptype").is_in(MD_PT | {NP_PT, PA_PT}))
    per = (s.group_by(["npi", "ptype", "zip5"]).agg(pl.col("srvcs").sum().alias("v")).filter(pl.col("v") >= 50)
           .with_columns(pl.when(pl.col("ptype") == NP_PT).then(pl.lit("np")).when(pl.col("ptype") == PA_PT)
                         .then(pl.lit("pa")).otherwise(pl.lit("md")).alias("k"))
           .group_by(["zip5", "k"]).agg(pl.col("npi").n_unique().alias("n")))
    sup = {}
    for r in per.iter_rows(named=True):
        sup.setdefault(r["zip5"], {})[r["k"]] = r["n"]
    uc = dict(pl.read_parquet(os.path.join(EXT, "urgent_care.parquet")).group_by("zip5").len().iter_rows())
    for k in set(zips) | set(sup) | set(uc):
        o = zips.setdefault(k, [0, None, None, None, None])
        c = sup.get(k, {})
        o.extend([c.get("md", 0), c.get("np", 0), c.get("pa", 0), uc.get(k, 0)])

    json.dump({"zips": zips, "counties": counties, "meta": {"places_year": year}}, open(OUT, "w"))
    print(f"[step17] {len(zips):,} ZIP codes, {len(counties):,} counties, survey year {year}")


if __name__ == "__main__":
    main()
