-- Q1 (rent vs. pay) and Q2 (spending vs. child poverty). Grain: 1 row per district.
CREATE TABLE mart_district_pay_rent AS
WITH membership AS (
    SELECT LEAID AS leaid, try_cast(STUDENT_COUNT AS INT) AS enrollment
    FROM read_csv('data/raw/ccd_lea_052_2324_l_1a_073124/*.csv', all_varchar = true)
    WHERE TOTAL_INDICATOR = 'Education Unit Total' AND FIPST IN ('51', '24', '11')
),
teachers AS (
    SELECT LEAID AS leaid, try_cast(STAFF_COUNT AS DOUBLE) AS teacher_fte
    FROM read_csv('data/raw/ccd_lea_059_2324_l_1a_073124/*.csv', all_varchar = true)
    WHERE STAFF = 'Teachers' AND FIPST IN ('51', '24', '11')
),
finance AS (  -- negative F-33 values are missing-data codes
    SELECT
        LEAID AS leaid,
        CASE WHEN Z33::BIGINT > 0 THEN Z33::BIGINT END AS instr_salaries,
        CASE WHEN TCURELSC::BIGINT > 0 THEN TCURELSC::BIGINT END AS current_spending,
        CASE WHEN V33::BIGINT > 0 THEN V33::BIGINT END AS f33_enrollment,
        CASE WHEN least(Z35::BIGINT, Z36::BIGINT, Z37::BIGINT, Z38::BIGINT) >= 0
            THEN Z35::BIGINT + Z36::BIGINT + Z37::BIGINT + Z38::BIGINT
        END AS teacher_salaries
    FROM read_csv('data/raw/sdf24_1a.txt', all_varchar = true)
),
prior_year AS (  -- FY2023 / 2022-23, used only by the plausibility flags below
    SELECT
        f.LEAID AS leaid,
        f.TCURELSC::BIGINT / nullif(f.V33::BIGINT, 0) AS prior_spend_per_pupil,
        try_cast(s.STAFF_COUNT AS DOUBLE) AS prior_teacher_fte
    FROM read_csv('data/raw/sdf23_2a/*.txt', all_varchar = true) f
    JOIN read_csv('data/raw/ccd_lea_059_2223_l_1a_083023/*.csv', all_varchar = true) s
        ON s.LEAID = f.LEAID AND s.STAFF = 'Teachers'
    WHERE f.STABBR IN ('VA', 'MD', 'DC')
),
crdc_teachers AS (  -- independent same-year count from the Civil Rights Data Collection
    SELECT LEAID AS leaid, sum(greatest(SCH_FTETEACH_TOT::DOUBLE, 0)) AS crdc_teacher_fte
    FROM read_csv('data/raw/2023-24-crdc-data/SCH/School Support.csv', all_varchar = true)
    GROUP BY 1
),
-- 970 = unified district; 950 = elementary district (only Lexington City, which is K-8).
-- Negative estimates are suppression codes. Districts covering two Census areas get a
-- household-weighted average of the two medians (an approximation) and exact poverty counts.
acs AS (
    SELECT
        a.leaid,
        CASE WHEN r.B25064_E001 > 0 THEN r.B25064_E001 END AS rent,
        CASE WHEN r.B25064_M001 >= 0 THEN r.B25064_M001 END AS rent_moe,
        CASE WHEN i.B19013_E001 > 0 THEN i.B19013_E001 END AS income,
        t.B25003_E003 AS renters,
        t.B25003_E001 AS households,
        p.B17020_E003 + p.B17020_E004 + p.B17020_E005 AS poor,      -- under 6, 6-11, 12-17
        p.B17020_E011 + p.B17020_E012 + p.B17020_E013 AS not_poor
    FROM read_csv('data/raw/acsdt5y2024-b25064.dat', delim = '|') r
    JOIN read_csv('data/raw/acsdt5y2024-b19013.dat', delim = '|') i USING (GEO_ID)
    JOIN read_csv('data/raw/acsdt5y2024-b25003.dat', delim = '|') t USING (GEO_ID)
    JOIN read_csv('data/raw/acsdt5y2024-b17020.dat', delim = '|') p USING (GEO_ID)
    JOIN census_areas a ON a.geo_leaid = right(GEO_ID, 7)
    WHERE GEO_ID SIMILAR TO '9(5|7)00000US.*'
),
community AS (
    SELECT
        leaid,
        sum(rent * renters) / sum(renters) AS median_rent_monthly,
        sqrt(sum((rent_moe * renters) ** 2)) / sum(renters) AS moe_rent,
        sum(income * households) / sum(households) AS median_hh_income,
        sum(poor) / nullif(sum(poor) + sum(not_poor), 0) AS child_poverty_pct
    FROM acs
    GROUP BY leaid
),
joined AS (
    SELECT
        x.*,
        m.enrollment,
        t.teacher_fte,
        m.enrollment / nullif(t.teacher_fte, 0) AS pupil_teacher_ratio,
        f.instr_salaries / nullif(t.teacher_fte, 0) AS pay_proxy,
        f.teacher_salaries / nullif(t.teacher_fte, 0) AS pay_proxy_teacher_only,
        f.current_spending / f.f33_enrollment AS spend_per_pupil,
        a.median_rent_monthly,
        a.moe_rent,
        a.median_rent_monthly * 12 AS annual_rent,
        a.moe_rent / 1.645 / a.median_rent_monthly AS cv_rent,
        a.median_hh_income,
        a.child_poverty_pct,
        c.crdc_teacher_fte,
        y.prior_teacher_fte,
        y.prior_spend_per_pupil
    FROM district_crosswalk x
    LEFT JOIN membership m USING (leaid)
    LEFT JOIN teachers t USING (leaid)
    LEFT JOIN finance f USING (leaid)
    LEFT JOIN community a USING (leaid)
    LEFT JOIN crdc_teachers c USING (leaid)
    LEFT JOIN prior_year y USING (leaid)
),
flagged AS (
    SELECT
        *,
        annual_rent / pay_proxy AS rent_to_pay_pct,
        coalesce(cv_rent > 0.30, true) AS rent_unreliable,
        -- A teacher count is suspect only when BOTH independent checks are off by more than 25%.
        coalesce(abs(teacher_fte / crdc_teacher_fte - 1) > 0.25
             AND abs(teacher_fte / prior_teacher_fte - 1) > 0.25, false) AS teacher_fte_suspect,
        coalesce(abs(spend_per_pupil / prior_spend_per_pupil - 1) > 0.25, false) AS spend_suspect
    FROM joined
)
SELECT
    *,
    rent_unreliable OR teacher_fte_suspect AS low_reliability,  -- excluded from Q1 ranks and medians
    CASE
        WHEN low_reliability THEN 'Not rated'
        WHEN rent_to_pay_pct <= 0.30 THEN 'Affordable'
        WHEN rent_to_pay_pct <= 0.40 THEN 'Strained'
        ELSE 'Unaffordable'
    END AS affordability_tier,
    -- Peers: same state and locale group. DC has no in-state peers, so it uses the DC metro.
    CASE WHEN state_abbr = 'DC' THEN 'DC metro' ELSE state_abbr || ' ' || locale_group END AS peer_group,
    2024 AS data_year
FROM flagged;
