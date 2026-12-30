# DistrictLens: Educator Pay, Staffing & Affordability in Virginia, Maryland & DC

A reproducible analytics project built on public federal data. It answers four business questions that an educator union's research, bargaining and organizing teams ask, for every county or city school system in **Virginia, Maryland and the District of Columbia**.

> **Status:** all three phases are built. Publishing the workbook to Tableau Public is the only step left. Findings and run instructions are in the [README](../README.md).

---

## 1. Business Questions

Each dashboard tab answers one question for one audience. A chart that does not help answer its question is cut.

| # | Business question | Who asks it | Decision it supports | Phase |
|---|---|---|---|---|
| **Q1** | Where in VA/MD/DC can a teacher least afford to live in the county they serve? | Local bargaining teams | Which locals have the strongest affordability case for a raise or housing stipend | 1 |
| **Q2** | Do counties with more child poverty get more or less money per pupil? | State affiliates, lobbyists | Where to argue for funding-formula changes | 1 (bonus) |
| **Q3** | Which counties have the thinnest student support staffing relative to student need? | Organizers, grant writers | Where to target staffing campaigns and grant applications | 2 |
| **Q4** | How much less do teachers earn than comparable college graduates in VA, MD and DC, and how does that sit against each state's bargaining law? | Policymakers, executives | State-level pay and bargaining-rights messaging | 3 |

Q2 needs no new data: per-pupil spending and child poverty are already pulled for Q1.

**Out of scope**

- **Starting salary.** No consistent federal source. Q1 uses a spending-based pay proxy and says so.
- **Change over time.** Single latest year only. Overlapping ACS 5-Year periods make year-to-year comparison weak.
- **DC charter LEAs** (about 60). ACS publishes rent for DC as one geography, so every charter would carry the same rent figure. DC is represented by DCPS only.
- **Support staff pay.** No public county-level source.
- **Causal claims about unions.** Three jurisdictions cannot identify a union effect. Q4 is descriptive only.

---

## 2. Geography & Year

| Jurisdiction | State FIPS | School systems | Notes |
|---|---|---|---|
| Virginia | `51` | 131 school divisions | County and independent-city divisions; only Colonial Beach fails the rent reliability flag |
| Maryland | `24` | 24 | 23 counties + Baltimore City |
| District of Columbia | `11` | 1 (DCPS, `LEAID 1100030`) | Both a county and a "state", so it has no in-state peers |

- **Size:** 156 counties.
- **County filter:** CCD `LEA_TYPE = 1` (regular local school district). Drops charters, regional programs and state-operated agencies.
- **DC metro flag:** `is_dc_metro = (CBSA = '47900')`, the Washington-Arlington-Alexandria metro area.
- **Comparison baselines:** every KPI compares the selected county to the **3-jurisdiction regional median** and to its **own-state median** (hidden for DC).

- **Shared counties:** three Virginia places have their schools run by a neighbor, but Census reports them separately. `data/reference/served_places.csv` merges them: James City County into Williamsburg-James City, Fairfax City into Fairfax County, Emporia into Greensville.

**Year alignment** (every county source covers the same school year):

| Source | Year used |
|---|---|
| F-33 finance | FY2024 = school year 2023-24 (latest released) |
| CCD, EDGE, CRDC | School year 2023-24 |
| ACS 5-Year, boundary files | 2020-2024, 2024 vintage |
| CPS (Tab 3) | December 2021 to November 2026, 59 months; October 2025 was not collected |

County money stays in nominal dollars. CPS earnings are converted to late-2026 dollars.

---

## 3. Data Sources

| Source | Publisher | Grain | Fields needed | Used for |
|---|---|---|---|---|
| **CCD** LEA directory (`ccd_lea_029_*`) | NCES | County | `LEAID`, `LEA_NAME`, `ST`, `FIPST`, `LEA_TYPE` | Q1–Q3 county list |
| **CCD** LEA membership (`ccd_lea_052_*`) | NCES | County | Total student count (county total row only) | Q1–Q3 |
| **CCD** LEA staff (`ccd_lea_059_*`) | NCES | County | Teacher FTE (`STAFF = 'Teachers'` row); counselor FTE as a cross-check | Q1, Q3 |
| **EDGE** LEA geocodes (`EDGE_GEOCODE_PUBLICLEA_*`) | NCES | County | `LOCALE`, `CBSA`, `CNTY` | Locale group, metro flag |
| **F-33** school district finance (`sdf*`) | NCES / Census | County | `Z33` (instructional salaries & wages), `TCURELSC` (total current spending), `V33` (fall membership); `Z35`-`Z38` (teacher salaries only) as a cross-check | Q1, Q2 |
| **ACS 5-Year** table-based summary files | Census | County | `B25064` (median gross rent + MOE), `B19013` (median household income), `B17020` (poverty by age), `B25003` (household counts, used as weights) | Q1, Q2, Q3 |
| **Cartographic boundary files**, unified school districts (`cb_*_{51,24,11}_unsd_500k`) | Census | County polygon | `GEOID` (equals `LEAID`), geometry | Maps on Tabs 1 and 2 |
| **CRDC** school files | Dept. of Education | School | Enrollment, teacher, counselor and nurse FTE, out-of-school suspension counts | Q3 |
| **CPS** basic monthly microdata (outgoing rotation groups) | Census / BLS | Person | `PTERNWA` (weekly earnings), `PWORWGT` (weight), `PTIO1OCD` (occupation), `PEEDUCA`, `PEIO1COW`, `PEERNLAB`, `PEERNCOV`, `GESTFIPS`, `PRTAGE`, `PESEX`, `PTDTRACE`, `PEHSPNON`, `PRFTLF` | Q4 |
| **CPI-U** | BLS | Month | `CUUR0000SA0` | Q4 |
| **Prior year** CCD staff and F-33 (2022-23) | NCES | County | Teacher FTE, spending per pupil | Data-quality flags only |

**Source rules**

- **Join key:** `LEAID`, a 7-character zero-padded string, never an integer. The last 7 characters of the ACS `GEO_ID` equal the `LEAID`, so no name matching is needed.
- **Missing codes:** F-33 and CRDC use negative values (`-1`, `-2`, `-9`); ACS uses large negatives (`-666666666`). Convert all to null before any math.
- **Locale groups:** `LOCALE` 11–13 City, 21–23 Suburb, 31–33 Town, 41–43 Rural.
- **Boundaries:** use the simplified cartographic boundary files, not full TIGER/Line, because they clip to the shoreline (matters for the Chesapeake Bay) and load faster. Use the same vintage as the ACS data.
- **No API key:** the Census API now requires one, so ACS comes from the open summary files, which hold the same tables.
- **CRDC school key:** 12-character `LEAID + SCHID`.
- **Chronic absenteeism is not available.** The 2023-24 CRDC no longer collects it, and the Education Department's replacement site blocks scripted downloads.
- **CPS:** pool the latest 5 years, since one year has too few DC teachers. Convert earnings to latest-year dollars with CPI-U.

---

## 4. Tech Stack

| Layer | Tool | Why |
|---|---|---|
| Environment | **uv** (Python 3.12) | One lockfile; `uv run` installs what is needed |
| Ingestion | `requests`, `pandas` | Scripted downloads |
| Storage | CSV files in `data/raw/` and `data/marts/` | Small data (156 rows per county mart) |
| Transformation | SQL on **DuckDB** | Queries raw CSVs directly, no database server |
| Data quality | Python `assert` checks in `src/qa_checks.py` | Fails loudly; writes a summary log |
| Statistics (Q4) | `statsmodels` weighted least squares | Survey-weighted regression |
| Dashboard | **Tableau** workbook built by `src/build_workbook.py` | Three tabs with maps and plots; `tableauhyperapi` writes the marts and county shapes into one extract, so the workbook is rebuilt by a script instead of by hand |
| Orchestration | None: run the scripts in order | One yearly run of a handful of scripts |
| Reporting | **Quarto** (parameterized, HTML/PDF) | One brief per county from one command |
| Version control | Git + GitHub | Code and docs only; raw data gitignored |

**Not used: dbt and Dagster.** The whole pipeline is three SQL files and one Python model producing three small tables, refreshed once a year when the federal files are released. There is nothing to schedule and no dependency graph worth managing. Revisit if the project grows to all 50 states, multiple years, or a scheduled refresh.

```text
districtlens/
├── README.md
├── data/
│   ├── raw/                   # Untouched downloads (gitignored)
│   ├── reference/             # served_places.csv
│   └── marts/                 # Clean outputs for Tableau and the brief
├── sql/
│   ├── 01_district_crosswalk.sql
│   ├── 02_mart_district_pay_rent.sql
│   └── 03_mart_district_needs.sql
├── src/
│   ├── ingest_and_clean.py    # Downloads, then runs sql/ and pay_gap.py
│   ├── pay_gap.py             # Q4: builds mart_state_cps
│   ├── qa_checks.py
│   └── build_workbook.py      # Writes the Tableau workbook
├── reports/
│   └── district_brief.qmd
└── tableau/
    └── districtlens.twbx
```

---

## 5. Metrics (KPIs)

### Q1 — Affordability

| KPI | Formula | Reading |
|---|---|---|
| **Pay proxy** | `Z33 / teacher_fte` | Est. instructional salary spend per teacher FTE; runs higher than true average salary |
| **Annual median rent** | `B25064 × 12` | All renters, all unit sizes |
| **Rent-to-pay %** (headline) | `annual_rent / pay_proxy` | Share of pay taken by median rent |
| **Affordability tier** | `≤ 30%` Affordable; `30–40%` Strained; `> 40%` Unaffordable | Based on the HUD 30% rent-burden standard. Only one county passes 30%, so the map uses five bands (under 15% to over 30%) instead |
| **Rent reliability** | `cv_rent = (moe_rent / 1.645) / median_rent`; unreliable if `> 0.30` or missing | Shown grey, never ranked |
| **Teacher count check** | Suspect if more than 25% off **both** the CRDC count and the prior year | Shown grey, never ranked |

### Q2 — Funding equity

| KPI | Formula | Reading |
|---|---|---|
| **Spend per pupil** (headline) | `TCURELSC / V33` | Current spending only, excludes capital |
| **Child poverty %** | From ACS `B17020` counts | Under-18 poverty rate |
| **Spending-poverty slope** | Trend line of spend per pupil on child poverty, **per state** | Positive = more money where need is higher. Leaves out counties whose spending changed more than 25% in a year, and DC (one point) |

### Q3 — Staffing vs. need

| KPI | Formula | Benchmark |
|---|---|---|
| **Students per counselor** (headline) | `sum(enrollment) / sum(counselor_fte)` | 250 (ASCA recommendation) |
| **Students per nurse** | `sum(enrollment) / sum(nurse_fte)` | One nurse per school (NASN position) |
| **Pupil-teacher ratio** | `enrollment / teacher_fte` | State and locale median |
| **Suspension rate** | `sum(students_suspended) / sum(enrollment)` | State and locale median |
| **Priority county** | Child poverty and students per counselor both above the regional median | Skipped where CRDC and CCD counselor counts differ by more than 25% |

Always sum numerators and denominators across schools, then divide. Never average school percentages.

### Q4 — Pay penalty

| KPI | Formula | Reading |
|---|---|---|
| **Adjusted pay gap %** (headline) | Teacher coefficient from `log(weekly earnings) ~ teacher + age + age² + sex + race/ethnicity + education + year`, weighted by `PWORWGT`, errors clustered by household | Shown with 95% confidence interval for VA, MD, DC, US |
| **Teacher union coverage %** | Weighted share of teachers who are members or covered | Context |
| **Bargaining law status** | Fixed label: MD required; DC permitted; VA banned until 2021, now local opt-in | Context, not an estimate |

Suppress any cell with fewer than 50 unweighted teacher observations.

---

## 6. Workflow

Three separate marts, one per data grain. County, school and person records are never joined into one table.

| Mart | Grain | Key | Answers |
|---|---|---|---|
| `mart_district_pay_rent` | 1 row per county | `leaid` | Q1, Q2 |
| `mart_district_needs` | 1 row per county (rolled up from schools) | `leaid` | Q3 |
| `mart_state_cps` | 1 row per state × group | `state_fips`, `group` | Q4 |

### Step 1 — Ingest (`src/ingest_and_clean.py`)

- [x] Download the CCD, EDGE, F-33, ACS, CRDC and CPS files.
- [x] Download the school-district boundary files (VA, MD, DC), plus Virginia's elementary file for Lexington City, which is K-8.
- [x] Save untouched copies in `data/raw/` with the year in the file name.

### Step 2 — Clean

- [x] Filter to FIPS `51`, `24`, `11` and `LEA_TYPE = 1`.
- [x] Cast `LEAID` to a 7-character string; convert all missing codes to null.
- [x] Keep only the county-total membership row and the `Teachers` staff row.

### Step 3 — Transform (`sql/`)

- [x] `01_district_crosswalk.sql`: one row per `leaid` with name, state, locale group, metro flag.
- [x] `02_mart_district_pay_rent.sql`: one CTE per source, each already 1 row per `leaid`, left-joined onto the crosswalk; then compute the Q1 and Q2 KPIs.
- [x] `03_mart_district_needs.sql`: CRDC schools summed to counties, then the Q3 KPIs.
- [x] `src/pay_gap.py`: the Q4 regression and `mart_state_cps`.
- [x] Write all three marts to `data/marts/`.

### Step 4 — Validate (`src/qa_checks.py`)

- [x] Zero duplicate `leaid`; every `leaid` is 7 characters.
- [x] Exactly 131 VA, 24 MD and 1 DC.
- [x] Flag values outside plausible ranges: rent $500–$3,500; pay proxy $40k–$130k; pupil-teacher ratio 8–25; spend per pupil $8k–$35k.
- [x] List every county missing from ACS or contradicted by a second source.
- [x] Every mart `leaid` has a boundary polygon, and every polygon has a mart row; list the exceptions.
- [x] Write `data/marts/qa_summary.txt` (matched, unmatched, low-reliability counts).

### Step 5 — Visualize (`src/build_workbook.py`)

Three dashboards, each answering one question with a live headline, tiles and charts.

- **Live text:** every sentence containing a figure is a Tableau calculation. Shared filters are context filters, so the sentences follow the filters, the selected county and the target sliders. Fixed text only describes method.
- **Tiles:** the selected county against the median of all counties and of its state, over a strip with one tick per county.

| Dashboard | Chart | Insight it gives |
|---|---|---|
| Pay vs. Local Rent (Q1) | Map by rent share | Where rent takes the most |
| | Rent vs. pay scatter with median lines | Whether pay keeps up with rent |
| | Floating bars from current to needed pay, with a target slider | The raise that would bring rent down to the target |
| | Dots by type of place, DC metro highlighted | Which kinds of places are squeezed |
| School Resources and Needs (Q2, Q3) | Map with a choice of measure | Where each measure is high or low |
| | Child poverty vs. students per counselor | Whether counselors go where need is highest |
| | Counselors to hire, with a target slider | Size of the shortage and where it sits |
| | Child poverty vs. spending, one trend per state | Whether money follows need |
| | Scorecard of priority counties against peers | What each priority county lacks most |
| Pay Penalty and Bargaining (Q4) | 100 squares per place | Cents earned per dollar paid to comparable graduates |
| | Middle half of weekly pay, teachers and other graduates | How far the two pay ranges overlap |
| | Union coverage vs. pay | Whether pay is closer where coverage is higher |

- **Clicking** a county or place in any chart selects it everywhere on that dashboard.

### Step 6 — Report (`reports/district_brief.qmd`)

- Parameter `leaid`; one command renders a one-page "County Snapshot" from the mart.
- Three generated talking points:
  1. "Median rent in {county} is ${annual_rent} a year, {rent_to_pay_pct}% of estimated teacher pay ({tier})."
  2. "That ranks {rank} of {n} among {state} {locale_group} counties; the regional median is {regional_pct}%."
  3. "{county} spends ${spend_per_pupil} per pupil, {above/below} the {state} median of ${state_median}, with child poverty at {child_poverty_pct}%."
- If rent or the teacher count is unreliable, print a warning in place of point 1. If spending changed more than 25% in a year, say so in place of point 3.
- Test on one MD county, one small VA division, and DCPS.

### Step 7 — Document (`README.md`)

Business questions, 3-mart diagram, year-alignment result, caveats, reproduction steps, and the answer to each finished question in three sentences.

### Required footnotes (dashboard and brief)

1. **Pay proxy is not a salary.** It divides all instructional pay (teachers, aides, substitutes) by teacher FTE, so it runs higher than true average teacher salary and far above starting salary.
2. **Rent covers all renters and unit sizes** in the county, not what a teacher pays. Pay is pre-tax and assumes one earner.
3. **ACS 5-Year, not 1-Year,** because 1-Year data only covers areas with 65,000+ people.
4. **Margins of error:** counties with unreliable figures are shown grey and can be hidden.
5. **DC = DCPS only;** charter LEAs excluded.

---

## 7. Phases

| Phase | Delivers | Questions | Workflow steps | Est. effort | Status |
|---|---|---|---|---|---|
| **1** | `mart_district_pay_rent`, Tab 1, county brief, README | Q1, Q2 | Steps 1–7 above | 6–7 hrs | Built; not yet on Tableau Public |
| **2** | `mart_district_needs`, Tab 2 `School Resources & Needs` | Q3 | Repeat steps 1–5 with CRDC | 4 hrs | Built |
| **3** | `mart_state_cps`, Tab 3 `Pay Penalty & Bargaining Context` | Q4 | Repeat steps 1–5 with CPS | 5 hrs | Built |

**Phase 1 is done when** QA passes, Tab 1 is published, three briefs render, and the README answers Q1 in three sentences.

**Phase 2 specifics**

- QA: CRDC rolled-up enrollment within 10% of CCD enrollment per county; list exceptions.
- Counties with zero counselor or nurse FTE show "None reported", not a divide-by-zero.

**Phase 3 specifics**

- Sample: ages 25–64, bachelor's degree or higher, full-time wage and salary workers.
- Teachers: public-sector K–12 teaching occupations (`OCC` 2300–2330, 2018 scheme). Comparison: all other college-educated workers in the same state.
