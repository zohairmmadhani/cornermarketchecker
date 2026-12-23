"""Refresh the list of practices on Corner Health's own website.

Corner's public site links a booking page for each provider; each page gives the practice
name, its street address and the insurers it lists as in network. We keep one row per
address with a clinician count; no provider names are kept. The result is committed as
pipeline/corner_web_sites.json so a rebuild works even when the site cannot be reached.
"""
import re, html, json, time, datetime, collections, urllib.request
from pathlib import Path

BASE = "https://www.cornerhealth.com"
OUT = Path(__file__).with_name("corner_web_sites.json")
UA = {"User-Agent": "Mozilla/5.0", "Accept": "*/*"}
LINK = re.compile(r"https://providers\.cornerhealth\.com/[a-z0-9/-]*-c[0-9a-f]{7}")


def get(u, tries=3):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=30) as r:
                return r.read().decode("utf-8", "ignore")
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(4 * (k + 1))        # the booking site refuses bursts; wait and try again


def text(h):
    t = html.unescape(re.sub(r"<script.*?</script>|<style.*?</style>", "", h, flags=re.S))
    return re.sub(r"(\s*\|\s*)+", " | ", re.sub(r"<[^>]+>", " | ", t))


def main():
    locs = re.findall(r"<loc>(.*?)</loc>", get(BASE + "/sitemap.xml"))
    pages = [BASE + "/"] + [u for u in locs if "/l/" in u or "/state/" in u or re.search(r"/ls/[a-z]{2}-(primary-care|family-medicine|general-practitioner|acute-care)$", u)]
    links = set()
    for u in pages:
        links |= {x.replace("/book/", "/") for x in LINK.findall(get(u))}; time.sleep(0.3)
    sites = collections.OrderedDict()
    for u in sorted(links):
        try:
            t = text(get(u))
        except Exception:
            continue
        time.sleep(1.0)
        m = re.search(r"Office location \| ([^|]+?) \| ([^|·]+?) · ([^|,]+?), ([A-Z]{2}) (\d{5})", t)
        if not m:
            continue
        a = re.search(r"accepts ([^.|]+?),? and is welcoming", t) or re.search(r"accepts ([^.|]+?)\.", t)
        ins = [x.strip() for x in re.split(r",\s*(?:and\s+)?|\s+and\s+", a.group(1)) if x.strip()] if a else []
        num = (re.match(r"\D*(\d+)", m.group(2)) or [None, ""])[1]
        o = sites.setdefault((m.group(5), num), {"practice": m.group(1).strip(), "addr": m.group(2).strip(" ,"), "city": m.group(3).strip(), "st": m.group(4), "zip": m.group(5), "n": 0, "ins": set()})
        o["n"] += 1; o["ins"] |= {"TRICARE" if x.lower() == "tricare" else x for x in ins}
    rows = [dict(v, ins=sorted(v["ins"])) for v in sites.values()]
    old = len(json.loads(OUT.read_text())["sites"]) if OUT.exists() else 0
    if len(rows) < max(20, 0.8 * old):
        raise SystemExit(f"only {len(rows)} sites parsed against {old} on file; keeping the existing file")
    OUT.write_text(json.dumps({"as_of": datetime.date.today().strftime("%B %Y"), "providers": sum(r["n"] for r in rows), "sites": rows}, indent=0))
    print(f"corner website: {len(rows)} addresses, {sum(r['n'] for r in rows)} providers -> {OUT}")


if __name__ == "__main__":
    main()
