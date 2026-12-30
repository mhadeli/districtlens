-- One row per regular school district (LEA_TYPE 1) in VA, MD and DC.
-- Drops charter LEAs, regional programs and state-operated agencies.
CREATE TABLE district_crosswalk AS
WITH directory AS (
    SELECT LEAID AS leaid, LEA_NAME AS district_name, ST AS state_abbr
    FROM read_csv('data/raw/ccd_lea_029_2324_w_1a_073124/*.csv', all_varchar = true)
    WHERE FIPST IN ('51', '24', '11') AND LEA_TYPE = '1'
),
geocode AS (  -- pipe-delimited, no header row; positions from the file's xlsx twin
    SELECT
        column00 AS leaid,
        column12 AS cbsa,
        CASE left(column21, 1)
            WHEN '1' THEN 'City' WHEN '2' THEN 'Suburb'
            WHEN '3' THEN 'Town' WHEN '4' THEN 'Rural'
        END AS locale_group
    FROM read_csv('data/raw/EDGE_GEOCODE_PUBLICLEA_2324/*/*.TXT',
                  delim = '|', header = false, all_varchar = true)
)
SELECT d.*, g.locale_group, coalesce(g.cbsa = '47900', false) AS is_dc_metro
FROM directory d
LEFT JOIN geocode g USING (leaid);

-- Census area -> district that runs its schools. Three Virginia places have their own Census
-- polygon but no schools of their own; without this, Williamsburg-James City County would get
-- the rent of Williamsburg city alone.
CREATE TABLE census_areas AS
SELECT leaid AS geo_leaid, leaid FROM district_crosswalk
UNION ALL
SELECT geo_leaid, leaid FROM read_csv('data/reference/served_places.csv', all_varchar = true);
