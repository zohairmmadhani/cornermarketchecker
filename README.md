# Open Territory — Retiring Solo PCP Intelligence

Finds **aging, solo primary-care physicians who are actively winding down their
practices** in **every U.S. state**, shows where their patients are about to be
left without a doctor, and hands Corner Health both a site-selection map and a
ready-made payer-negotiation argument. Pick a state and you get a one-line
read-out, three headline numbers, a county map shaded by local primary-care
supply, a payer playbook, and where Corner should expand next.

**▶ Interactive map ("Open Territory"):** published as a Claude Artifact, and
also as a single self-contained `open_territory.html` (built by
`pipeline/build_standalone.py`) you can double-click to open in any browser with
no server. Serve `web/` and open `index.html` locally, or use the artifact link.

Two commercial jobs it serves:
1. **Payer / insurer negotiations** — address-level proof of coming access
   deserts, pre-written into three concrete payer arguments.
2. **Clinic site selection** — the exact counties and ZIPs with imminent
   orphaned panels where Corner can place an NP clinic.

---

## What it found (national)

| Metric | Count |
|---|---|
| States / territories covered | **52** |
| Vulnerable solo PCPs (solo, grad yr ≤ 1986) | **7,338** |
| Actively winding down (≥20% fewer Medicare patients, or stopped) | **2,302** |
| Tier A — "act now" (winding down *and* thin local supply) | **488** |
| Medicare patients attached to winding-down practices | **~273,000** |
| Active PCPs mapped for supply context | 203,844 |
| Vulnerable PCPs in Full Practice Authority states | 2,271 |

Each state view breaks these down locally. Example (Arizona, a Corner market):
105 vulnerable solo PCPs, 27 winding down, 7 Tier A, with hotspots in Lake
Havasu City, Surprise and Peoria and a shortage in Pinal County.

---

## The three map layers (plain-English)

Every layer is a transparent signal — no black-box score.

- **Layer 1 — Vulnerable solo PCP pins.** Each pin is one solo primary-care
  physician (Family / Internal / General practice, MD/DO) who graduated med
  school in **1986 or earlier** (proxy for age ~66+). Solo retirements orphan
  1,000–1,500 patients each; system-employed retirements don't.
- **Layer 2 — 2-year patient decay (pin color).** Red = lost ≥20% of unique
  Medicare patients (or stopped billing) between the two most recent CMS years;
  green = stable.
- **Layer 3 — local PCP saturation (amber ring + hex shading).** Active PCPs
  within a 4-mile drive-time proxy, per capita. Few nearby = no buffer to catch
  displaced patients.

**Priority tier** = two visible booleans: **A** (winding down *and* thin supply),
**B** (one), **C** (neither).

## The payer-negotiation playbook (per state)

Auto-generated from each state's real numbers, built around three levers:

1. **Network-adequacy risk** — counts the winding-down solo PCPs and the ZIP
   codes where 2+ are winding down at once (each a ~12-month drive-time
   compliance gap under MA / state standards), naming the specific ZIPs.
2. **Facility-fee shield** — the Medicare patients attached to those practices
   who, if they drift to hospital-owned clinics, cost the plan 2–3× more per
   visit via facility fees; Corner NPs hold them at ~85–95% of physician rates.
3. **Auto-assignment targets** — the thinnest-supply counties where unattributed
   members and HEDIS gaps will concentrate, ripe for auto-assignment or
   co-funded outreach.

Plus an **immediate ask** and a **counties-most-in-need** ranking.

**Payer-specific mode (Method 2):** the playbook has a "Pitch tailored for"
dropdown. Pick an insurer (UnitedHealthcare, Humana, Aetna/CVS, …) and it
rewrites the talking points for that payer using CMS Medicare Advantage
enrollment — their total MA members in the state, how many live in counties
where solo PCPs are retiring, and their most-exposed counties (with that
insurer's local MA share). Built by `pipeline/step5_payers.py` and joined by
county. It's a market-level exposure estimate (which counties hold the
insurer's members), not a claim that a specific retiring doctor is in their
network — see the two-method note in the project history for the distinction.

Plus a **clinic site finder**: enter any ZIP to jump to that county, see its
stats, and get a placement read for a new NP clinic.

## Where to expand next

Among **Full Practice Authority** states (where NPs can independently own a
clinic — AANP, ~2025; the gating filter for Corner today), the tool ranks
expansion targets by the number of winding-down solo PCPs. Top of the list:
New York, New Jersey, Maryland, Massachusetts, Oklahoma, Connecticut, Colorado,
Nevada.

---

## Data — latest available, timestamped in the UI

The pipeline resolves the **newest** files from the CMS catalog on every run and
stamps each with its publication date (shown in the app's "Data sources" panel,
each with a direct download link to the authoritative file).

| Source | Used for | Vintage (current) |
|---|---|---|
| CMS **Doctors & Clinicians National Downloadable File** (Care Compare) | Layers 1 & 3: solo status, specialty, grad year, address | updated 2026-10-30 |
| CMS **Medicare Physician & Other Practitioners — by Provider** | Layer 2: unique Medicare beneficiaries per NPI (latest 2 yrs) | CY2024 (rel. 2026-05-21) vs CY2022 |
| CMS **Monthly Enrollment by Contract/Plan/State/County (CPSC)** | Payer playbook: Medicare Advantage members by insurer × county | 2026-11 |
| U.S. Census **ACS 5-yr B01003** | population denominators by ZIP | 2022 |
| U.S. Census **Gazetteer / ZCTA↔County / TIGERweb** | centroids, county roll-ups, boundaries | 2023 / 2020 |
| CMS **Doctors & Clinicians archived releases** | practices absorbed, sites no longer listed, solo doctors joining large groups | 2024-12-03, 2025-11-19 vs current |
| CMS **Medicare Physician & Other Practitioners — by Provider and Service** | facility billing share of primary-care visits; annual wellness visits | CY2022, CY2024 |
| CMS **CPSC enrollment** (special-needs plans) | dual-eligible special-needs plan (D-SNP) members by county and insurer | 2026-12 |
| CMS **Medicare Geographic Variation** (county) | ER visits per 1,000; traditional-Medicare patients (wellness-visit denominator) | 2024 |
| CMS **NPPES** provider registry | urgent-care organisations (taxonomy 261QU0200X) | 2026-12 |

**How doctors and residents are assigned to counties.** Each solo doctor is placed in the
county the Census geocoder returns for the practice street address (the ZIP code's main county
when the address is not matched). County residents are the ACS county figure. Active PCPs are
only known by ZIP code, so a ZIP code that crosses a county line is split between its counties
by where its residents live (2010 Census relationship file; land area where that has no
residents). Connecticut uses its 9 planning regions, which replaced its 8 counties in 2022.
A county showing 0 active PCPs has none listed in a ZIP code that is mostly inside it.

**Market signals** (`pipeline/step6_signals.py`; exact rules in `summary.json → methodology`):
- *Practice absorbed by a larger group* — a practice (3+ clinicians, 2+ primary care) in the
  Dec 2024 or Nov 2025 directory that is not listed now, with at least half its clinicians now
  under one other organisation, which is named. "Hospital or health-system name" is a name match
  on that organisation only, not an ownership record.
  Renames are left out: if the new organisation was no bigger than the group that moved before
  the change and shares the old name's first distinctive word (Lee Memorial → Lee Health System),
  it is treated as the same practice re-registered, not absorbed.
- *ZIP codes with no Census ZIP area* — hospital, university and PO-box ZIP codes (for example
  76508 Scott & White in Temple, 44195 Cleveland Clinic) are placed in the county and location that
  [GeoNames](https://www.geonames.org/) gives (CC BY 4.0). Without this, about 2,600 doctors were left
  out of county supply and nearby-doctor counts.
- *Primary-care visits by nurse practitioners* — share of Medicare primary-care office visits
  (99202–99215) billed by NPs, against family, internal, general and geriatric physicians, NPs and
  physician assistants, counted where the clinician practises (2022 and 2024). NPs and PAs "in
  primary care" are those who billed 50+ such visits in 2024. Physician supply per 10k leaves NPs out,
  so this shows who already delivers care and how used to NP-led care a market is.
- *Whole-state and national rates* — each state's (and the country's) overall PCPs per 10k, wellness
  visits per 100, ER visits per 1,000, facility-billing share, NP share of visits and Medicare
  Advantage share, worked out by adding up every county's counts (so large counties weigh in by size).
  The chat compares a county with these, not with the "median county".
- *Employers* (`pipeline/step7_employers.py`) — jobs and workplaces with 100+/500+ staff from Census
  County Business Patterns (2022, change since 2019); jobs per employed resident; under-65 health cover
  (through an employer, Medicaid, uninsured), median household income and limited-English households by
  county and ZIP code from the ACS 5-year 2023 tables; employer health plans with 100+ members from
  Department of Labor Form 5500 filings (2024), counted at the sponsor's address with its filed phone;
  workplace and occupational-health clinics matched by name in the national provider registry. The
  filings' funding flags do not reliably show which employers self-insure, so the site does not say.
  Each plan sponsor is labelled: a single employer, a health-care provider (a likely referral partner or
  competitor), a staffing or pooled plan, a union or multi-employer fund, or a plan several employers share
  (from the filing's plan-entity code and name patterns). Each ZIP code also carries its county, the town
  most clinicians there list, and its centre point, so the chat can rank ZIPs on screen by need.
- *Medicaid plans* (`pipeline/step8_medicaid.py`) — CMS Medicaid Managed Care Enrollment Report, 2024
  (data.medicaid.gov): every comprehensive managed-care plan and primary-care case-management programme
  with its statewide members, parent company and service area as the state wrote it, plus each state's
  Medicaid enrolment and share in managed care. A county's plans are those whose service area names it or
  the whole state; where a state wrote only region names (e.g. Texas service-delivery areas outside the
  named county, Ohio regions), the plan stays at state level. Members per county are not published
  nationally. The share of under-65s on Medicaid per county and ZIP comes from the ACS.
- *Solo doctor joined a large group* — primary-care MD/DO in a 1–2 clinician practice in Dec 2024,
  now listed only in groups of 25+ that are at least a quarter primary care (rehab and therapy
  billers, which many doctors bill through for nursing-home visits, are left out).
- *Primary-care site no longer listed* — an organisation + ZIP with 2–50 clinicians (at least half
  primary care) in Nov 2025, not listed now, not absorbed, not re-registered at the same ZIP and
  whose clinicians did not move together. Some are re-registrations, so the site says "no longer
  listed", never "closed".
- *Facility billing* — share of primary-care office visits (99202–99215) billed with the facility
  place of service, by where the clinician practises, 2022 vs 2024.
- *D-SNP members*, *wellness visits per 100 traditional-Medicare patients*, *ER visits per 1,000*
  (all visits, not only avoidable ones) and *urgent-care centres per 100k residents*.
None of these carries a price: the data holds no payment rates.


All sources are public and keyless (the Census data API now requires a key, so
the pipeline uses the keyless Summary File and relationship files instead).

---

## The app (layout and "Ask the data" chat)

- **Left list** — pick a state, then one **Rank by** choice (solo doctors
  winding down, Medicare patients with them, primary-care doctors per 10k
  residents; practices absorbed, solo doctors who joined large groups, primary-care
  sites no longer listed, facility billing share; D-SNP members, wellness visits,
  ER visits, urgent-care centres; per doctor: change in Medicare patients, other
  doctors within 4 miles, patients also on Medicaid, wellness visits; per insurer:
  members where doctors are winding down, D-SNP members). The list, the map
  colours and the legend all follow that choice.
  Clicking a row opens its record beside the list; the list folds to a ribbon.
- **Growth, closures and next year's plans** (`pipeline/step10_access.py`) — per county:
  hospitals, community health centre sites and rural health clinics open now and
  those that left Medicare since 2023 with CMS's reason code (Provider of Services
  file; "closed or merged" is one code, and the file has no patient counts);
  federal primary-care shortage areas (HRSA); residents 65+ and their growth
  2020–2025 (Census estimates); new homes permitted in 2025 (Census Building
  Permits Survey); the insurers selling Medicare Advantage plans for 2027, who is
  entering or leaving against 2026, plan star ratings, the "getting appointments
  quickly" star and plans with an enrolment cap (CMS Landscape files and 2027
  Star Ratings). Per state: Shared Savings Program doctor groups (ACOs) with the
  public contact CMS lists. One-bed pandemic-era "hospital" enrolments that ended
  in May 2023 are left out. Connecticut is not matched for 2027 plans (CMS still
  lists its old counties).
- **What moves insurers** (`pipeline/step11_incentives.py`) — per county: Medicare's network rule from the CMS
  HSD Reference File 2027 (county type, the minimum primary-care providers each plan must contract, the travel time
  and distance limit, and whether Medicare lengthened that limit); the 2027 Medicare Advantage payment rate per member
  and its rise at 4 stars; members in plans rated under 4 stars by insurer, with the primary-care quality measures they
  score lowest on and a ceiling on the bonus money; large insurers that sell in most neighbouring counties but not
  there; practices that belong to Shared Savings doctor groups; children, women 15 to 44, residents 85+ and nursing
  homes. The minimum follows the county's Medicare population, not a plan's own membership. Nurse practitioners count
  toward it only as a member's main source of primary care in a designated shortage area. Which providers a plan has
  contracted is not public, so nothing here says a plan fails the rule. The bonus figure is a ceiling.
- **Worked out once** (`pipeline/step12_insights.py`) — runs after step 4. For every county: its rank in the state and
  against all US counties on each measure, gaps against the state's own rate (doctors short, wellness visits below,
  emergency visits above, residents by who pays) and a pre-written brief in three groups (patients, insurers, opening a
  clinic). For the country: resident-weighted comparisons of counties grouped by doctor supply, nurse-practitioner
  share, uninsured share, shortage-area status and practice authority, plus the national insurer table on star
  ratings. The page shows these at once ("Full brief", "What the data shows") and the chat recalls them instead of
  recomputing. They are associations, not causes.
  It also writes a brief for every state, each insurer's statewide position on star ratings and thin doctor pools,
  and how many of ten need measures put a county in the worst quarter of its state. Chat lookups are kept under
  40,000 characters each: county lists carry the block they are sorted by, and the largest counties shorten long lists.
- **Record** — headline numbers, numbered fact cards, and an
  "Ask about this …" button that points the chat at that record.
  A county record also lists each measure against its state on one aligned row:
  the county's value, how many times the state figure it is, then what it
  measures. Red means more unmet need or higher cost than the state, green less,
  grey within 10% of the state or a measure with no good-or-bad direction.
- **Ask the data** (right-hand panel) — plain-English questions answered from
  the data loaded in the page. The model never sees the whole dataset: it calls
  small lookups that run in the browser (`search_counties`, `get_doctor`,
  `make_doctors_file`, …) and writes the answer from what they return.
  Conversations are saved in the browser only.
  Each question picks its model in the page (`chatPickModel`): quick lookups
  ("how many", "list", "who") go to Claude Haiku 5.5; questions asking why, what
  to do, comparisons, plans or the bigger picture go to Claude Sonnet 5.5. Both
  must be on the relay's `ALLOWED_MODELS` list. If the relay refuses the deeper
  model, or it declines a question, the page asks the quick model instead.
  It also reasons from the data: pros and cons, "should we open here", what-ifs.
  Three lookups support that: `get_market_patterns` (the whole dataset in one
  result, for broad questions), `calculate` (exact arithmetic; numbers and
  + - * / only) and `model_clinic_in_county` (a planning model whose five
  assumptions are labelled round defaults the person can change).
  Each question is sent with a short note of what is on screen (state, ranking,
  open record, map view), so "here" and "in view" work. State names in answers
  link to a **state card** (totals beside the national figure, every record
  ranked by the current Rank by). A microphone button uses the browser's own
  speech recognition; no audio is stored.

The chat talks to a **shared relay** (a Cloudflare Worker,
`br-demand-mapper-chat.zohairmmadhani.workers.dev`) that holds the API key and
logs questions under the label `corner-market-checker`. There is no key in this
repo or in the page, and none should ever be added. The relay only accepts
requests from the published site (`zohairmmadhani.github.io`), so the chat does
not work from `localhost` or from the offline single-file copy (where it is
hidden). `web/vendor/anthropic-sdk.js` is the official Anthropic SDK browser
bundle, loaded on the first question.

---

## How to run

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python pipeline/run_all.py          # downloads sources on first run, then caches
python -m http.server --directory web 8000   # open http://localhost:8000
```

Steps (each runnable on its own from `pipeline/`):

| Script | Output |
|---|---|
| `catalog.py` | resolves latest CMS file URLs + publication dates |
| `step1_carecompare.py` | `vulnerable_pcps.parquet`, `active_by_zip.parquet`, geocode input |
| `step2_partb.py` | `volume_decay.parquet` from the bulk national Part B CSVs |
| `step3_geocode.py` | `geocodes.parquet` (Census batch geocoder, ~90% exact) |
| `fetch_boundaries.py` | national state + county GeoJSON |
| `fetch_signals.py` | downloads and shrinks the directory archives, by-service files, NPPES and Geographic Variation into `data/raw/ext` |
| `step6_signals.py` | `signals.json`: absorbed and unlisted practices, group moves, facility billing, D-SNP, wellness and ER visits, urgent care |
| `step7_employers.py` | `employers.json`: jobs, under-65 cover by county and ZIP, employer health plans, workplace clinics |
| `step8_medicaid.py` | `medicaid.json`: Medicaid managed-care plans by state and the counties each serves |
| `step4_build.py` | per-state files, county need, talking points, targets, `summary.json` |
| `build_map.py` | `web/index.html` (inlines Leaflet CSS) — re-run after every edit to `web/app.html` |

Scope, thresholds, the FPA state list and the practice-law notes for states with an experience-based
route to independent practice (Florida, Virginia, Illinois) live in `pipeline/config.py`.

---

## Data roadblocks & how they're handled

- **CMS suppression (<11 beneficiaries)** → treated as missing, labelled
  `insufficient_medicare_data`, never zero.
- **Stopped billing Medicare** → `dropout_no_medicare`, the strongest wind-down
  signal, kept separate from a decline.
- **Dirty / PO-box addresses** → geocode the practice street address (Census
  batch), fall back to ZIP centroid; each pin records its `geo_source`.
- **Solo detection** → Care Compare's group-size never equals 1, so a sole
  proprietor is a *null org affiliation*; practices never exceeding 2 members
  count as `solo_duo`.
- **Census API key requirement** → bypassed with keyless Summary / relationship
  files.

### Known MVP limitations (verify before outreach)

- **Per-capita ratios are approximate in sparse rural areas** (ZIP-centroid
  population within a tight radius). The nearby-PCP *count* is exact; the
  `pcps_per_10k` ratio is secondary and shown as `—` where it can't be computed.
- **Active PCP supply = physicians only** (NP/PA primary care isn't separable in
  Care Compare's specialty field — a planned enrichment).
- **Grad year is an age proxy.** The **FPA state list** is from AANP ~2025 and
  changes with legislation (OK added Nov 2025) — verify before acting.
- County shortage uses a HRSA-style <2.9 PCP/10k threshold; dense urban counties
  rarely trip it even when specific ZIPs are deserts (the ZIP hotspots catch
  those).

---

## Extending it

- **Scope** is already national; `config.STATES` / `FPA_STATES` are the only
  knobs. The per-state file structure scales without UI changes.
- **Leading-indicator enrichment:** `pipeline/enrichment_adapters.py` has stable,
  off-by-default hooks for **state medical-board license expirations**, **Google
  Places** hours/closure signals, and **NPPES urgent care** locations — each
  returns an NPI-keyed frame that left-joins in `step4`.

---

## Repo layout

```
pipeline/     catalog, config, step1-4, fetch_boundaries, build_map, run_all, adapters
data/raw/     cached source pulls (gitignored; reproducible)
data/geo/     intermediate national boundaries (gitignored)
web/          app.html (source) -> index.html (built), vendor/ (leaflet, anthropic-sdk), data/
web/data/     summary.json, us_states.geojson, states/<ST>.json, export CSV
```

### Whole-USA map

`pipeline/step9_national.py` (run after step 4) writes `web/data/us.json` (every county's shape and county-level facts with its largest Medicare Advantage insurers, plus each insurer's national totals) and `web/data/us_pins.json` (every solo doctor age 66+ in all states). Together they are about 1.3 MB compressed. The page opens on **All states (whole USA)** with every doctor dot, the national doctor and insurer lists, and every county; doctor and insurer records open without leaving the whole-USA view. Clicking a county loads that state's full file with ZIP codes and employers. In the whole-USA view, rankings of rates list only counties with 10,000+ residents, because rates in very small counties swing on a handful of people.

Texas Medicaid plans named for a service delivery area (for example "Hidalgo SDA") are tied to every county in that area (`TX_SDA` in `step8_medicaid.py`); the rural service areas (MRSA West, Central and Northeast) are the counties outside them, each assigned to a region by its position on the map (an approximation of the state's map). `NP_RULE_NOTES` in `config.py` also records the supervised hours a new NP needs before independent practice in NY, MN, CT, NE, SD, VT, ME, DE and MD, and the physician arrangement Ohio and Texas require.

The chat is handed rankings worked out in code (a county's or ZIP code's rank in its state, and the state's top counties, ZIP codes and employer health plans), so it quotes ranks rather than judging them from a partial list.

**Step 13 (`step13_health_centres.py`)** lists community health centre sites by ZIP code with address and phone (HRSA site list: active, permanent, not school-based, open 20+ hours a week). The county record shows them under "Sites and shortage areas", and the chat names them for a county or ZIP. Step 12 also writes, for each county, who already provides care there, the three ZIP codes with the most residents on Medicaid or uninsured, and the largest employer plans with phone numbers; and for each insurer in a state, the share of its members living in counties below the state's doctor and wellness-visit rates.

**Step 14 (`step14_medicaid_county.py`)** adds Medicaid plan members by county where a state publishes them. Florida is covered (AHCA Medicaid Monthly Enrollment Report, members by plan and county of residence). Arizona posts county totals and plan totals separately, and no readable county-by-plan file was found for Ohio or Texas, so those states still show statewide plan totals only.
