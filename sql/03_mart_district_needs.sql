-- Q3 (support staffing vs. student need). Grain: 1 row per district, rolled up from CRDC schools.
-- Ratios are always sum(numerator) / sum(denominator); school percentages are never averaged.
CREATE TABLE mart_district_needs AS
WITH support AS (
    SELECT
        COMBOKEY AS school_id,
        LEAID AS leaid,
        -- negative values are CRDC reserve codes (missing), not staff counts
        CASE WHEN SCH_FTECOUNSELORS::DOUBLE >= 0 THEN SCH_FTECOUNSELORS::DOUBLE END AS counselor_fte,
        CASE WHEN SCH_FTESERVICES_NUR::DOUBLE >= 0 THEN SCH_FTESERVICES_NUR::DOUBLE END AS nurse_fte
    FROM read_csv('data/raw/2023-24-crdc-data/SCH/School Support.csv', all_varchar = true)
),
enrollment AS (
    SELECT
        COMBOKEY AS school_id,
        greatest(TOT_ENR_M::INT, 0) + greatest(TOT_ENR_F::INT, 0) + greatest(TOT_ENR_X::INT, 0) AS students
    FROM read_csv('data/raw/2023-24-crdc-data/SCH/Enrollment.csv', all_varchar = true)
),
suspensions AS (  -- students with 1+ out-of-school suspension: single + multiple, IDEA + non-IDEA
    SELECT
        COMBOKEY AS school_id,
        greatest(TOT_DISCWODIS_SINGOOS_M::INT, 0) + greatest(TOT_DISCWODIS_SINGOOS_F::INT, 0)
            + greatest(TOT_DISCWODIS_SINGOOS_X::INT, 0)
            + greatest(TOT_DISCWODIS_MULTOOS_M::INT, 0) + greatest(TOT_DISCWODIS_MULTOOS_F::INT, 0)
            + greatest(TOT_DISCWODIS_MULTOOS_X::INT, 0)
            + greatest(TOT_DISCWDIS_SINGOOS_IDEA_M::INT, 0) + greatest(TOT_DISCWDIS_SINGOOS_IDEA_F::INT, 0)
            + greatest(TOT_DISCWDIS_SINGOOS_IDEA_X::INT, 0)
            + greatest(TOT_DISCWDIS_MULTOOS_IDEA_M::INT, 0) + greatest(TOT_DISCWDIS_MULTOOS_IDEA_F::INT, 0)
            + greatest(TOT_DISCWDIS_MULTOOS_IDEA_X::INT, 0) AS suspended
    FROM read_csv('data/raw/2023-24-crdc-data/SCH/Suspensions.csv', all_varchar = true)
),
rollup AS (
    SELECT
        leaid,
        count(*) AS schools,
        sum(students) AS crdc_enrollment,
        sum(counselor_fte) AS counselor_fte,
        sum(nurse_fte) AS nurse_fte,
        count(*) FILTER (WHERE nurse_fte = 0) / count(nurse_fte) AS schools_without_nurse_pct,
        sum(suspended) / nullif(sum(students), 0) AS suspension_rate
    FROM support
    LEFT JOIN enrollment USING (school_id)
    LEFT JOIN suspensions USING (school_id)
    GROUP BY leaid
),
ccd_counselors AS (  -- second source, used only to flag conflicting counselor counts
    SELECT LEAID AS leaid, try_cast(STAFF_COUNT AS DOUBLE) AS ccd_counselor_fte
    FROM read_csv('data/raw/ccd_lea_059_2324_l_1a_073124/*.csv', all_varchar = true)
    WHERE STAFF = 'Guidance Counselors' AND FIPST IN ('51', '24', '11')
),
kpis AS (  -- same grain on both sides, so this join is safe
    SELECT
        d.leaid, d.district_name, d.state_abbr, d.locale_group, d.is_dc_metro, d.peer_group,
        d.enrollment, d.child_poverty_pct,
        CASE WHEN NOT d.teacher_fte_suspect THEN d.pupil_teacher_ratio END AS pupil_teacher_ratio,
        r.* EXCLUDE (leaid),
        c.ccd_counselor_fte,
        coalesce(abs(r.counselor_fte / c.ccd_counselor_fte - 1) > 0.25, true) AS counselor_data_conflict,
        r.crdc_enrollment / nullif(r.counselor_fte, 0) AS students_per_counselor,
        r.crdc_enrollment / nullif(r.nurse_fte, 0) AS students_per_nurse,
        coalesce(abs(r.crdc_enrollment / d.enrollment - 1) > 0.10, true) AS enrollment_mismatch
    FROM mart_district_pay_rent d
    LEFT JOIN rollup r USING (leaid)
    LEFT JOIN ccd_counselors c USING (leaid)
),
gaps AS (  -- how much worse than the peer median, per KPI (all four: higher = worse)
    SELECT
        k.leaid,
        g.kpi,
        g.value / median(p.value) - 1 AS gap
    FROM (UNPIVOT kpis ON students_per_counselor AS 'students per counselor',
                          students_per_nurse AS 'students per nurse',
                          pupil_teacher_ratio AS 'pupils per teacher',
                          suspension_rate AS 'suspension rate' INTO NAME kpi VALUE value) g
    JOIN kpis k USING (leaid)
    JOIN (UNPIVOT kpis ON students_per_counselor AS 'students per counselor',
                          students_per_nurse AS 'students per nurse',
                          pupil_teacher_ratio AS 'pupils per teacher',
                          suspension_rate AS 'suspension rate' INTO NAME kpi VALUE value) p
        ON p.kpi = g.kpi
        AND CASE WHEN k.state_abbr = 'DC' THEN p.is_dc_metro ELSE p.peer_group = k.peer_group END
    GROUP BY k.leaid, g.kpi, g.value
),
top_gaps AS (
    SELECT leaid,
           string_agg(kpi || ' (+' || round(gap * 100)::INT || '%)', ', ' ORDER BY gap DESC) AS largest_gaps
    FROM (SELECT *, row_number() OVER (PARTITION BY leaid ORDER BY gap DESC) AS n FROM gaps WHERE gap > 0.10)
    WHERE n <= 3
    GROUP BY leaid
),
gap_columns AS (  -- the same gaps, one column per KPI, for the dashboard scorecard
    SELECT
        leaid,
        max(gap) FILTER (WHERE kpi = 'students per counselor') AS counselor_gap,
        max(gap) FILTER (WHERE kpi = 'students per nurse') AS nurse_gap,
        max(gap) FILTER (WHERE kpi = 'pupils per teacher') AS teacher_gap,
        max(gap) FILTER (WHERE kpi = 'suspension rate') AS suspension_gap
    FROM gaps
    GROUP BY leaid
)
SELECT
    k.*,
    c.* EXCLUDE (leaid),
    -- Q3 target list: poorer AND thinner counseling than the regional median, in data both sources support
    coalesce(NOT counselor_data_conflict
         AND child_poverty_pct > median(child_poverty_pct) OVER ()
         AND students_per_counselor > median(students_per_counselor) OVER (), false) AS priority_district,
    coalesce(t.largest_gaps, 'None more than 10% worse than peers') AS largest_gaps,
    2024 AS data_year
FROM kpis k
LEFT JOIN top_gaps t USING (leaid)
LEFT JOIN gap_columns c USING (leaid);
