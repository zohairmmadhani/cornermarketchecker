"""Step 9: one light file for the whole-USA map.

Reads every web/data/states/XX.json written by step 4 and writes web/data/us.json:
every county's shape and county-level facts, with the per-doctor detail reduced to
county counts. Doctor dots, insurer lists, employer names and ZIP codes stay in the
state files, which the page loads when a state is picked or a county is clicked.
"""
import json
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web" / "data"
DROP = {"emps", "clin", "ins"}          # long name lists; shown once a state is open


def main() -> None:
    feats = []
    for f in sorted((WEB / "states").glob("*.json")):
        s = json.loads(f.read_text())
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
    out = {"state": "US", "bbox": [-124.8, 24.5, -66.9, 49.4], "counties": feats}
    p = WEB / "us.json"
    p.write_text(json.dumps(out, separators=(",", ":")))
    print(f"[step9] {len(feats):,} counties -> {p} ({p.stat().st_size/1e6:.1f} MB)")


if __name__ == "__main__":
    main()
