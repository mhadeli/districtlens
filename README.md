# DistrictLens

Teacher pay, rent, school staffing and funding for all 156 county and city school systems in Virginia, Maryland and DC, built from public federal data.

"Counties" here includes Virginia's independent cities, the town school systems of Colonial Beach and West Point, and DC.

![Dashboard comparing teacher pay with local rent by county](docs/dashboard.png)

## What the data says

**Where can a teacher least afford to live in the county they serve?**
Stafford County, VA: median rent takes 31% of estimated teacher pay there, ahead of Spotsylvania (29%), Poquoson (28%) and Loudoun (28%). Rent takes 22% of pay in the typical DC metro county and 15% elsewhere. Pay does not keep up with rent: each extra $1,000 of yearly rent comes with about $2,200 more pay, when holding rent at 25% of pay would take $4,000.

**Do schools with the greatest need get the most support?**
Not for counselors: the typical higher-poverty county has 287 students per counselor and the typical lower-poverty county has 284. Overall, 117 of 156 counties report more than the 250 students per counselor that the American School Counselor Association advises, and reaching 250 would take about 1,300 more counselors, 155 of them in Baltimore City. In 36 priority counties, child poverty and students per counselor are both above the median; Radford City (569 students per counselor) and Baltimore City (543) are the highest. Money follows need in Maryland, where 10 points more child poverty goes with about $2,700 more per pupil, but barely in Virginia, at about $300.

![Dashboard comparing school resources with need by county](docs/dashboard-needs.png)

**How much less do teachers earn than comparable college graduates?**
Teachers earn 34% less a week in Virginia, 31% less in DC and 21% less in Maryland, against 24% less nationally, after accounting for age, sex, race, degree and year. Union contracts cover 29% of teachers in Virginia, 74% in DC and 80% in Maryland. Even a Virginia teacher paid more than three in four colleagues ($1,633 a week) earns less than the middle earner among other college graduates ($2,123). Three places cannot show whether bargaining rights cause the difference.

| | Pay gap | 95% interval | Teachers surveyed | Bargaining law |
|---|--:|--:|--:|---|
| Virginia | −34% | −38% to −30% | 218 | Local opt-in since May 2021 |
| DC | −31% | −39% to −22% | 80 | Permitted |
| Maryland | −21% | −27% to −15% | 136 | Required |
| United States | −24% | −24% to −23% | 9,884 | Varies by state |

For comparison, the Economic Policy Institute puts the national gap at [about 25% in 2025](https://www.epi.org/publication/the-teacher-pay-penalty-remained-high-in-2025-teachers-and-students-nationwide-are-still-paying-the-price-of-decades-of-neglect/). A 2026 bill to extend bargaining rights across Virginia [was vetoed](https://natlawreview.com/article/virginia-governor-vetoes-public-sector-collective-bargaining-rights-bill), so local opt-in still applies.

![Dashboard comparing teacher pay with other college graduates](docs/dashboard-pay.png)

## The dashboard

`tableau/districtlens.twbx` has three tabs, one per question above. Every headline, chart sentence and tile is a Tableau calculation, so it changes with the filters, the selected county and the two target sliders (rent as a share of pay, and students per counselor).

## Run it

You need [uv](https://docs.astral.sh/uv/), and Tableau to open the dashboard.

```bash
uv run src/ingest_and_clean.py   # download the data and build the three marts
uv run src/qa_checks.py          # check them; writes data/marts/qa_summary.txt
uv run src/build_workbook.py     # write tableau/districtlens.twbx
```

The first run streams about 7 GB of monthly survey files for the pay gap and leaves 1.2 GB on disk. Finished files are kept, so if it stops, run it again. To rebuild only the county data, add `--no-cps` to the first command.

To make a one-page brief for a county, look up its `leaid` in `data/marts/mart_district_pay_rent.csv`:

```bash
cd reports
uv run quarto render district_brief.qmd -P leaid:5103660 --to typst --output 5103660.pdf
```

The PDF goes to `reports/output/`. For a web page, use `--to html --output 5103660.html`.

## How it fits together

```mermaid
flowchart LR
    A[NCES: school system list, staff,<br/>finance, locale] --> P[mart_district_pay_rent<br/>1 row per county]
    B[Census ACS: rent,<br/>income, poverty] --> P
    C[Civil Rights Data Collection:<br/>counselors, nurses, suspensions] --> N[mart_district_needs<br/>1 row per county]
    P --> N
    D[Current Population Survey:<br/>earnings, union coverage] --> S[mart_state_cps<br/>1 row per state and group]
    P --> T[Tableau workbook]
    N --> T
    S --> T
    P --> Q[County brief]
```

| Path | What it does |
|---|---|
| `src/ingest_and_clean.py` | Downloads everything, then runs `sql/` and `pay_gap.py` |
| `sql/` | School system list, then the two county marts (DuckDB) |
| `src/pay_gap.py` | The pay gap regression |
| `src/qa_checks.py` | Fails if a mart breaks a rule; lists suspicious values |
| `src/build_workbook.py` | Generates the Tableau workbook |
| `data/reference/served_places.csv` | Three Virginia places whose schools are run by a neighbor |
| [docs/plan.md](docs/plan.md) | Metric definitions and design decisions |

## Years covered

| Source | Period |
|---|---|
| School finance (F-33), Common Core of Data, EDGE, Civil Rights Data Collection | School year 2023-24 |
| Census ACS 5-Year | 2020-2024 |
| Current Population Survey | December 2021 to November 2026 (October 2025 was not collected) |

## Read before citing

- **Estimated pay is not a salary.** It is all instructional pay, including aides and substitutes, divided by the number of teachers. It runs above average teacher pay and far above starting pay. In Virginia, a version using teacher salaries alone ranks counties almost identically (rank correlation 0.97).
- **Rent covers all renters and unit sizes**, not what a teacher pays. Pay is before tax and assumes one earner.
- **Five counties are not rated on affordability.** Colonial Beach's rent estimate is too uncertain. York County, Winchester, Mecklenburg and Buena Vista reported teacher counts that two other federal counts contradict.
- **21 counties have conflicting counselor counts** between two federal sources. They are never listed as priorities, and they are left out of the 287 and 284 comparison and the 1,300 counselors needed. The 117 includes 11 of them.
- **Zero nurses may not mean no nurses.** Schools report only their own staff, and some county health departments employ school nurses. Baltimore City and Frederick County, MD both report zero.
- **Four Maryland counties are left out of the spending comparison.** Calvert, Garrett, Kent and Queen Anne's reported spending per pupil 43% to 145% higher than the year before. Spending is not adjusted for local costs.
- **DC means DC Public Schools only.** Charter schools are excluded because Census publishes a single rent figure for all of DC.
- **The pay gap covers weekly pay, not benefits.** It uses full-time workers aged 25 to 64 with at least a bachelor's degree. DC rests on 80 teachers.
- **Chronic absenteeism is missing** because the 2023-24 Civil Rights Data Collection no longer includes it.

The full list of flagged counties is in [data/marts/qa_summary.txt](data/marts/qa_summary.txt).
