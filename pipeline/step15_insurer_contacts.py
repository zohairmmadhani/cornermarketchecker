"""Step 15: a public contact for each Medicare Advantage insurer, by state.

CMS publishes one directory contact per Medicare Advantage contract (the MA
Contract Directory). This joins it to the contracts with the most members in
each state, so "who do I call at this insurer here" has an answer from a
public record. The contact is whoever the insurer listed with CMS, often a
general or compliance contact, not a provider-contracting desk.

Writes web/data/ma_contacts.json (loaded by the chat only when asked).
"""
import csv, io, json, os, zipfile, urllib.request
import polars as pl
import config as C
from step5_payers import normalize_payer

URL = "https://www.cms.gov/files/zip/ma-plan-directory.zip"
LANDING = ("https://www.cms.gov/data-research/statistics-trends-and-reports/"
           "medicare-advantagepart-d-contract-and-enrollment-data/ma-plan-directory")


def directory():
    path = os.path.join(C.RAW_DIR, "ext", "ma_plan_directory.zip")
    if not os.path.exists(path):
        req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
        open(path, "wb").write(urllib.request.urlopen(req, timeout=120).read())
    zf = zipfile.ZipFile(path)
    name = next(n for n in zf.namelist() if n.lower().endswith(".csv"))
    rows = list(csv.DictReader(io.StringIO(zf.read(name).decode("latin-1"))))
    out = {}
    for r in rows:
        g = lambda k: (r.get(k) or "").strip()
        person = " ".join(x for x in [g("Directory Contact First Name"), g("Directory Contact Last Name")] if x)
        out[g("Contract Number")] = {
            "org": g("Organization Marketing Name") or g("Legal Entity Name"),
            "title": g("Directory Contact Title"), "name": person,
            "phone": g("Directory Contact Phone") + (" ext " + g("Directory Contact Phone Ext") if g("Directory Contact Phone Ext") else ""),
            "email": g("Directory Contact Email").lower(),
            "city": ", ".join(x for x in [g("Directory Contact City"), g("Directory Contact State")] if x),
            "updated": g("Directory Contact Last Update")}
    return out, os.path.basename(name)


def main():
    D, fname = directory()
    zf = zipfile.ZipFile(os.path.join(C.RAW_DIR, "cpsc.zip"))
    rc = lambda n: pl.read_csv(io.BytesIO(zf.read(n)), infer_schema_length=0, encoding="utf8-lossy")
    enr = rc(next(n for n in zf.namelist() if "Enrollment_Info" in n)).select(
        pl.col("Contract Number").alias("contract"), pl.col("Plan ID").alias("plan"),
        pl.col("FIPS State County Code").alias("fips"), pl.col("Enrollment").alias("enr"),
    ).filter(pl.col("enr") != "*").with_columns(pl.col("enr").cast(pl.Int64, strict=False)
    ).filter(pl.col("enr").is_not_null() & (pl.col("fips").str.len_chars() == 5))
    ci = rc(next(n for n in zf.namelist() if "Contract_Info" in n)).select(
        pl.col("Contract ID").alias("contract"), pl.col("Plan ID").alias("plan"),
        pl.col("Plan Type").alias("pt"), pl.col("Organization Type").alias("ot"),
        pl.col("Parent Organization").alias("parent"))
    ma = enr.join(ci, on=["contract", "plan"], how="left").filter(
        ~(pl.col("pt").fill_null("").str.contains("PDP") | pl.col("ot").fill_null("").str.contains("Prescription Drug")))
    ma = ma.with_columns(
        pl.col("parent").map_elements(normalize_payer, return_dtype=pl.Utf8).alias("payer"),
        pl.col("fips").str.slice(0, 2).replace_strict(C.STATE_FIPS, default=None).alias("st"))
    g = (ma.filter(pl.col("st").is_not_null()).group_by(["st", "payer", "contract"])
           .agg(pl.col("enr").sum().alias("m")).sort(["st", "payer", "m"], descending=[False, False, True]))
    out, seen = {}, {}
    for st, payer, contract, m in g.iter_rows():
        d = D.get(contract)
        if not d or not (d["phone"] or d["email"]) or m < 500:
            continue
        k = (st, payer)
        if seen.get(k, 0) >= 2:
            continue
        seen[k] = seen.get(k, 0) + 1
        out.setdefault(st, {}).setdefault(payer, []).append(
            [contract, d["org"], m, d["title"], d["name"], d["phone"], d["email"], d["city"], d["updated"]])
    path = os.path.join(C.ROOT, "web", "data", "ma_contacts.json")
    json.dump({"source": "CMS MA Contract Directory (" + fname + ")", "url": LANDING,
               "fields": ["contract", "organisation", "members_in_state", "contact_title", "contact_name",
                          "phone", "email", "contact_city", "contact_last_updated"],
               "states": out}, open(path, "w"), separators=(",", ":"))
    print(f"[step15] wrote {path}: {len(out)} states, {sum(len(v) for v in out.values())} insurer-state rows, {os.path.getsize(path):,} bytes")


if __name__ == "__main__":
    main()
