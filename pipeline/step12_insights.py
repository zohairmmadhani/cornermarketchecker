"""Step 12: work the sums out once, here, so the page and the chat only have to recall them.

Runs after step 4. For every county it adds to web/data/states/XX.json:

  rk     where the county stands on each measure: [rank in its state, counties ranked in
         the state, share of all US counties with a lower value (0-100)]
  calc   gaps worked out against the state's own rate: doctors short of the state rate,
         wellness visits and emergency visits that differ from the state rate, residents
         by who pays for their care, doctors per required network minimum, and so on
  brief  the same facts as short plain sentences, grouped by who needs them

and to web/data/summary.json an "insights" block: patterns across all US counties
(what goes with a thin doctor supply, with nurse practitioners doing more of the visits,
with full practice authority), each a resident-weighted average, plus national counts.

These are associations in public data, not causes. Nothing here is a forecast.
"""
import json
import math
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web" / "data"

# key -> (plain name, unit, "hi"/"lo" = which end means more unmet need or cost, or "" for neither)
MEASURES = {
    "supply_per_10k": ("primary-care doctors per 10,000 residents", "", "lo"),
    "awv24": ("annual wellness visits per 100 traditional-Medicare patients", "", "lo"),
    "er": ("emergency visits per 1,000 traditional-Medicare patients", "", "hi"),
    "fac24": ("share of primary-care visits billed at hospital facility rates", "%", "hi"),
    "cov_mcd": ("share of under-65 residents on Medicaid", "%", "hi"),
    "cov_none": ("share of under-65 residents uninsured", "%", "hi"),
    "income": ("median household income", "$", "lo"),
    "p65_growth": ("growth in residents 65+, 2020 to 2025", "%", "hi"),
    "p65_share": ("share of residents 65+", "%", ""),
    "permits_per1k": ("new homes permitted per 1,000 residents", "", "hi"),
    "np24": ("share of primary-care visits by nurse practitioners", "%", ""),
    "ma_rate": ("share of Medicare patients in Medicare Advantage", "%", ""),
    "pct_low": ("share of Medicare Advantage members in plans under 4 stars", "%", "hi"),
    "bonus_gap": ("bonus money tied to reaching 4 stars, $ a year (ceiling)", "$", "hi"),
    "per_min": ("primary-care doctors per one Medicare requires a plan to contract", "", "lo"),
    "winddown": ("solo doctors age 66+ winding down", "", "hi"),
    "dsnp": ("members of Medicare-plus-Medicaid special-needs plans", "", "hi"),
    "rate": ("Medicare payment to a plan per member per year", "$", ""),
    "kids_share": ("share of residents under 18", "%", ""),
    "women_share": ("share of residents who are women 15 to 44", "%", ""),
    "p85_share": ("share of residents 85+", "%", ""),
    "uc_per100k": ("urgent-care sites per 100,000 residents", "", ""),
    "jobs_per_worker": ("jobs in the county per working-age resident", "", ""),
}


SHORT = {
    "residents_per_doctor": "rpd", "doctors_nps_and_pas_per_10k": "all10k", "doctors_short_of_state_rate": "short",
    "traditional_medicare_patients": "tm", "wellness_visits_a_year_below_state_rate": "awv_gap",
    "emergency_visits_a_year_above_state_rate": "er_x", "residents_by_who_pays": "mix",
    "doctors_per_required_network_minimum": "per_min", "nurse_practitioners_can_count_toward_network_minimum": "np_net",
    "network_minimum_at_recent_growth": "net_next", "in_worst_quarter_of_its_state_on": "lists",
    "in_the_tenth_of_us_counties_with_most_need_or_cost_on": "out",
}


NEED = ["supply_per_10k", "awv24", "er", "cov_mcd", "cov_none", "pct_low", "per_min", "p65_growth", "fac24", "income"]


def n0(v):
    return v if isinstance(v, (int, float)) else None


def fmt(v):
    return f"{int(round(v)):,}"


def money(v):
    return f"${v/1e9:.1f} billion" if v >= 1e9 else f"${v/1e6:.1f} million" if v >= 1e6 else f"${fmt(v)}"


def wavg(rows, key, w="population"):
    a = [(r[key], r.get(w) or 0) for r in rows if n0(r.get(key)) is not None and (r.get(w) or 0) > 0]
    t = sum(x[1] for x in a)
    return round(sum(v * x for v, x in a) / t, 1) if t else None


def groups(rows, key, labels):
    """Split counties into equal-population groups by `key`; describe each group."""
    a = sorted((r for r in rows if n0(r.get(key)) is not None and (r.get("population") or 0) > 0), key=lambda r: r[key])
    tot, out, acc, cut = sum(r["population"] for r in a), [], 0, [[] for _ in labels]
    for r in a:
        cut[min(len(labels) - 1, int(len(labels) * acc / tot))].append(r)
        acc += r["population"]
    for lab, g in zip(labels, cut):
        if not g:
            continue
        out.append({
            "group": lab, "counties": len(g), "residents": sum(r["population"] for r in g),
            "range": f"{g[0][key]} to {g[-1][key]}",
            "primary_care_doctors_per_10k": wavg(g, "supply_per_10k"),
            "nurse_practitioner_share_of_primary_care_visits_percent": wavg(g, "np24"),
            "wellness_visits_per_100_traditional_medicare": wavg(g, "awv24"),
            "emergency_visits_per_1000_traditional_medicare": wavg(g, "er"),
            "percent_uninsured_under_65": wavg(g, "cov_none"),
            "percent_medicaid_under_65": wavg(g, "cov_mcd"),
            "percent_of_medicare_advantage_members_in_plans_under_4_stars": wavg(g, "pct_low", "m_rated"),
            "percent_of_visits_billed_at_hospital_facility_rates": wavg(g, "fac24"),
        })
    return out


HOW_TEXT = {"visit": "a clinic visit counts", "starts": "clinic orders it, counts once done", "survey": "member survey"}


def mnote(M: dict, k: str, rate) -> str:
    """A weak measure with its score, the 4-star bar, the points short and how a clinic touches it."""
    s, cut = M[k]["name"], M[k].get("cut4")
    if rate is not None and cut is not None and cut - rate >= 0.5:
        return f"{s} {rate:.0f}, {cut - rate:.0f} short of the 4-star bar of {cut:.0f} ({HOW_TEXT[M[k]['how']]})"
    return s + (f" ({HOW_TEXT[M[k]['how']]})" if M[k].get("how") else "")


def main() -> None:
    summ = json.loads((WEB / "summary.json").read_text())
    files = sorted((WEB / "states").glob("*.json"))
    data = {f: json.loads(f.read_text()) for f in files}
    allc = []
    ZC, HCC = {}, {}          # county -> its ZIP rows; county -> health-centre sites
    for f, s in data.items():
        z2c = {}
        for z, v in (s.get("zipcov") or {}).items():
            ZC.setdefault(v[6], []).append((z, v)); z2c[z] = v[6]
        for z, rows in (s.get("chc") or {}).items():
            if z in z2c:
                HCC.setdefault(z2c[z], []).extend([r + [z] for r in rows])
    for f, s in data.items():
        st = s["state"]
        R = ((summ["states"].get(st) or {}).get("signals") or {}).get("rates") or {}
        for c in s["counties"]:
            q = c["properties"]
            q.pop("rk", None); q.pop("calc", None); q.pop("brief", None); q.pop("per_min", None)
            q["_st"], q["_R"], q["_fpa"] = st, R, bool((summ["states"].get(st) or {}).get("fpa"))
            q["_sn"] = (summ["states"].get(st) or {}).get("name") or st
            if q.get("m_rated"):
                q["pct_low"] = round(100 * (q.get("m_low") or 0) / q["m_rated"], 1)
            if q.get("net_min"):
                q["per_min"] = round((q.get("active_pcps") or 0) / q["net_min"], 1)
            allc.append(q)

    # --- where each county stands ---
    for k in MEASURES:
        vals = sorted(q[k] for q in allc if n0(q.get(k)) is not None)
        if not vals:
            continue
        import bisect
        by = {}
        for q in allc:
            if n0(q.get(k)) is not None:
                by.setdefault(q["_st"], []).append(q)
        for st, rows in by.items():
            rows.sort(key=lambda q: -q[k])
            for i, q in enumerate(rows):
                rank = 1 + sum(1 for x in rows[:i] if x[k] > q[k])     # ties share a rank
                q.setdefault("rk", {})[k] = [rank, len(rows), round(100 * bisect.bisect_left(vals, q[k]) / len(vals))]

    # --- gaps against the state's own rate, and plain sentences ---
    for q in allc:
        R, pop, sn = q["_R"], q.get("population") or 0, q["_sn"]
        name = q.get("NAME") or "This county"
        calc, P, I, O = {}, [], [], []
        rk = q.get("rk") or {}
        pc = lambda k: rk.get(k, [0, 0, None])[2]
        per, sper = n0(q.get("supply_per_10k")), n0(R.get("pcps_per_10k"))
        if pop and q.get("active_pcps") is not None:
            calc["residents_per_doctor"] = round(pop / q["active_pcps"]) if q["active_pcps"] else None
            allclin = q["active_pcps"] + (q.get("np_n") or 0) + (q.get("pa_n") or 0)
            calc["doctors_nps_and_pas_per_10k"] = round(1e4 * allclin / pop, 1)
        if pop and per is not None and sper:
            short = math.ceil((sper - per) * pop / 1e4)
            calc["doctors_short_of_state_rate"] = max(0, short)
            s = f"{name} has {fmt(q.get('active_pcps') or 0)} primary-care doctors for {fmt(pop)} residents: {per} per 10,000 against {sper} across {sn}"
            if pc("supply_per_10k") is not None:
                s += f", lower than {100 - pc('supply_per_10k')}% of US counties"
            s += f". Reaching {sn}'s rate would take {fmt(short)} more doctors." if short > 0 else "."
            P.append(s)
        tm = round(q["ma_members"] * (100 - q["ma_rate"]) / q["ma_rate"]) if q.get("ma_members") and q.get("ma_rate") and q["ma_rate"] < 100 else None
        if tm:
            calc["traditional_medicare_patients"] = tm
        if tm and n0(q.get("awv24")) is not None and R.get("awv24"):
            gap = round((R["awv24"] - q["awv24"]) * tm / 100)
            calc["wellness_visits_a_year_below_state_rate"] = max(0, gap)
            P.append(f"Annual wellness visits: {q['awv24']} per 100 traditional-Medicare patients against {R['awv24']} across {sn}"
                     + (f"; at {sn}'s rate about {fmt(gap)} more would happen a year among the county's roughly {fmt(tm)} traditional-Medicare patients." if gap > 0 else "."))
        if tm and n0(q.get("er")) is not None and R.get("er"):
            x = round((q["er"] - R["er"]) * tm / 1000)
            calc["emergency_visits_a_year_above_state_rate"] = max(0, x)
            P.append(f"Emergency visits: {fmt(q['er'])} per 1,000 traditional-Medicare patients against {fmt(R['er'])} across {sn}"
                     + (f"; about {fmt(x)} visits a year above {sn}'s rate." if x > 0 else "."))
        u65 = q.get("u65")
        if u65 and n0(q.get("cov_emp")) is not None:
            mix = {"employer_cover_under_65": round(u65 * q["cov_emp"] / 100), "medicaid_under_65": round(u65 * (q.get("cov_mcd") or 0) / 100),
                   "uninsured_under_65": round(u65 * (q.get("cov_none") or 0) / 100), "medicare_advantage": q.get("ma_members") or 0,
                   "traditional_medicare": tm or 0}
            calc["residents_by_who_pays"] = mix
            P.append(f"Who pays: about {fmt(mix['employer_cover_under_65'])} residents under 65 have employer cover, {fmt(mix['medicaid_under_65'])} "
                     f"are on Medicaid ({q.get('cov_mcd')}%; {sn} {R.get('cov_mcd')}%) and {fmt(mix['uninsured_under_65'])} are uninsured "
                     f"({q.get('cov_none')}%; {sn} {R.get('cov_none')}%); {fmt(mix['medicare_advantage'])} are in Medicare Advantage"
                     + (f" and about {fmt(tm)} in traditional Medicare." if tm else "."))
        if q.get("p65_added") is not None and n0(q.get("p65_growth")) is not None:
            P.append(f"Residents 65+ grew {q['p65_growth']}% from 2020 to 2025 ({'+' if q['p65_added'] >= 0 else ''}{fmt(q['p65_added'])} people); {sn} grew {R.get('p65_growth')}%.")
        if q.get("shut_n"):
            P.append(f"{q['shut_n']} hospital or clinic site{'s' if q['shut_n'] != 1 else ''} here left Medicare since 2023"
                     + (f", {q['shut_hosp']} of them hospitals." if q.get("shut_hosp") else "."))

        # insurers
        if q.get("m_rated"):
            low = q.get("m_low") or 0
            s = f"{fmt(low)} of {fmt(q['m_rated'])} Medicare Advantage members ({q['pct_low']}%; {sn} {R.get('pct_low')}%) are in plans rated under 4 stars for 2027"
            if q.get("m_half"):
                s += f", {fmt(q['m_half'])} of them at 3.5"
            if low and q.get("bonus"):
                s += f". At 4 stars Medicare's payment rate here rises ${fmt(q['bonus'])} per member a year: a ceiling of {money(q.get('bonus_gap') or 0)} a year"
            I.append(s + ".")
            lows = [r for r in (q.get("stars") or []) if r[3] > 0][:4]
            if lows:
                I.append("Insurers with members in plans under 4 stars here: " + "; ".join(
                    f"{r[0]} {fmt(r[3])} members (ceiling {money(r[6])})" for r in lows) + ".")
            weak = [r for r in (q.get("stars") or []) if r[5]][:4]
            if weak:
                M = summ["incentives"]["measures"]
                I.append("Primary-care quality scores at 2 stars or fewer: " + "; ".join(
                    f"{r[0]}: {', '.join(mnote(M, k, (r[7] if len(r) > 7 else {}).get(k)) for k in r[5])}" for r in weak) + ".")
        if q.get("net_min"):
            calc["doctors_per_required_network_minimum"] = q["per_min"]
            np_counts = bool(q.get("hpsa"))
            calc["nurse_practitioners_can_count_toward_network_minimum"] = np_counts
            g = n0(q.get("p65_growth"))
            if g is not None:
                calc["network_minimum_at_recent_growth"] = math.ceil(q["net_min"] * (1 + g / 100))
            s = (f"Medicare's network rule: {q['net_type']} county; each plan must contract at least {q['net_min']} primary-care "
                 f"provider{'s' if q['net_min'] != 1 else ''} within {q.get('net_time')} minutes or {q.get('net_dist')} miles of members. "
                 f"The county has {fmt(q.get('active_pcps') or 0)} primary-care doctors, {q['per_min']} for each one required")
            if q.get("net_custom"):
                s += f"; Medicare has lengthened the distance limit here from the standard {q['net_custom']} miles because providers are scarce"
            s += ". " + ("Part or all of the county is a federal primary-care shortage area, where a nurse practitioner who is a member's main source of primary care can count toward that minimum."
                         if np_counts else "No federal primary-care shortage area is designated here, so nurse practitioners do not count toward that minimum.")
            I.append(s)
        if q.get("gap"):
            I.append("Sell Medicare Advantage in most neighbouring counties but not here: " + "; ".join(
                f"{r[0]} (in {r[1]} of {r[2]} neighbours, about {fmt(r[4])} members at its share there)" for r in q["gap"]) + ".")
        if q.get("ma_in") or q.get("ma_out"):
            I.append(("Entering for 2027: " + ", ".join(q["ma_in"]) + ". " if q.get("ma_in") else "")
                     + ("Leaving for 2027: " + ", ".join(q["ma_out"]) + "." if q.get("ma_out") else ""))
        if q.get("mcdc"):
            I.append(f"Medicaid plan members living in this county ({q.get('mcdc_asof')}, state enrolment report): "
                     + "; ".join(f"{p} {fmt(n)}" for p, n in q["mcdc"]) + f". All Medicaid managed care here: {fmt(q.get('mcdc_all') or 0)}.")
        if q.get("dsnp"):
            I.append(f"{fmt(q['dsnp'])} residents are in Medicare-plus-Medicaid special-needs plans.")

        # opening a clinic
        if n0(q.get("np24")) is not None:
            O.append(f"Nurse practitioners billed {q['np24']}% of Medicare primary-care visits here in 2024 ({sn} {R.get('np24')}%); "
                     f"{fmt(q.get('np_n') or 0)} nurse practitioners and {fmt(q.get('pa_n') or 0)} physician assistants bill primary care in the county.")
        O.append(f"{sn} {'lets nurse practitioners practise without a doctor agreement' if q['_fpa'] else 'is not on the full-practice-authority list; check the state rule before planning an independent clinic'}.")
        if n0(q.get("rate")):
            O.append(f"Medicare pays a plan ${fmt(q['rate'])} per member a year here before any bonus ({sn} ${fmt(R.get('rate') or 0)}).")
        if q.get("aco_pc"):
            O.append(f"{fmt(q['aco_pc'])} primary-care clinicians here work in practices that belong to doctor groups paid on cost and quality; largest: {q['aco'][0][0]}.")
        if q.get("jobs"):
            O.append(f"{fmt(q['jobs'])} jobs at workplaces in the county; {fmt(q.get('est100') or 0)} workplaces with 100+ staff, {fmt(q.get('est500') or 0)} with 500+.")
        who = [f"{q[k]}% {lab}" for k, lab in (("kids_share", "under 18"), ("women_share", "women 15 to 44"), ("p65_share", "65+"), ("p85_share", "85+")) if n0(q.get(k)) is not None]
        if who:
            O.append("Residents: " + ", ".join(who) + (f"; {q['nh_n']} nursing home{'s' if q['nh_n'] != 1 else ''}" if q.get("nh_n") else "") + ".")

        # who already serves the county, where need concentrates, and who covers the workers
        fips = q.get("GEOID")
        hc = HCC.get(fips) or []
        bits = [f"{fmt(q.get('active_pcps') or 0)} primary-care doctors", f"{fmt(q.get('np_n') or 0)} nurse practitioners and {fmt(q.get('pa_n') or 0)} physician assistants billing primary care"]
        for k, lab in (("uc", "urgent-care sites"), ("chc_n", "community health centre sites"), ("rhc_n", "rural health clinics"), ("hosp_n", "hospitals")):
            if q.get(k) is not None:
                bits.append(f"{fmt(q[k])} {lab}")
        s = "Already serving the county: " + ", ".join(bits)
        if calc.get("residents_per_doctor"):
            s += f"; {fmt(calc['residents_per_doctor'])} residents per doctor"
        O.insert(0, s + ".")
        if hc:
            orgs = {}
            for r in hc:
                orgs[r[1]] = orgs.get(r[1], 0) + 1
            O.append(f"Community health centre sites with an address on file ({len(hc)}; they see Medicaid and uninsured patients on a sliding fee): "
                     + "; ".join(f"{o} ({n} site{'s' if n != 1 else ''})" for o, n in sorted(orgs.items(), key=lambda kv: -kv[1])[:4]) + ".")
        zr = [(z, v, round(v[0] * ((v[2] or 0) + (v[3] or 0)) / 100)) for z, v in ZC.get(fips, []) if v[0]]
        zr.sort(key=lambda x: -x[2])
        if zr and zr[0][2] > 0:
            calc["_zips"] = [[z, n] for z, v, n in zr[:3]]
            hz = {}
            for r in hc:
                hz[r[6]] = hz.get(r[6], 0) + 1
            P.append("ZIP codes with the most residents under 65 on Medicaid or uninsured (head-count): " + "; ".join(
                f"{z} {v[7] or ''} {fmt(n)} people ({v[2]}% Medicaid, {v[3]}% uninsured; {hz.get(z, 0)} health centre site{'' if hz.get(z, 0) == 1 else 's'})".replace("  ", " ")
                for z, v, n in zr[:3]) + ".")
        if n0(q.get("lep")) is not None and R.get("lep") is not None:
            P.append(f"{q['lep']}% of households have limited English ({sn} {R['lep']}%).")
        em = sorted((e for e in (q.get("emps") or []) if len(e) > 5 and e[5] == "employer"), key=lambda e: -(e[2] or 0))[:4]
        if em:
            ws = [x for x in (q.get("clin") or []) if x[3] == "ws"]
            O.append("Largest employer health plans filed from an address here (people covered across the whole plan, wherever they work): " + "; ".join(
                f"{e[0].title()}, {e[1]}, {fmt(e[2])} covered{', ' + e[4] if e[4] else ''}" for e in em)
                + f". Workplace clinics named in the county: {q.get('ws') if q.get('ws') is not None else len(ws)}.")

        # what stands out against all US counties
        out = []
        for k, (lab, _, d) in MEASURES.items():
            p = pc(k)
            if p is None or not d:
                continue
            if (d == "hi" and p >= 90) or (d == "lo" and p <= 10):
                out.append(k)
        calc["_out"] = out
        # need measures on which the county sits in the worst quarter of its own state
        lists = []
        for k in NEED:
            r = rk.get(k)
            if not r or r[1] < 8:
                continue
            cut = math.ceil(r[1] / 4)
            if (MEASURES[k][2] == "hi" and r[0] <= cut) or (MEASURES[k][2] == "lo" and r[0] > r[1] - cut):
                lists.append(k)
        calc["_lists"] = lists
        q["calc"] = calc
        q["brief"] = {"patients": P, "insurers": I, "opening_a_clinic": O}

    # --- every state, and every insurer in it, written up once ---
    S = summ["states"]
    srank = {}
    for k in ("pcps_per_10k", "awv24", "er", "fac24", "cov_mcd", "cov_none", "np24", "pct_low", "p65_growth", "rate"):
        a = sorted(((st, (s.get("signals") or {}).get("rates", {}).get(k)) for st, s in S.items()), key=lambda x: -(x[1] if n0(x[1]) is not None else -1e9))
        a = [x for x in a if n0(x[1]) is not None]
        for i, (st, v) in enumerate(a):
            srank.setdefault(st, {})[k] = (i + 1, len(a))
    NR = (summ.get("national") or {}).get("rates") or {}
    for f, s in data.items():
        st, sn = s["state"], (S.get(s["state"]) or {}).get("name") or s["state"]
        sig = (S.get(st) or {}).get("signals") or {}
        R = sig.get("rates") or {}
        C = [c["properties"] for c in s["counties"]]
        nm = lambda q: q.get("NAME") or "?"
        top = lambda key, n=3: [q for q in sorted(C, key=lambda q: -(key(q) or 0)) if (key(q) or 0) > 0][:n]
        rk_s = lambda k: (f"; rank {srank[st][k][0]} of {srank[st][k][1]} states, 1 = highest" if k in srank.get(st, {}) else "")
        B = []
        if R.get("pcps_per_10k") is not None:
            B.append(f"{sn} has {R['pcps_per_10k']} primary-care doctors per 10,000 residents (all states {NR.get('pcps_per_10k')}{rk_s('pcps_per_10k')}), "
                     f"{R.get('awv24')} annual wellness visits per 100 traditional-Medicare patients (all states {NR.get('awv24')}{rk_s('awv24')}) and "
                     f"{fmt(R.get('er') or 0)} emergency visits per 1,000 (all states {fmt(NR.get('er') or 0)}{rk_s('er')}).")
        if R.get("cov_mcd") is not None:
            B.append(f"Under 65: {R.get('cov_emp')}% have employer cover, {R['cov_mcd']}% are on Medicaid (all states {NR.get('cov_mcd')}%) and {R.get('cov_none')}% are uninsured "
                     f"(all states {NR.get('cov_none')}%{rk_s('cov_none')}). {R.get('ma_rate')}% of Medicare patients are in Medicare Advantage.")
        for lab, key, unit in (("Most primary-care doctors short of the state rate", lambda q: q["calc"].get("doctors_short_of_state_rate"), "doctors"),
                               ("Most wellness visits a year below the state rate", lambda q: q["calc"].get("wellness_visits_a_year_below_state_rate"), "visits"),
                               ("Most emergency visits a year above the state rate", lambda q: q["calc"].get("emergency_visits_a_year_above_state_rate"), "visits"),
                               ("Most uninsured residents under 65", lambda q: (q["calc"].get("residents_by_who_pays") or {}).get("uninsured_under_65"), "people"),
                               ("Most residents under 65 on Medicaid", lambda q: (q["calc"].get("residents_by_who_pays") or {}).get("medicaid_under_65"), "people")):
            t = top(key, 4)
            if t:
                B.append(f"{lab}: " + "; ".join(f"{nm(q)} ({fmt(key(q))} {unit})" for q in t) + ".")
        need_n = lambda q: (lambda m: (m.get("medicaid_under_65", 0) + m.get("uninsured_under_65", 0)) if m else 0)(q["calc"].get("residents_by_who_pays"))
        t = top(need_n, 4)
        if t:
            B.append("Most residents under 65 on Medicaid or uninsured, by head-count: " + "; ".join(f"{nm(q)} ({fmt(need_n(q))})" for q in t) + ".")
        t = [q for q in sorted(C, key=lambda q: -((q.get("cov_mcd") or 0) + (q.get("cov_none") or 0))) if (q.get("population") or 0) >= 10000][:4]
        if t:
            B.append("Highest share of under-65s on Medicaid or uninsured (counties of 10,000+): " + "; ".join(
                f"{nm(q)} ({round((q.get('cov_mcd') or 0) + (q.get('cov_none') or 0), 1)}%, {fmt(need_n(q))} people)" for q in t) + ".")
        mm = [q for q in C if (q.get("ma_members") or 0) >= 5000 and q["calc"].get("doctors_short_of_state_rate", 0) > 0
              and (q["calc"].get("wellness_visits_a_year_below_state_rate", 0) > 0 or q["calc"].get("emergency_visits_a_year_above_state_rate", 0) > 0)]
        mm.sort(key=lambda q: (q.get("supply_per_10k") or 99))
        if mm:
            B.append("Counties with 5,000+ Medicare Advantage members that are short of doctors and also below the state on wellness visits or above it on emergency visits, fewest doctors per 10,000 first: "
                     + "; ".join(f"{nm(q)} ({q.get('supply_per_10k')} per 10,000, {fmt(q.get('ma_members'))} members, emergency visits {fmt(q.get('er') or 0)} per 1,000)" for q in mm[:6]) + ".")
        if len(mm) > 1:
            B.append("The same counties, most Medicare Advantage members first: " + "; ".join(
                f"{nm(q)} ({fmt(q.get('ma_members'))} members, {q.get('supply_per_10k')} doctors per 10,000)" for q in sorted(mm, key=lambda q: -(q.get('ma_members') or 0))[:8]) + ".")
        ml = sorted((q for q in C if len(q["calc"].get("_lists", [])) >= 3 and (q.get("population") or 0) >= 10000),
                    key=lambda q: (-len(q["calc"]["_lists"]), -(q.get("population") or 0)))[:5]
        if ml:
            B.append("Counties of 10,000+ residents in the worst quarter of the state on the most need measures: " + "; ".join(
                f"{nm(q)} ({len(q['calc']['_lists'])} of {len(NEED)}: {', '.join(MEASURES[k][0] for k in q['calc']['_lists'][:4])}{' and more' if len(q['calc']['_lists']) > 4 else ''})" for q in ml) + ".")
        # insurers in the state on stars and thin pools
        ins = {}
        for q in C:
            thin = q.get("net_min") and (q.get("active_pcps") or 0) < 2 * q["net_min"]
            for r in q.get("stars") or []:
                a = ins.setdefault(r[0], {"rated": 0, "low": 0, "half": 0, "usd": 0, "cty": [], "weak": {}, "thin": [], "lo_sup": 0, "lo_awv": 0, "hi_er": 0, "erx": [], "sh": []})
                a["rated"] += r[1]; a["low"] += r[3]; a["half"] += r[4]; a["usd"] += r[6]
                if q["calc"].get("doctors_short_of_state_rate", 0) > 0:
                    a["lo_sup"] += r[1]; a["sh"].append([nm(q), r[1], q["calc"]["doctors_short_of_state_rate"]])
                if q["calc"].get("wellness_visits_a_year_below_state_rate", 0) > 0:
                    a["lo_awv"] += r[1]
                if q["calc"].get("emergency_visits_a_year_above_state_rate", 0) > 0:
                    a["hi_er"] += r[1]; a["erx"].append([nm(q), r[1], q["calc"]["emergency_visits_a_year_above_state_rate"]])
                if r[3]:
                    a["cty"].append([nm(q), r[3], r[6]])
                for k in r[5]:
                    a["weak"][k] = a["weak"].get(k, 0) + r[1]
                    v = (r[7] if len(r) > 7 else {}).get(k)
                    if v is not None:
                        w = a.setdefault("wr", {}).setdefault(k, [0.0, 0]); w[0] += v * r[1]; w[1] += r[1]
                if thin:
                    a["thin"].append([nm(q), r[1], q.get("active_pcps") or 0, q["net_min"], bool(q.get("hpsa"))])
        M = summ["incentives"]["measures"]
        pre_ins = {}
        for name, a in ins.items():
            pre_ins[name] = {
                "rated_members": a["rated"], "members_in_plans_under_4_stars": a["low"], "of_which_at_3_5_stars": a["half"],
                "ceiling_on_extra_payment_at_4_stars_dollars_a_year": a["usd"],
                "counties_with_most_members_under_4_stars": [f"{c}: {fmt(n)} members (ceiling {money(u)})" for c, n, u in sorted(a["cty"], key=lambda x: -x[1])[:6]],
                "primary_care_measures_at_2_stars_or_fewer_by_members_affected": [f"{mnote(M, k, (lambda w: w[0] / w[1] if w and w[1] else None)(a.get('wr', {}).get(k)))}; weight {M[k]['weight']}; {fmt(n)} members" for k, n in sorted(a["weak"].items(), key=lambda kv: ({"visit": 0, "starts": 1, "survey": 2}.get(M[kv[0]].get("how"), 3), -kv[1]))[:5]],
                "counties_where_it_has_members_and_doctors_are_under_twice_medicares_minimum": [
                    f"{c}: {fmt(n)} members; {d} doctor{'' if d == 1 else 's'} against a minimum of {m}{'; shortage area, so nurse practitioners can count' if hp else ''}" for c, n, d, m, hp in sorted(a["thin"], key=lambda x: -x[1])[:6]],
                "share_of_its_members_living_in_counties_below_the_state_doctor_rate_percent": round(100 * a["lo_sup"] / a["rated"]) if a["rated"] else None,
                "share_in_counties_below_the_state_wellness_visit_rate_percent": round(100 * a["lo_awv"] / a["rated"]) if a["rated"] else None,
                "share_in_counties_above_the_state_emergency_visit_rate_percent": round(100 * a["hi_er"] / a["rated"]) if a["rated"] else None,
                "its_largest_counties_that_are_short_of_doctors": [f"{c}: {fmt(n)} members; county {fmt(x)} doctors short of the state rate" for c, n, x in sorted(a["sh"], key=lambda x: -x[1])[:4]],
                "its_largest_counties_with_emergency_visits_above_the_state_rate": [f"{c}: {fmt(n)} members; county about {fmt(x)} emergency visits a year above the state rate (all traditional-Medicare patients, not this insurer's)" for c, n, x in sorted(a["erx"], key=lambda x: -x[1])[:4]],
                "note": "Counted over the counties where it is among the eight largest insurers. The dollar figure is a ceiling; ratings belong to whole contracts. Which providers it has contracted is not public.",
            }
        if sig.get("m_rated"):
            lows = sorted(ins.items(), key=lambda kv: -kv[1]["low"])[:4]
            B.append(f"{fmt(sig.get('m_low') or 0)} of {fmt(sig['m_rated'])} rated Medicare Advantage members ({R.get('pct_low')}%{rk_s('pct_low')}) are in plans under 4 stars for 2027; "
                     f"ceiling on the extra payment at 4 stars {money(sig.get('bonus_gap') or 0)} a year. Most such members: "
                     + "; ".join(f"{n} {fmt(a['low'])}" for n, a in lows if a["low"]) + ".")
        below = [q for q in C if q.get("net_min") and (q.get("active_pcps") or 0) < q["net_min"]]
        thin = sorted((q for q in C if q.get("net_min") and (q.get("active_pcps") or 0) < 2 * q["net_min"]), key=lambda q: -(q.get("ma_members") or 0))
        if thin:
            B.append(f"{len(below)} counties have fewer primary-care doctors than the minimum Medicare requires each plan to contract and {len(thin)} have under twice it; "
                     "largest by Medicare Advantage members: " + "; ".join(f"{nm(q)} ({q.get('active_pcps') or 0} doctor{'' if q.get('active_pcps') == 1 else 's'}, minimum {q['net_min']}, {fmt(q.get('ma_members') or 0)} members)" for q in thin[:4]) + ".")
        fpa = (S.get(st) or {}).get("fpa")
        B.append(f"Nurse practitioners billed {R.get('np24')}% of Medicare primary-care visits (all states {NR.get('np24')}%). "
                 + (f"{sn} lets nurse practitioners practise without a doctor agreement." if fpa else f"{sn} is not on the full-practice-authority list: {((S.get(st) or {}).get('np_note') or 'check the state rule before planning an independent clinic').rstrip('.')}."))
        if R.get("p65_growth") is not None:
            g = top(lambda q: q.get("p65_added"), 3)
            B.append(f"Residents 65+ grew {R['p65_growth']}% from 2020 to 2025{rk_s('p65_growth')}; most added: " + "; ".join(f"{nm(q)} (+{fmt(q['p65_added'])})" for q in g) + ".")
        s["pre"] = {"brief": B, "ins": pre_ins}

    # --- patterns across all counties ---
    QL = ["lowest quarter", "second quarter", "third quarter", "highest quarter"]
    fpa, non = [q for q in allc if q["_fpa"]], [q for q in allc if not q["_fpa"]]

    def side(rows, label):
        pop = sum(q.get("population") or 0 for q in rows) or 1
        return {"group": label, "counties": len(rows), "residents": pop,
                "primary_care_doctors_per_10k": round(1e4 * sum(q.get("active_pcps") or 0 for q in rows) / pop, 1),
                "nurse_practitioners_billing_primary_care_per_10k": round(1e4 * sum(q.get("np_n") or 0 for q in rows) / pop, 1),
                "nurse_practitioner_share_of_primary_care_visits_percent": wavg(rows, "np24"),
                "wellness_visits_per_100_traditional_medicare": wavg(rows, "awv24"),
                "emergency_visits_per_1000_traditional_medicare": wavg(rows, "er"),
                "percent_of_visits_billed_at_hospital_facility_rates": wavg(rows, "fac24")}

    net = [q for q in allc if q.get("net_min")]
    below = [q for q in net if (q.get("active_pcps") or 0) < q["net_min"]]
    thin = [q for q in net if (q.get("active_pcps") or 0) < 2 * q["net_min"]]
    thin_np = [q for q in thin if q.get("hpsa")]
    hp_all = [q for q in allc if q.get("hpsa") == "whole county"]
    hp_none = [q for q in allc if not q.get("hpsa")]
    tot = lambda rows, k: sum(q.get(k) or 0 for q in rows)
    top = lambda rows, k, n=10: [{"county": f"{q['NAME']}, {q['_st']}", "value": q[k]} for q in sorted((q for q in rows if n0(q.get(k)) is not None), key=lambda q: -q[k])[:n]]
    summ["insights"] = {
        "note": "Resident-weighted averages over US counties, grouped into four equal-population groups. These are associations in public data, "
                "not proof of cause: thin-supply counties are also poorer and more rural. Wellness and emergency figures cover traditional Medicare only.",
        "by_primary_care_doctor_supply": groups(allc, "supply_per_10k", QL),
        "by_nurse_practitioner_share_of_visits": groups(allc, "np24", QL),
        "by_share_uninsured": groups(allc, "cov_none", QL),
        "full_practice_authority_states_vs_others": [side(fpa, "states where nurse practitioners practise without a doctor agreement"),
                                                    side(non, "other states")],
        "federal_shortage_area_whole_county_vs_none": [side(hp_all, "whole county is a primary-care shortage area"), side(hp_none, "no shortage area designated")],
        "network_rule": {
            "counties_with_a_rule": len(net),
            "counties_with_fewer_doctors_than_the_minimum": len(below), "their_residents": tot(below, "population"), "their_medicare_advantage_members": tot(below, "ma_members"),
            "counties_with_under_twice_the_minimum": len(thin), "their_residents_": tot(thin, "population"), "their_medicare_advantage_members_": tot(thin, "ma_members"),
            "of_those_in_a_shortage_area_where_nurse_practitioners_can_count": len(thin_np),
            "medicare_advantage_members_in_those": tot(thin_np, "ma_members"),
            "counties_where_medicare_lengthened_the_primary_care_distance_limit": sum(1 for q in net if q.get("net_custom")),
            "largest_thin_counties_by_medicare_advantage_members": [
                {"county": f"{q['NAME']}, {q['_st']}", "doctors": q.get("active_pcps"), "minimum": q["net_min"], "medicare_advantage_members": q.get("ma_members") or 0,
                 "shortage_area": q.get("hpsa") or "none"} for q in sorted(thin, key=lambda q: -(q.get("ma_members") or 0))[:12]],
        },
        "stars": {
            "members_in_plans_under_4_stars": tot(allc, "m_low"), "of_rated_members": tot(allc, "m_rated"), "of_which_at_3_5_stars": tot(allc, "m_half"),
            "ceiling_on_extra_payment_at_4_stars_dollars_a_year": tot(allc, "bonus_gap"),
            "counties_with_most_members_under_4_stars": top(allc, "m_low"),
            "insurers": summ["incentives"].get("insurers") or [], "measures_weakest_first": summ["incentives"].get("measures_national") or [],
        },
        "largest": {
            "wellness_visits_a_year_below_state_rate": top([dict(q, v=q["calc"].get("wellness_visits_a_year_below_state_rate")) for q in allc], "v"),
            "emergency_visits_a_year_above_state_rate": top([dict(q, v=q["calc"].get("emergency_visits_a_year_above_state_rate")) for q in allc], "v"),
            "doctors_short_of_state_rate": top([dict(q, v=q["calc"].get("doctors_short_of_state_rate")) for q in allc], "v"),
            "uninsured_under_65": top([dict(q, v=(q["calc"].get("residents_by_who_pays") or {}).get("uninsured_under_65")) for q in allc], "v"),
            "medicaid_under_65": top([dict(q, v=(q["calc"].get("residents_by_who_pays") or {}).get("medicaid_under_65")) for q in allc], "v"),
        },
        "measures": {k: {"name": v[0], "more_need_or_cost_when": {"hi": "higher", "lo": "lower", "": "neither"}[v[2]]} for k, v in MEASURES.items()},
    }
    # Stored compactly: rk is a flat list in the order of insights.rk_order, three numbers a measure
    # (rank in state, counties ranked in state, share of US counties with a lower value; zeros = no value).
    # calc uses the short keys listed in insights.calc_keys.
    order = list(MEASURES)
    summ["insights"]["rk_order"] = order
    summ["insights"]["calc_keys"] = {v: k for k, v in SHORT.items()}
    (WEB / "summary.json").write_text(json.dumps(summ, separators=(",", ":")))
    for f, s in data.items():
        for c in s["counties"]:
            q = c["properties"]
            for k in ("_st", "_R", "_fpa", "_sn", "per_min"):
                q.pop(k, None)
            rk = q.get("rk") or {}
            q["rk"] = [x for k in order for x in (rk.get(k) or [0, 0, 0])]
            cc = q.get("calc") or {}
            if "residents_by_who_pays" in cc:
                cc["residents_by_who_pays"] = list(cc["residents_by_who_pays"].values())
            cc["in_the_tenth_of_us_counties_with_most_need_or_cost_on"] = [order.index(k) for k in cc.pop("_out", [])]
            cc["in_worst_quarter_of_its_state_on"] = [order.index(k) for k in cc.pop("_lists", [])]
            q["calc"] = {SHORT.get(k, k.lstrip("_")): v for k, v in cc.items()}
        f.write_text(json.dumps(s, separators=(",", ":")))
    ins = summ["insights"]
    print(f"[step12] {len(allc):,} counties ranked and briefed; {ins['network_rule']['counties_with_fewer_doctors_than_the_minimum']} below Medicare's minimum, "
          f"{ins['network_rule']['counties_with_under_twice_the_minimum']} under twice it")
    for g in ins["by_primary_care_doctor_supply"]:
        print("   supply", g["group"], g["range"], "| ER", g["emergency_visits_per_1000_traditional_medicare"], "| wellness", g["wellness_visits_per_100_traditional_medicare"],
              "| NP share", g["nurse_practitioner_share_of_primary_care_visits_percent"])
    for g in ins["by_nurse_practitioner_share_of_visits"]:
        print("   np", g["group"], g["range"], "| ER", g["emergency_visits_per_1000_traditional_medicare"], "| wellness", g["wellness_visits_per_100_traditional_medicare"],
              "| docs", g["primary_care_doctors_per_10k"])
    for g in ins["full_practice_authority_states_vs_others"]:
        print("   ", g)


if __name__ == "__main__":
    main()
