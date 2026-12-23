"""
Run the full national Primary Care Supply Cliff pipeline end to end.

    python pipeline/run_all.py

Source files (Care Compare ~900 MB, Part B ~500 MB x2) download on first
run via the CMS catalog (latest vintage) and are cached under data/raw/,
so re-runs are cheap. Steps:

  1. step1_carecompare  -> vulnerable pins + active-PCP supply per ZIP
  2. step2_partb        -> 2-year Medicare volume decay (latest 2 years)
  3. step3_geocode      -> vulnerable practice-address lat/lon
  4. fetch_boundaries   -> national state + county outlines
  5. fetch_signals + step6_signals -> absorbed/closed practices, facility billing,
                          D-SNP, wellness visits, ER visits, urgent care
  6. step7_employers    -> jobs, under-65 cover by county and ZIP, employer plans, workplace clinics
     step8_medicaid     -> Medicaid managed-care plans and the counties each serves
  7. step4_build        -> per-state files, county need, talking points, targets
  8. build_map          -> web/index.html
"""
from __future__ import annotations
import time
import step1_carecompare
import step2_partb
import step3_geocode
import step5_payers
import fetch_boundaries
import fetch_signals
import step6_signals
import step7_employers
import step8_medicaid
import step10_access
import step11_incentives
import step4_build
import build_map
import step9_national
import step12_insights
import step13_health_centres
import step14_medicaid_county
import step15_insurer_contacts
import step16_payment
import step17_local
import step18_corner


def main() -> None:
    t0 = time.time()
    for name, mod in [
        ("step1 carecompare", step1_carecompare),
        ("step2 partb", step2_partb),
        ("step3 geocode", step3_geocode),
        ("step5 payers (MA enrollment)", step5_payers),
        ("fetch boundaries", fetch_boundaries),
        ("fetch signal inputs", fetch_signals),
        ("step6 market signals", step6_signals),
        ("step7 employers and under-65 cover", step7_employers),
        ("step8 Medicaid plans", step8_medicaid),
        ("step10 closures, shortage areas, growth, 2027 plans", step10_access),
        ("step11 network rules, payment rates, star ratings", step11_incentives),
        ("step13 health centre sites by ZIP", step13_health_centres),
        ("step16 what a visit pays: Medicare fee schedule, Medicaid fee index", step16_payment),
        ("step17 local health estimates and clinicians by ZIP", step17_local),
        ("step18 Corner sites from its website, checked against Medicare's directory", step18_corner),
        ("step4 build", step4_build),
        ("step14 Medicaid plan members by county, where a state publishes them", step14_medicaid_county),
        ("step15 insurer contacts from the CMS contract directory", step15_insurer_contacts),
        ("step12 rankings, gaps and briefs worked out once", step12_insights),
        ("step9 whole-USA file", step9_national),
        ("build map", build_map),
    ]:
        print(f"\n{'='*60}\n[run] {name}\n{'='*60}")
        mod.main()
    print(f"\n[run] done in {time.time()-t0:.0f}s. Serve web/ and open index.html.")


if __name__ == "__main__":
    main()
