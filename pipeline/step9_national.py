"""Step 9: one light file for the whole-USA map.

Reads every web/data/states/XX.json written by step 4 and writes web/data/us.json:
every county's shape and county-level facts, with each county's largest Medicare
Advantage insurers, plus every insurer's national totals. It also writes
web/data/us_pins.json: every solo doctor age 66+ in all states, for the doctor dots
and doctor list on the whole-USA map. Employer names and ZIP codes stay in the state
files, which the page loads when a state is picked or a county is clicked.
"""
import json
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web" / "data"
DROP = {"emps", "clin", "shut", "ma27", "stars", "aco", "gap", "brief", "mcdc"}          # long name lists; shown once a state is open


def main() -> None:
    feats, pins, pay = [], [], {}
    for f in sorted((WEB / "states").glob("*.json")):
        s = json.loads(f.read_text())
        st = s["state"]
        for p in s["pins"]:
            pins.append([p["geometry"]["coordinates"], dict(p["properties"], st=st)])
        for y in s.get("payers") or []:
            a = pay.setdefault(y["name"], {"name": y["name"], "state_members": 0, "exposed_members": 0,
                                           "exposed_counties": [], "dsnp_members": 0, "dsnp_counties": [], "states": 0})
            a["state_members"] += y.get("state_members") or 0
            a["exposed_members"] += y.get("exposed_members") or 0
            a["dsnp_members"] += y.get("dsnp_members") or 0
            a["states"] += 1
            a["exposed_counties"] += [dict(c, county=c["county"] + ", " + st, st=st) for c in y.get("exposed_counties") or []]
            a["dsnp_counties"] += [dict(c, st=st) for c in y.get("dsnp_counties") or []]
        by = {}
        for p in s["pins"]:
            q = p["properties"]
            by.setdefault(q.get("county"), []).append(q)
        for c in s["counties"]:
            q = {k: v for k, v in c["properties"].items() if k not in DROP}
            ds = by.get(q["NAME"], [])
            wd = [p for p in ds if p.get("is_winddown")]
            q["st"] = s["state"]
            q["_risk"] = len(ds)
            q["_wd"] = len(wd)
            q["_thin"] = sum(1 for p in wd if p.get("thin_local_supply"))
            q["_steep"] = sum(1 for p in ds if p.get("decline_band") in ("steep", "stopped"))
            q["_pat"] = sum(p.get("benes_latest") or 0 for p in wd)
            feats.append({"type": "Feature", "properties": q, "geometry": c["geometry"]})
    payers = sorted(pay.values(), key=lambda a: -a["state_members"])
    for a in payers:
        a["exposed_counties"] = sorted(a["exposed_counties"], key=lambda c: -c["members"])[:40]
        a["dsnp_counties"] = sorted(a["dsnp_counties"], key=lambda c: -c["members"])[:10]
    out = {"state": "US", "bbox": [-124.8, 24.5, -66.9, 49.4], "counties": feats, "payers": payers}
    (WEB / "us_pins.json").write_text(json.dumps(pins, separators=(",", ":")))
    print(f"[step9] {len(pins):,} doctors -> us_pins.json; {len(payers)} insurers nationally")
    p = WEB / "us.json"
    p.write_text(json.dumps(out, separators=(",", ":")))
    print(f"[step9] {len(feats):,} counties -> {p} ({p.stat().st_size/1e6:.1f} MB)")


if __name__ == "__main__":
    main()
