"""
Shared Census reference data (national, keyless):
  - ZCTA centroids + land area (Gazetteer)   geocode fallback + hex positions
  - ZCTA population (ACS5 B01003)             saturation denominators
  - ZCTA <-> county shares (2020 + 2010 rel files)  county roll-ups
  - County population (ACS5 B01003)           county denominators

All cached in data/raw/ and returned as polars frames.
"""
from __future__ import annotations
import io
import json
import os
import time
import zipfile
import requests
import polars as pl
import config as C


def zcta_centroids() -> pl.DataFrame:
    cache = os.path.join(C.RAW_DIR, "zcta_centroids.parquet")
    if os.path.exists(cache):
        return pl.read_parquet(cache)
    print("[ref] downloading ZCTA gazetteer ...")
    r = requests.get(C.CENSUS_GAZETTEER_ZCTA_URL, timeout=300)
    r.raise_for_status()
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    raw = zf.read(zf.namelist()[0]).decode("latin-1")
    df = pl.read_csv(io.StringIO(raw), separator="\t", infer_schema_length=0)
    df = df.rename({c: c.strip() for c in df.columns})
    df = df.select(
        pl.col("GEOID").str.strip_chars().str.zfill(5).alias("zcta"),
        pl.col("INTPTLAT").str.strip_chars().cast(pl.Float64).alias("lat"),
        pl.col("INTPTLONG").str.strip_chars().cast(pl.Float64).alias("lon"),
        pl.col("ALAND").str.strip_chars().cast(pl.Float64).alias("aland_m2"),
    )
    df.write_parquet(cache)
    print(f"[ref] ZCTA centroids (national): {df.height:,}")
    return df


def _acs_raw() -> pl.DataFrame:
    cache = os.path.join(C.RAW_DIR, "acs_b01003.parquet")
    if os.path.exists(cache):
        return pl.read_parquet(cache)
    print("[ref] downloading ACS5 population (summary file) ...")
    r = requests.get(C.ACS_POP_URL, timeout=300)
    r.raise_for_status()
    df = pl.read_csv(io.BytesIO(r.content), separator="|", infer_schema_length=0)
    df = df.select("GEO_ID", pl.col("B01003_E001").cast(pl.Int64, strict=False).alias("population"))
    df.write_parquet(cache)
    return df


def zcta_population() -> pl.DataFrame:
    df = (_acs_raw().filter(pl.col("GEO_ID").str.starts_with("860Z200US"))
          .select(pl.col("GEO_ID").str.slice(9, 5).alias("zcta"), "population"))
    return df


def county_population() -> pl.DataFrame:
    """Official ACS county population (Connecticut as its 9 planning regions)."""
    return (_acs_raw().filter(pl.col("GEO_ID").str.starts_with("0500000US"))
            .select(pl.col("GEO_ID").str.slice(9, 5).alias("county_fips"), "population"))


def county_names() -> dict:
    """county FIPS -> name, from the boundaries the map draws."""
    gj = json.load(open(os.path.join(C.GEO_DIR, "us_counties.geojson")))
    return {f["properties"]["GEOID"]: f["properties"]["NAME"] for f in gj["features"]}


def _ct_region_of_zcta(zctas: list[str]) -> dict:
    """
    Connecticut replaced its 8 counties with 9 planning regions in 2022, after
    the relationship files were published. Ask the Census geocoder which
    region each Connecticut ZIP area's centre falls in.
    """
    cache = os.path.join(C.RAW_DIR, "ct_zcta_region.json")
    got = json.load(open(cache)) if os.path.exists(cache) else {}
    cents = {r["zcta"]: r for r in zcta_centroids().iter_rows(named=True)}
    todo = [z for z in zctas if z not in got and z in cents]
    if todo:
        print(f"[ref] locating {len(todo)} Connecticut ZIP areas in planning regions ...")
    for z in todo:
        c = cents[z]
        for attempt in range(4):
            try:
                r = requests.get(C.CENSUS_GEOCODER_COORD_URL, timeout=60, params={
                    "x": c["lon"], "y": c["lat"], "benchmark": C.CENSUS_GEOCODER_BENCHMARK,
                    "vintage": C.CENSUS_GEOCODER_VINTAGE, "layers": "Counties", "format": "json"})
                r.raise_for_status()
                hit = r.json()["result"]["geographies"].get("Counties") or []
                got[z] = hit[0]["GEOID"] if hit else None
                break
            except Exception as e:  # noqa: BLE001
                time.sleep(2 * (attempt + 1))
        else:
            got[z] = None
    json.dump(got, open(cache, "w"))
    return {z: f for z, f in got.items() if f and f.startswith("09")}


def zcta_county_shares() -> pl.DataFrame:
    """
    One row per (ZIP area, county) with `share` = the part of that ZIP area's
    residents who live in that county. A ZIP area that crosses a county line
    is split between its counties instead of being handed whole to one.

    share comes from the 2010 Census count of residents in each piece (the
    only keyless file with that split); where 2010 has no residents for a ZIP
    area, land area is used instead.
    """
    cache = os.path.join(C.RAW_DIR, "zcta_county_shares.parquet")
    if os.path.exists(cache):
        return _with_zip_fallback(pl.read_parquet(cache))
    print("[ref] downloading ZCTA<->county relationship files ...")
    r = requests.get(C.ZCTA_COUNTY_XWALK_URL, timeout=300)
    r.raise_for_status()
    r20 = pl.read_csv(io.BytesIO(r.content), separator="|", infer_schema_length=0,
                      encoding="utf8-lossy").select(
        pl.col("GEOID_ZCTA5_20").str.zfill(5).alias("zcta"),
        pl.col("GEOID_COUNTY_20").str.zfill(5).alias("county_fips"),
        pl.col("AREALAND_PART").cast(pl.Float64, strict=False).fill_null(0).alias("land"),
    ).filter(pl.col("zcta").is_not_null() & (pl.col("zcta") != "00000")
             & pl.col("county_fips").is_not_null())
    r = requests.get(C.ZCTA_COUNTY_REL10_URL, timeout=300)
    r.raise_for_status()
    r10 = pl.read_csv(io.BytesIO(r.content), infer_schema_length=0).select(
        pl.col("ZCTA5").str.zfill(5).alias("zcta"),
        pl.col("GEOID").str.zfill(5).replace(C.COUNTY_FIPS_RENAMED).alias("county_fips"),
        pl.col("POPPT").cast(pl.Float64, strict=False).fill_null(0).alias("pop10"),
    ).group_by(["zcta", "county_fips"]).agg(pl.col("pop10").sum())
    df = r20.join(r10, on=["zcta", "county_fips"], how="left").with_columns(pl.col("pop10").fill_null(0))

    # Connecticut: old county pieces -> the planning region of the ZIP area.
    ct = sorted(set(df.filter(pl.col("county_fips").str.starts_with("09"))["zcta"].to_list()))
    region = _ct_region_of_zcta(ct)
    df = df.with_columns(
        pl.when(pl.col("county_fips").str.starts_with("09"))
        .then(pl.col("zcta").replace_strict(region, default=None))
        .otherwise(pl.col("county_fips")).alias("county_fips")
    ).filter(pl.col("county_fips").is_not_null())
    df = df.group_by(["zcta", "county_fips"]).agg(pl.col("land").sum(), pl.col("pop10").sum())

    df = df.with_columns(
        pl.col("pop10").sum().over("zcta").alias("tp"),
        pl.col("land").sum().over("zcta").alias("tl"),
        pl.len().over("zcta").alias("n"),
    ).with_columns(
        pl.when(pl.col("tp") > 0).then(pl.col("pop10") / pl.col("tp"))
        .when(pl.col("tl") > 0).then(pl.col("land") / pl.col("tl"))
        .otherwise(1.0 / pl.col("n")).alias("share")
    ).filter(pl.col("share") > 0)
    names = county_names()
    df = df.with_columns(
        pl.col("county_fips").replace_strict(names, default=None).alias("county_name"),
        pl.col("county_fips").str.slice(0, 2).replace_strict(C.STATE_FIPS, default=None).alias("state"),
    ).select("zcta", "county_fips", "county_name", "state", "share")
    df.write_parquet(cache)
    print(f"[ref] ZIP-area/county pieces: {df.height:,} for {df['zcta'].n_unique():,} ZIP areas")
    return _with_zip_fallback(df)


def zip_points() -> pl.DataFrame:
    """ZIP code -> lat/lon: Census ZIP-area centroids, plus GeoNames points for ZIPs with no ZIP area."""
    cents = zcta_centroids().select("zcta", "lat", "lon")
    zcta_county_shares()  # makes sure the GeoNames file is cached
    g = (pl.read_parquet(os.path.join(C.RAW_DIR, "geonames_zip_county.parquet"))
         .select("zcta", "lat", "lon").filter(pl.col("lat").is_not_null())
         .filter(~pl.col("zcta").is_in(cents["zcta"].unique().implode())))
    return pl.concat([cents, g.select(cents.columns).cast(cents.schema)])


def _with_zip_fallback(df: pl.DataFrame) -> pl.DataFrame:
    """
    Add ZIP codes that have no Census ZIP area (hospital, university and PO-box
    ZIPs), placed whole in the county GeoNames gives. Without this, doctors at
    e.g. Cleveland Clinic (44195) or Scott & White in Temple (76508) were dropped.
    """
    cache = os.path.join(C.RAW_DIR, "geonames_zip_county.parquet")
    if not os.path.exists(cache):
        r = requests.get(C.GEONAMES_ZIP_URL, timeout=300)
        r.raise_for_status()
        z = zipfile.ZipFile(io.BytesIO(r.content))
        g = pl.read_csv(io.BytesIO(z.read("US.txt")), separator="\t", has_header=False,
                        infer_schema_length=0, quote_char=None)
        g = g.select(pl.col("column_1").str.zfill(5).alias("zcta"), pl.col("column_4").alias("st"),
                     pl.col("column_6").alias("cty"),
                     pl.col("column_9").cast(pl.Float64, strict=False).alias("lat"),
                     pl.col("column_10").cast(pl.Float64, strict=False).alias("lon"))
        abbr_fips = {v: k for k, v in C.STATE_FIPS.items()}
        g = g.with_columns(pl.col("st").replace_strict(abbr_fips, default=None).alias("sf")).filter(
            pl.col("sf").is_not_null() & pl.col("cty").is_not_null() & (pl.col("cty").str.len_chars() == 3))
        g = g.with_columns((pl.col("sf") + pl.col("cty")).alias("county_fips")).select("zcta", "county_fips", "lat", "lon")
        g.write_parquet(cache)
    g = pl.read_parquet(cache).select("zcta", "county_fips")
    # Connecticut: old county code -> the planning region holding most of its residents.
    ctm = {r[0]: r[1] for r in ct_county_to_region().sort("share", descending=True)
           .group_by("old", maintain_order=True).first().select("old", "region").iter_rows()}
    g = g.with_columns(pl.col("county_fips").replace(ctm).replace(C.COUNTY_FIPS_RENAMED))
    g = g.filter(~pl.col("zcta").is_in(df["zcta"].unique().implode()))
    names = county_names()
    g = g.with_columns(
        pl.col("county_fips").replace_strict(names, default=None).alias("county_name"),
        pl.col("county_fips").str.slice(0, 2).replace_strict(C.STATE_FIPS, default=None).alias("state"),
        pl.lit(1.0).alias("share")).filter(pl.col("county_name").is_not_null())
    return pl.concat([df, g.select(df.columns)])


def ct_county_to_region() -> pl.DataFrame:
    """
    Connecticut's 8 old counties -> its 9 planning regions, with `share` = the
    part of the old county's 2010 residents who live in each region. CMS still
    reports Medicare Advantage enrollment by the old counties.
    """
    cache = os.path.join(C.RAW_DIR, "ct_county_region.parquet")
    if os.path.exists(cache):
        return pl.read_parquet(cache)
    r = requests.get(C.ZCTA_COUNTY_REL10_URL, timeout=300)
    r.raise_for_status()
    r10 = pl.read_csv(io.BytesIO(r.content), infer_schema_length=0).select(
        pl.col("ZCTA5").str.zfill(5).alias("zcta"),
        pl.col("GEOID").str.zfill(5).alias("old"),
        pl.col("POPPT").cast(pl.Float64, strict=False).fill_null(0).alias("pop10"),
    ).filter(pl.col("old").str.starts_with("09"))
    region = _ct_region_of_zcta(sorted(set(r10["zcta"].to_list())))
    df = (r10.with_columns(pl.col("zcta").replace_strict(region, default=None).alias("region"))
          .filter(pl.col("region").is_not_null())
          .group_by(["old", "region"]).agg(pl.col("pop10").sum())
          .with_columns((pl.col("pop10") / pl.col("pop10").sum().over("old")).alias("share"))
          .filter(pl.col("share") > 0).select("old", "region", "share"))
    df.write_parquet(cache)
    return df


def ct_regionize(df: pl.DataFrame, fips: str, value: str) -> pl.DataFrame:
    """Spread rows keyed by an old Connecticut county code across its planning regions."""
    old = df.filter(pl.col(fips).str.contains(r"^090(0[1-9]|1[0-5])$"))
    if old.is_empty():
        return df
    rest = df.filter(~pl.col(fips).str.contains(r"^090(0[1-9]|1[0-5])$"))
    keys = [c for c in df.columns if c not in (fips, value)]
    moved = (old.join(ct_county_to_region(), left_on=fips, right_on="old", how="inner")
             .with_columns((pl.col(value) * pl.col("share")).alias(value))
             .drop(fips, "share").rename({"region": fips})
             .group_by([fips] + keys).agg(pl.col(value).sum().round(0).cast(df.schema[value])))
    return pl.concat([rest, moved.select(df.columns)])


def zcta_county() -> pl.DataFrame:
    """ZIP area -> the one county where most of its residents live."""
    return (zcta_county_shares().sort("share", descending=True)
            .group_by("zcta", maintain_order=True).first()
            .select("zcta", "county_fips", "county_name", "state"))


def county_supply() -> pl.DataFrame:
    """
    county FIPS -> active PCPs and residents.
    Residents: the official ACS county figure. Active PCPs are only known by
    ZIP code, so a ZIP area that crosses a county line contributes to each
    county in proportion to where its residents live.
    """
    by_zip = pl.read_parquet(os.path.join(C.PROC_DIR, "active_by_zip.parquet"))
    sh = zcta_county_shares().select("zcta", "county_fips", "share")
    active = (by_zip.join(sh, left_on="zip5", right_on="zcta", how="inner")
              .group_by("county_fips")
              .agg((pl.col("active_pcps") * pl.col("share")).sum().alias("active_f")))
    m = (county_population().join(active, on="county_fips", how="full", coalesce=True)
         .with_columns(pl.col("active_f").fill_null(0.0), pl.col("population").fill_null(0)))
    return m.with_columns(
        pl.col("active_f").round(0).cast(pl.Int64).alias("active_pcps"),
        pl.when(pl.col("population") > 0)
        .then((pl.col("active_f") / pl.col("population") * 10000).round(2))
        .otherwise(None).alias("pcp_per_10k"),
    ).select("county_fips", "active_pcps", "population", "pcp_per_10k")


if __name__ == "__main__":
    print(zcta_centroids().head(3))
    print(zcta_population().head(3))
    print(zcta_county().head(3))
