"""
Is newer source data out than the site was built from?

Compares the release each main source is on today with what web/data/summary.json
records, and prints one line per source that has moved on. Exit code 0 always; the
count of stale sources goes to GITHUB_OUTPUT (stale=N, body=...) when run in a workflow.
It downloads no data files, only catalog pages.

    python pipeline/check_sources.py
"""
from __future__ import annotations
import json, os, re
import requests
import config as C
import catalog

UA = {"User-Agent": "Mozilla/5.0 (data pipeline)"}


def main() -> None:
    s = json.load(open(os.path.join(C.WEB_DATA, "summary.json")))
    used = {x["name"]: x for x in s.get("sources", []) if x}
    find = lambda pat: next((v for k, v in used.items() if re.search(pat, k)), {})
    stale, checked = [], 0

    def check(label, have, now):
        nonlocal checked
        checked += 1
        if have and now and str(now) > str(have):
            stale.append(f"- {label}: site uses {have}, latest is {now}")

    try:
        check("Doctors and clinicians file (Care Compare)", find(r"Care Compare").get("modified"), catalog.care_compare().get("modified"))
    except Exception as e:
        print("care compare not checked:", e)
    try:
        check("Medicare billing by clinician (Part B), latest year", s.get("data_years", {}).get("partb_latest"), max(catalog.partb_by_provider()))
    except Exception as e:
        print("part B not checked:", e)
    try:
        html = requests.get("https://www.cms.gov/medicare/payment/fee-schedules/physician/pfs-relative-value-files", headers=UA, timeout=60).text
        check("Medicare fee schedule release", find(r"Physician Fee Schedule").get("release"),
              max(re.findall(r'pfs-relative-value-files/(rvu\d\d[a-z])"', html)))
    except Exception as e:
        print("fee schedule not checked:", e)
    try:
        yr = requests.get("https://data.cdc.gov/resource/qnzd-25i4.json", params={"$select": "max(year)"}, timeout=60).json()[0]["max_year"]
        check("CDC PLACES survey year", find(r"CDC PLACES").get("modified"), yr)
    except Exception as e:
        print("PLACES not checked:", e)

    built = s.get("generated", "")
    print(f"Site data built {built}; {checked} sources checked, {len(stale)} with newer data.")
    print("\n".join(stale))
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"stale={len(stale)}\n")
            f.write("body<<EOF\nThe site was built on " + built + ". Newer source data is out:\n\n" + "\n".join(stale)
                    + "\n\nTo refresh: run `python pipeline/run_all.py`, check the site, and merge.\nEOF\n")


if __name__ == "__main__":
    main()
