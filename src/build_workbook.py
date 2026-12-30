"""Build tableau/districtlens.twbx (3 dashboards + a Hyper extract) from the marts.

    uv run src/build_workbook.py

The workbook is generated so it always matches the data; edits made in Tableau are
overwritten on the next run, so save hand-edited copies under another name.
"""

import uuid
import zipfile
from html import escape
from pathlib import Path

import duckdb
import pandas as pd
from tableauhyperapi import (
    Connection, CreateMode, HyperProcess, Inserter, Nullability, SqlType, TableDefinition,
    TableName, Telemetry,
)

ROOT = Path(__file__).resolve().parents[1]
MARTS = ROOT / "data" / "marts"
OUT = ROOT / "tableau" / "districtlens.twbx"
HYPER = ROOT / "tableau" / "districtlens.hyper"  # deleted once zipped into the twbx

INK, MUTED, GRID, FLAGGED = "#191919", "#666666", "#e6e6e6", "#d0d0d0"
BLUE, ORANGE, AQUA, PALE = "#257de0", "#f47230", "#00b894", "#b6d5f8"
BANDS = {  # rent as a share of pay; one blue ramp, light to dark
    "Under 15%": "#cce3fd", "15-20%": "#84b9f3", "20-25%": "#338ced",
    "25-30%": "#1b64be", "Over 30%": "#0e3d7e", "Not rated": FLAGGED,
}
STATE_COLORS = {"VA": BLUE, "MD": ORANGE, "DC": AQUA}
COUNTY, PLACE = "[Parameters].[Selected County]", "[Parameters].[Selected Place]"
RENT_TARGET, COUNSELOR_TARGET = "[Parameters].[Target Rent Share]", "[Parameters].[Target Counselor Load]"
MAP_KPIS = {
    "Students per counselor": "spc_checked", "Students per nurse": "spn", "Pupils per teacher": "ptr",
    "Suspension rate (%)": "suspension_100", "Child poverty (%)": "poverty_100",
}
GAPS = {"counselor_gap": "Counselors", "nurse_gap": "Nurses", "teacher_gap": "Teachers", "suspension_gap": "Suspensions"}


# ---------------------------------------------------------------- data

def load_counties() -> pd.DataFrame:
    """One row per county or city school system. Numbers only: every sentence is a Tableau calculation."""
    pay = pd.read_csv(MARTS / "mart_district_pay_rent.csv", dtype={"leaid": str})
    needs = pd.read_csv(MARTS / "mart_district_needs.csv", dtype={"leaid": str})
    d = pay.merge(needs[["leaid", *needs.columns.difference(pay.columns)]], on="leaid", validate="1:1")

    d["label"] = d["district_name"].str.replace(r"\s*Public Schools$", "", regex=True) + ", " + d["state_abbr"]
    d.loc[d["state_abbr"] == "DC", "label"] = "District of Columbia"
    assert d["label"].is_unique

    d["band"] = pd.cut(d["rent_to_pay_pct"], [0, 0.15, 0.20, 0.25, 0.30, 9], labels=list(BANDS)[:5]).astype(str)
    d.loc[d["low_reliability"], "band"] = "Not rated"
    d["dc_metro"] = d["is_dc_metro"].map({True: "DC metro", False: "Elsewhere"})
    d["quality_note"] = ""
    d.loc[d["rent_unreliable"], "quality_note"] = "Not rated: rent margin of error is too large"
    d.loc[d["teacher_fte_suspect"], "quality_note"] = "Not rated: reported teacher count is contradicted by two other sources"
    d["need_group"] = d["priority_district"].map({True: "Priority", False: "Other"})
    d.loc[d["counselor_data_conflict"], "need_group"] = "Sources conflict"

    # Values the QA flags contradict are blanked, so no chart, median or sentence can use them.
    d["pay"] = d["pay_proxy"].mask(d["teacher_fte_suspect"])
    d["rent"] = d["annual_rent"].mask(d["rent_unreliable"])
    d["ratio"] = d["rent_to_pay_pct"].mask(d["low_reliability"])
    d["ptr"] = d["pupil_teacher_ratio"].mask(d["teacher_fte_suspect"])
    d["spend"] = d["spend_per_pupil"].mask(d["spend_suspect"])
    d["spc"], d["spn"] = d["students_per_counselor"], d["students_per_nurse"]
    d["spc_checked"] = d["spc"].mask(d["counselor_data_conflict"])
    d["suspension_100"] = d["suspension_rate"] * 100
    d["poverty_100"] = d["child_poverty_pct"] * 100

    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    served = pd.read_csv(ROOT / "data" / "reference" / "served_places.csv", dtype=str)
    parts = pd.concat(
        con.execute("SELECT GEOID AS leaid, ST_AsText(geom) AS wkt FROM ST_Read(?)", [str(p)]).df()
        for p in sorted((ROOT / "data" / "raw").glob("cb_2024_*/*.shp"))
    )
    parts["leaid"] = parts["leaid"].replace(dict(zip(served["geo_leaid"], served["leaid"])))
    # Shapefile outer rings run clockwise and Hyper expects the opposite, hence ST_Reverse.
    # Only merged areas are unioned, because a union would also reset the ring direction.
    shapes = con.execute("""
        SELECT leaid, ST_AsText(CASE WHEN count(*) = 1 THEN ST_Reverse(any_value(ST_GeomFromText(wkt)))
                                     ELSE ST_Union_Agg(ST_GeomFromText(wkt)) END) AS wkt
        FROM parts GROUP BY leaid""").df()
    return d.merge(shapes, on="leaid", validate="1:1")[[*COUNTY_COLUMNS, "wkt"]]


def load_states() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Pay by place and group, plus 100 "cents" per place for the dollar chart."""
    s = pd.read_csv(MARTS / "mart_state_cps.csv").rename(columns={
        "p25_weekly_earnings": "p25", "median_weekly_earnings": "median", "p75_weekly_earnings": "p75",
        "union_coverage_pct": "coverage", "bargaining_law": "law", "n_unweighted": "n"})
    s["place"] = s["state_abbr"].map(
        {"VA": "Virginia", "MD": "Maryland", "DC": "District of Columbia", "US": "United States"})
    gaps = s.dropna(subset="adjusted_gap_pct").set_index("place")
    for col, source in (("gap", "adjusted_gap_pct"), ("gap_low", "gap_ci_low"), ("gap_high", "gap_ci_high"),
                        ("teacher_coverage", "coverage")):
        s[col] = s["place"].map(gaps[source])
    cents = s[s["group"] == "Teachers"][["place", "law", "gap", "gap_low", "gap_high"]].merge(
        pd.DataFrame({"cent": range(1, 101)}), how="cross")
    cents["cent_id"] = cents["cent"].map("{:03d}".format)  # text, so Tableau keeps one mark per cent
    cents["across"], cents["up"] = (cents["cent"] - 1) % 10, (cents["cent"] - 1) // 10
    return s[list(PAY_COLUMNS)], cents[list(CENT_COLUMNS)]


# name -> (caption, Tableau type, number format)
USD, NUM, PCT = 'c"$"#,##0', "n#,##0", "p0%"
COUNTY_COLUMNS = {
    "label": ("County", "string", ""), "state_abbr": ("State", "string", ""),
    "locale_group": ("Type of place", "string", ""), "dc_metro": ("Area", "string", ""),
    "band": ("Rent as a share of pay", "string", ""), "need_group": ("Need and staffing", "string", ""),
    "quality_note": ("Data note", "string", ""), "largest_gaps": ("Largest gaps vs. peers", "string", ""),
    "enrollment": ("Students enrolled", "real", NUM), "crdc_enrollment": ("Students (CRDC)", "real", NUM),
    "median_rent_monthly": ("Median monthly rent", "real", USD), "rent": ("Median rent per year", "real", USD),
    "pay": ("Estimated pay per teacher", "real", USD), "ratio": ("Rent as a share of teacher pay", "real", PCT),
    "spend": ("Spending per pupil", "real", USD), "child_poverty_pct": ("Child poverty rate", "real", PCT),
    "spc": ("Students per counselor", "real", NUM), "spc_checked": ("Students per counselor (sources agree)", "real", NUM),
    "spn": ("Students per nurse", "real", NUM), "ptr": ("Pupils per teacher", "real", "n#,##0.0"),
    "suspension_rate": ("Suspension rate", "real", "p0.0%"), "suspension_100": ("Suspension rate (%)", "real", "n#,##0.0"),
    "poverty_100": ("Child poverty (%)", "real", "n#,##0.0"), "counselor_fte": ("Counselors", "real", NUM),
    **{k: (f"{v} vs. peers", "real", "*+0%;-0%;0%") for k, v in GAPS.items()},
}
PAY_COLUMNS = {
    "place": ("Place", "string", ""), "group": ("Group", "string", ""), "law": ("Bargaining law", "string", ""),
    "gap": ("Adjusted weekly pay gap", "real", PCT), "gap_low": ("Gap, low", "real", PCT), "gap_high": ("Gap, high", "real", PCT),
    "teacher_coverage": ("Teachers covered by a union contract", "real", PCT),
    "p25": ("Weekly pay, 25th percentile", "real", USD), "median": ("Median weekly pay", "real", USD),
    "p75": ("Weekly pay, 75th percentile", "real", USD), "n": ("People surveyed", "real", NUM),
}
CENT_COLUMNS = {
    "place": ("Place", "string", ""), "law": ("Bargaining law", "string", ""), "cent_id": ("Cent number", "string", ""), "cent": ("Cent", "real", NUM), "across": ("Across", "real", NUM), "up": ("Up", "real", NUM),
    "gap": ("Adjusted weekly pay gap", "real", PCT), "gap_low": ("Gap, low", "real", PCT), "gap_high": ("Gap, high", "real", PCT),
}


def write_hyper(tables: dict[str, tuple[pd.DataFrame, dict]]) -> None:
    kinds = {"string": SqlType.text(), "real": SqlType.double()}
    with HyperProcess(Telemetry.DO_NOT_SEND_USAGE_DATA_TO_TABLEAU,
                      parameters={"log_config": ""}) as hyper:
        with Connection(hyper.endpoint, str(HYPER), CreateMode.CREATE_AND_REPLACE) as con:
            con.catalog.create_schema("Extract")
            for name, (df, columns) in tables.items():
                table = TableDefinition(TableName("Extract", name), [
                    TableDefinition.Column(c, kinds[t], Nullability.NULLABLE) for c, (_, t, _) in columns.items()])
                source, mapping = list(table.columns), [c.name.unescaped for c in table.columns]
                if "wkt" in df:
                    table.add_column("geometry", SqlType.tabgeography(), Nullability.NULLABLE)
                    source.append(TableDefinition.Column("wkt", SqlType.text(), Nullability.NULLABLE))
                    mapping.append(Inserter.ColumnMapping("geometry", 'CAST("wkt" AS TABLEAU.TABGEOGRAPHY)'))
                con.catalog.create_table(table)
                rows = df.astype(object).where(df.notna(), None).values.tolist()
                floats = [i for i, c in enumerate(df.columns) if columns.get(c, ("", "", ""))[1] == "real"]
                for r in rows:
                    for i in floats:
                        r[i] = None if r[i] is None else float(r[i])
                with Inserter(con, table, mapping, inserter_definition=source) as ins:
                    ins.add_rows(rows)
                    ins.execute()


# ---------------------------------------------------------------- live text (Tableau formulas)
# Everything below returns a Tableau formula. { FIXED : ... } reads all rows left by the dashboard
# filters, because those are context filters, so each sentence follows filters and parameters.

def total(aggregate: str) -> str:
    return "{ FIXED : " + aggregate + " }"


def num(x: str) -> str:
    """Whole number with a thousands separator (Tableau's STR has none). Good to 999,999."""
    r = f"INT(ROUND({x}, 0))"
    return f'(IF {r} >= 1000 THEN STR(INT({r} / 1000)) + "," + RIGHT("00" + STR({r} % 1000), 3) ELSE STR({r}) END)'


def usd(x: str) -> str:
    return f'("$" + {num(x)})'


def one_decimal(x: str) -> str:
    tenths = f"INT(ROUND({x} * 10, 0))"  # STR(16.0) would print "16"
    return f'(STR(INT({tenths} / 10)) + "." + STR({tenths} % 10))'


def pct(x: str, digits: int = 0) -> str:
    return f'({one_decimal(f"{x} * 100")} + "%")' if digits else f'(STR(INT(ROUND({x} * 100, 0))) + "%")'


def ranked(col: str, n: int, where: str = "TRUE") -> tuple[str, str]:
    """(value, county) of the nth highest county."""
    value = total(f"MAX(IF {where} THEN [{col}] END)")
    for _ in range(n - 1):
        value = total(f"MAX(IF {where} AND [{col}] < {value} THEN [{col}] END)")
    return value, total(f"MAX(IF {where} AND [{col}] = {value} THEN [label] END)")


def slope(x: str, y: str, where: str = "TRUE") -> str:
    """Least-squares change in y per unit of x; null with fewer than 10 counties."""
    both = f"{where} AND NOT ISNULL([{x}]) AND NOT ISNULL([{y}])"
    xs, ys = f"IF {both} THEN [{x}] END", f"IF {both} THEN [{y}] END"
    return (f"(IF {total(f'COUNT({xs})')} >= 10 THEN {total(f'COVARP({xs}, {ys})')} / {total(f'VARP({xs})')} END)")


def selected(col: str) -> str:
    return total(f"MAX(IF [label] = {COUNTY} THEN [{col}] END)")


def signed_usd(x: str) -> str:
    return f'(IF {x} < 0 THEN "-" ELSE "+" END + {usd(f"ABS({x})")})'


def rent_text() -> dict[str, str]:
    (v1, n1), (v2, n2), (v3, n3) = (ranked("ratio", i) for i in (1, 2, 3))
    rated, over = total("COUNT([ratio])"), total(f"SUM(IF [ratio] > {RENT_TARGET} THEN 1 ELSE 0 END)")
    metro, elsewhere = (total(f"MEDIAN(IF [dc_metro] {op} 'DC metro' THEN [ratio] END)") for op in ("=", "<>"))
    pay_per_rent = f"({slope('rent', 'pay')} * 1000)"
    over_metro = total(f"SUM(IF [ratio] > {RENT_TARGET} AND [dc_metro] = 'DC metro' THEN 1 ELSE 0 END)")
    metro_rated = total("COUNT(IF [dc_metro] = 'DC metro' THEN [ratio] END)")
    top_raise, top_name = ranked("shortfall", 1)
    raise_share = f"({top_raise} / {total(f'MAX(IF [shortfall] = {top_raise} THEN [pay] END)')})"
    return {
        "rent_headline": (
            f'IFNULL("Median rent takes the largest share of estimated teacher pay in " + {n1} + " (" + {pct(v1)} + ")"'
            f' + IFNULL(", " + {n2} + " (" + {pct(v2)} + ")", "") + IFNULL(" and " + {n3} + " (" + {pct(v3)} + ")", "") + "."'
            f' + IIF({rated} = 1, "", CHAR(10) + "The typical share across " + {num(rated)} + " rated counties is " + {pct(total("MEDIAN([ratio])"))}'
            f' + IFNULL(". In the DC metro: " + {pct(metro)}, "") + IFNULL(". Elsewhere: " + {pct(elsewhere)}, "") + "."),'
            ' "No rated counties match these filters.")'),
        "rent_map_note": (
            f'IF ISNULL({selected("ratio")}) THEN {COUNTY} + " is not rated, or is hidden by the filters."'
            f' ELSE {COUNTY} + " ranks " + {num(total(f"SUM(IF [ratio] > {selected('ratio')} THEN 1 ELSE 0 END)") + " + 1")}'
            f' + " of " + {num(rated)} + " rated counties, where 1 is the least affordable." END'),
        "rent_pay_note": (
            f'IF ISNULL({pay_per_rent}) THEN "Too few counties match these filters to show a pattern."'
            f' ELSEIF {pay_per_rent} >= 1000 / {RENT_TARGET} THEN "Pay keeps up with rent here: each extra $1,000 of yearly rent comes with " + {usd(pay_per_rent)} + " more pay."'
            f' ELSE "Pay does not keep up. Each extra $1,000 of yearly rent comes with " + {signed_usd(pay_per_rent)} + " in pay; holding rent at "'
            f' + {pct(RENT_TARGET)} + " of pay would take +" + {usd(f"1000 / {RENT_TARGET}")} + "." END'),
        "raise_note": (
            f'IF {rated} = 0 THEN "No rated counties match these filters."'
            f' ELSEIF {over} = 0 THEN "Rent stays under " + {pct(RENT_TARGET)} + " of pay in every county shown. Move the slider lower to test a tighter target."'
            f' ELSE "Rent tops " + {pct(RENT_TARGET)} + " of pay in " + {num(over)} + IIF({over} = 1, " county. ", " counties. ")'
            f' + {top_name} + " needs the largest raise: " + {usd(top_raise)} + " per teacher (" + {pct(raise_share)} + ")." END'),
        "place_note": (
            f'IF {over} = 0 THEN "No county shown is above the " + {pct(RENT_TARGET)} + " target."'
            f' ELSE STR({over_metro}) + " of the " + STR({over}) + IIF({over} = 1, " county", " counties") + " above the " + {pct(RENT_TARGET)}'
            f' + " target " + IIF({over_metro} = 1, "is", "are") + " in the DC metro, which has " + STR({metro_rated}) + " of the " + STR({rated}) + " rated counties." END'),
    }


def need_text() -> dict[str, str]:
    over = total(f"SUM(IF [spc] > {COUNSELOR_TARGET} THEN 1 ELSE 0 END)")
    priority = total("SUM(IF [need_group] = 'Priority' THEN 1 ELSE 0 END)")
    (v1, n1), (v2, n2) = (ranked("spc", i, "[need_group] = 'Priority'") for i in (1, 2))
    (top_kpi, top_county), low_kpi = ranked("map_kpi", 1), total("MIN([map_kpi])")
    low_county = total(f"MAX(IF [map_kpi] = {low_kpi} THEN [label] END)")
    kpi = lambda v: f"(IF {v} >= 100 THEN {num(v)} ELSE {one_decimal(v)} END)"
    mid = total("MEDIAN([child_poverty_pct])")
    poorer, richer = (total(f"MEDIAN(IF [child_poverty_pct] {op} {mid} THEN [spc_checked] END)") for op in (">", "<="))
    (most, most_name), hires = ranked("hire", 1), total("SUM([hire])")
    staffed = total("SUM(IF NOT ISNULL([spc_checked]) THEN [counselor_fte] END)")
    behind = lambda col: "STR(" + total(f"SUM(IF [need_group] = 'Priority' AND [{col}] > 0.1 THEN 1 ELSE 0 END)") + ")"
    dc = lambda col: total(f"MAX(IF [state_abbr] = 'DC' THEN [{col}] END)")
    per_10_points = {s: f"({slope('child_poverty_pct', 'spend', f'[state_abbr] = {chr(39)}{s}{chr(39)}')} / 10)" for s in ("MD", "VA")}
    md, va = (f'({signed_usd(per_10_points[s])} + " per pupil in {name}")' for s, name in (("MD", "Maryland"), ("VA", "Virginia")))
    return {
        "need_headline": (
            f'{num(over)} + " of " + {num(total("COUNT([spc])"))} + " counties exceed the target of " + {num(COUNSELOR_TARGET)} + " students per counselor."'
            f' + CHAR(10) + IF {priority} = 0 THEN "No priority counties match these filters."'
            f' ELSEIF {priority} = 1 THEN "The only priority county shown is " + {n1} + " (" + {num(v1)} + ")."'
            f' ELSE "Highest of " + {num(priority)} + " priority counties: " + {n1} + " (" + {num(v1)} + ")" + IFNULL(" and " + {n2} + " (" + {num(v2)} + ")", "") + "." END'),
        "need_map_note": (
            f'IFNULL("Highest: " + {top_county} + " (" + {kpi(top_kpi)} + "). Lowest: " + {low_county} + " (" + {kpi(low_kpi)} + ").",'
            ' "No usable data for these filters.")'),
        "need_poverty_note": (
            f'IFNULL(IF {poorer} >= 0.95 * {richer} THEN "Counselors do not follow need. " ELSE "Counselor loads are lighter where need is higher. " END'
            f' + "The typical higher-poverty county has " + {num(poorer)} + " students per counselor, lower-poverty counties " + {num(richer)} + ".",'
            ' "Too few counties match these filters to compare.")'),
        "hire_note": (
            f'IFNULL("Reaching " + {num(COUNSELOR_TARGET)} + " would take " + {num(hires)} + " more counselors, " + {pct(f"{hires} / {staffed}")}'
            f' + " above current staff. " + {most_name} + " needs the most (" + {num(most)} + ").",'
            f' "Every county shown already meets the target of " + {num(COUNSELOR_TARGET)} + ".")'),
        "spend_note": (
            f'IF ISNULL({md}) AND ISNULL({va}) THEN "Too few counties match these filters to show a pattern."'
            f' ELSE "Each 10 points more child poverty comes with " + IFNULL({md}, "")'
            f' + IIF(ISNULL({md}) OR ISNULL({va}), "", " and ") + IFNULL({va}, "") + "."'
            f' + IFNULL(" DC spends " + {usd(dc("spend"))} + ".", "") END'),
        "score_note": (
            f'IF {priority} = 0 THEN "No priority counties match these filters. The selected county is always shown."'
            f' ELSE "Priority counties more than 10% worse than their peers: " + {behind("nurse_gap")} + " on nurses, " + {behind("suspension_gap")}'
            f' + " on suspensions, " + {behind("teacher_gap")} + " on teachers, out of " + STR({priority}) + "." END'),
    }


def pay_text() -> dict[str, str]:
    at = lambda col, group="Teachers": total(f"MAX(IF [place] = {PLACE} AND [group] = '{group}' THEN [{col}] END)")
    cents = lambda gap: f"STR(INT(ROUND((1 + {gap}) * 100, 0)))"
    us_gap = total("MAX(IF [place] = 'United States' THEN [gap] END)")
    the = f'(IIF({PLACE} = "United States" OR {PLACE} = "District of Columbia", "the ", "") + {PLACE})'
    big, small = total("MIN([gap])"), total("MAX([gap])")
    most, least = total("MAX([teacher_coverage])"), total("MIN([teacher_coverage])")
    where = lambda col, v, get="place": total(f"MAX(IF [{col}] = {v} THEN [{get}] END)")
    p75, other = at("p75"), at("median", "Other college graduates")
    return {
        "pay_headline": (
            f'"In " + {the} + ", public school teachers earn " + {cents(at("gap"))} + " cents for every dollar earned by comparable college graduates."'
            f' + CHAR(10) + "That " + {pct(f"-{at('gap')}")} + " weekly gap remains after accounting for age, sex, race, degree and year."'
            f' + IIF({PLACE} = "United States", "", " The national gap is " + {pct(f"-{us_gap}")} + ".")'),
        "cents_note": (
            f'"The gap is widest in " + {where("gap", big)} + " (" + {pct(f"-{big}")} + ") and narrowest in " + {where("gap", small)} + " (" + {pct(f"-{small}")} + ")."'),
        "spread_note": (
            f'"In " + {the} + ", a teacher paid more than three in four colleagues earns " + {usd(p75)} + " a week, " + {usd(f"ABS({p75} - {other})")}'
            f' + IIF({p75} < {other}, " less", " more") + " than the middle earner among other graduates (" + {usd(other)} + ")."'),
        "coverage_note": (
            f'"Coverage is highest in " + {where("teacher_coverage", most)} + " (" + {pct(most)} + "), where teachers earn " + {cents(where("teacher_coverage", most, "gap"))}'
            f' + " cents on the dollar, and lowest in " + {where("teacher_coverage", least)} + " (" + {pct(least)} + "), where they earn " + {cents(where("teacher_coverage", least, "gap"))} + "."'),
        "cents_value": f'{cents(at("gap"))} + " cents"',
        "cents_context": f'"95% range: " + {cents(at("gap_low"))} + " to " + {cents(at("gap_high"))} + " cents"',
        "weekly_value": usd(at("median")),
        "weekly_context": f'"Other college graduates: " + {usd(other)}',
        "coverage_value": pct(at("teacher_coverage")),
        "coverage_context": f'"National: " + {pct(total("MAX(IF [place] = " + chr(39) + "United States" + chr(39) + " THEN [teacher_coverage] END)"))}',
        "law_value": at("law"),
        "law_context": f'"Estimates rest on " + {num(at("n"))} + " teachers surveyed"',
    }


def tile_text() -> dict[str, str]:
    """Value and baselines for each county tile; the tile sheets keep only the selected county's row."""
    out = {}
    for col, fmt, missing in (
        ("ratio", lambda x: pct(x, 1), "Not rated"), ("pay", usd, "Not rated"), ("rent", usd, "Not rated"),
        ("enrollment", num, "Not rated"), ("spc", num, "Not rated"), ("spn", num, "None reported"),
        ("ptr", one_decimal, "Not rated"), ("suspension_rate", lambda x: pct(x, 1), "Not rated"),
    ):
        out[f"{col}_value"] = f'IF ISNULL([{col}]) THEN "{missing}" ELSE {fmt(f"[{col}]")} END'
        out[f"{col}_context"] = (
            f'"Median of all " + {fmt(total(f"MEDIAN([{col}])"))}'
            f' + IIF([state_abbr] = "DC", "", "  |  " + [state_abbr] + " median " + {fmt("{ FIXED [state_abbr] : MEDIAN([" + col + "]) }")})')
    return out


# ---------------------------------------------------------------- workbook XML

def uid(name: str) -> str:
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, "districtlens/" + name)).upper() + "}"


def attr(s: object) -> str:
    return escape(str(s), quote=True).replace("\n", "&#10;")


def inst(col: str, how: str = "none") -> str:
    """Column-instance name, e.g. inst('pay', 'avg') -> [avg:pay:qk]"""
    return f"[{how}:{col}:{'qk' if how == 'avg' else 'nk'}]"


def bucket(value: str) -> str:
    """A palette or sort member: quoted text with % escaped, or a bare boolean."""
    return value if value in ("true", "false") else "&quot;" + attr(value).replace("%", "\\%") + "&quot;"


class Source:
    def __init__(self, name: str, caption: str, table: str, columns: dict, calcs: dict | None = None,
                 spatial: bool = False, palettes: dict | None = None, measure_names: dict | None = None):
        self.name, self.caption, self.table, self.columns = name, caption, table, columns
        self.calcs, self.spatial, self.palettes = calcs or {}, spatial, palettes or {}
        self.measure_names = measure_names or {}

    def ref(self, col: str, how: str = "none") -> str:
        return f"[{self.name}].{inst(col, how)}"

    def column_xml(self, col: str) -> str:
        if col == "geometry":
            return "<column caption='Geometry' datatype='spatial' name='[geometry]' role='measure' type='nominal' />"
        if col in self.calcs:
            caption, kind, formula, *fmt = self.calcs[col]
            role = "role='measure' type='quantitative'" if kind == "real" else "role='dimension' type='nominal'"
            fmt = f" default-format='{attr(fmt[0])}'" if fmt else ""
            return (f"<column caption='{attr(caption)}' datatype='{kind}'{fmt} name='[{col}]' {role}>"
                    f"<calculation class='tableau' formula='{attr(formula)}' /></column>")
        caption, kind, fmt = self.columns[col]
        role = "role='measure' type='quantitative'" if kind == "real" else "role='dimension' type='nominal'"
        fmt = f" default-format='{attr(fmt)}'" if fmt else ""
        return f"<column caption='{attr(caption)}' datatype='{kind}'{fmt} name='[{col}]' {role} />"

    @staticmethod
    def instance_xml(col: str, how: str) -> str:
        derivation = {"none": "None", "attr": "Attribute", "avg": "Avg", "clct": "Collect"}[how]
        kind = "quantitative" if how == "avg" else "nominal"
        return (f"<column-instance column='[{col}]' derivation='{derivation}' name='{inst(col, how)}' "
                f"pivot='key' type='{kind}' />")

    def dependencies(self, used: list[tuple[str, str]]) -> str:
        cols = list(dict.fromkeys(c for c, _ in used))
        for c in cols:  # grows while looping: a calculation needs the fields in its formula
            if c in self.calcs:
                cols += [x for x in (*self.columns, *self.calcs) if f"[{x}]" in self.calcs[c][2] and x not in cols]
        return (f"<datasource-dependencies datasource='{self.name}'>"
                + "".join(self.column_xml(c) for c in cols)
                + "".join(self.instance_xml(c, h) for c, h in dict.fromkeys(used))
                + "</datasource-dependencies>")

    def xml(self) -> str:
        conn = f"hyper.{self.table}"
        relation = f"<relation connection='{conn}' name='{self.table}' table='[Extract].[{self.table}]' type='table' />"
        names = [*self.columns, *(["geometry"] if self.spatial else [])]
        colors = "".join(
            f"<encoding attr='color' field='{inst(col)}' type='palette'>"
            + "".join(f"<map to='{hexa}'><bucket>{bucket(value)}</bucket></map>"
                      for value, hexa in palette.items())
            + "</encoding>" for col, palette in self.palettes.items())
        aliases = "".join(f"<alias key='&quot;{self.ref(c, 'avg')}&quot;' value='{attr(v)}' />"
                          for c, v in self.measure_names.items())
        return (
            f"<datasource caption='{self.caption}' inline='true' name='{self.name}' version='18.1'>"
            f"<connection class='federated'><named-connections><named-connection caption='{self.caption}' name='{conn}'>"
            f"<connection authentication='auth-none' author-locale='en_US' class='hyper' dbname='Data/districtlens.hyper' "
            f"default-settings='yes' port='' sslmode='' username='tableau_internal_user' /></named-connection>"
            f"</named-connections>{relation}</connection>"
            "<aliases enabled='yes' />"
            + (f"<column datatype='string' name='[:Measure Names]' role='dimension' type='nominal'><aliases>{aliases}</aliases></column>"
               if aliases else "")
            + "".join(self.column_xml(c) for c in [*names, *self.calcs])
            + "".join(self.instance_xml(c, "none") for c in self.palettes)
            + "".join(self.instance_xml(c, "avg") for c in self.measure_names)
            + (f"<style><style-rule element='mark'>{colors}</style-rule></style>" if colors else "")
            + "</datasource>")


def text_calcs(formulas: dict[str, str]) -> dict[str, tuple]:
    return {k: (k.replace("_", " ").capitalize(), "string", v) for k, v in formulas.items()}


COUNTY_CALCS = {
    "is_selected": ("Selected county", "boolean", f"[label] = {COUNTY}"),
    "in_scorecard": ("Priority or selected", "boolean", f"[need_group] = 'Priority' OR [label] = {COUNTY}"),
    "need_color": ("Need and staffing", "string", f"IF [label] = {COUNTY} THEN 'Selected county' ELSE [need_group] END"),
    "area_color": ("Area", "string", f"IF [label] = {COUNTY} THEN 'Selected county' ELSE [dc_metro] END"),
    "score_order": ("Scorecard order", "real", f"IF [label] = {COUNTY} THEN 1 ELSE [child_poverty_pct] END"),  # selected first
    # DC is one school system, so it would get a flat, meaningless trend line; the sentence reports it instead
    "spend_trend": ("Spending per pupil", "real", "IF [state_abbr] <> 'DC' THEN [spend] END", USD),
    "selected_label": ("Selected county name", "string", f"IF [label] = {COUNTY} THEN [label] END"),
    "map_kpi": ("Mapped measure", "real",
                "CASE [Parameters].[Map Measure] " + " ".join(f"WHEN '{k}' THEN [{v}]" for k, v in MAP_KPIS.items()) + " END"),
    "shortfall": ("Raise needed per teacher", "real", f"IF [ratio] > {RENT_TARGET} THEN [rent] / {RENT_TARGET} - [pay] END", '*"+$"#,##0'),
    "hire": ("Counselors to hire", "real",
             f"IF [spc_checked] > {COUNSELOR_TARGET} THEN [crdc_enrollment] / {COUNSELOR_TARGET} - [counselor_fte] END", '*"+"#,##0'),
    "rent_target_line": ("Target rent share", "real", f"{total('MAX(1)')} * {RENT_TARGET}", PCT),
    "counselor_target_line": ("Target students per counselor", "real", f"{total('MAX(1)')} * {COUNSELOR_TARGET}", NUM),
    "median_rent_line": ("Median rent", "real", total("MEDIAN([median_rent_monthly])"), USD),
    "median_pay_line": ("Median pay", "real", total("MEDIAN([pay])"), USD),
    "median_poverty_line": ("Median child poverty", "real", total("MEDIAN([child_poverty_pct])"), PCT),
    **{f"{c}_selected": (f"{COUNTY_COLUMNS[c][0]}, selected", "real", selected(c))
       for c in ("ratio", "pay", "rent", "enrollment", "spc", "spn", "ptr", "suspension_rate")},
    **text_calcs(tile_text() | rent_text() | need_text()),
}
D = Source("federated.counties", "Counties", "counties", COUNTY_COLUMNS, COUNTY_CALCS, spatial=True, measure_names=GAPS, palettes={
    "band": BANDS, "state_abbr": STATE_COLORS, "is_selected": {"true": BLUE, "false": PALE},
    "need_color": {"Priority": ORANGE, "Other": "#9dc8f7", "Sources conflict": FLAGGED, "Selected county": INK},
    "area_color": {"DC metro": ORANGE, "Elsewhere": "#9dc8f7", "Selected county": INK},
})
S = Source("federated.pay", "Pay by place", "pay", PAY_COLUMNS, {
    "is_place": ("Selected place", "boolean", f"[place] = {PLACE}"),
    "cents": ("Cents per dollar", "real", "(1 + [gap]) * 100", NUM),
    "middle_half": ("Middle half of earners", "real", "[p75] - [p25]", USD),
    **text_calcs(pay_text()),
}, palettes={"group": {"Teachers": BLUE, "Other college graduates": "#c3c9d1"}, "is_place": {"true": BLUE, "false": PALE}})
C = Source("federated.cents", "Cents on the dollar", "cents", CENT_COLUMNS, {
    "earned": ("Cent earned", "string", "IF [cent] <= ROUND((1 + [gap]) * 100, 0) THEN 'Teachers earn' ELSE 'Gap' END"),
    "cents_label": ("Cents per dollar", "string",
                    'STR(INT(ROUND((1 + [gap]) * 100, 0))) + " cents (" + STR(INT(ROUND((1 + [gap_low]) * 100, 0))) + " to "'
                    ' + STR(INT(ROUND((1 + [gap_high]) * 100, 0))) + ")"'),
}, palettes={"earned": {"Teachers earn": BLUE, "Gap": "#e3e6ea"}})


def runs(*parts: tuple[str, dict]) -> str:
    """Formatted text. A '<field>' reference must sit alone in its run."""
    out = []
    for text, style in parts:
        styles = "".join(f" {k}='{v}'" for k, v in style.items())
        text = "\u00c6&#10;" if text == "\n" else (f"<![CDATA[{text}]]>" if text.startswith("<[") else escape(text))
        out.append(f"<run{styles}>{text}</run>")
    return "<formatted-text>" + "".join(out) + "</formatted-text>"


def tooltip(src: Source, title: str, rows: list[tuple[str, str, str]]) -> str:
    parts = [(f"<{src.ref(title)}>", {"bold": "true", "fontsize": "12"})]
    for label, col, how in rows:
        parts += [("\n", {}), (f"{label}  ", {"fontcolor": MUTED}), (f"<{src.ref(col, how)}>", {"bold": "true"})]
    return f"<customized-tooltip>{runs(*parts)}</customized-tooltip>"


# Shared filter-group numbers make one control drive every sheet on a dashboard. context='true' applies
# them before { FIXED } calculations, which is what lets the sentences follow the filters.
FILTER_GROUPS = {"state_abbr": 2, "locale_group": 3, "dc_metro": 4}
FILTERS = tuple(FILTER_GROUPS)


def worksheet(name: str, src: Source, *, mark: str, rows: str = "", cols: str = "", used: list[tuple[str, str]],
              title: tuple = (), encodings: str = "", filters: tuple = (), only: tuple = (), top: tuple = (),
              measures: tuple = (), sort: str = "", not_null: tuple = (), extras: str = "", tip: str = "", label: str = "",
              style: str = "", mark_style: str = "", is_map: bool = False) -> str:
    used = [*used, *((f, "none") for f in (*filters, *only)), *((m, "avg") for m in (*measures, *not_null, *top[:1]))]
    fx, sliced = "", []
    if measures:
        names = f"[{src.name}].[:Measure Names]"
        fx += (f"<filter class='categorical' column='{names}'><groupfilter function='union' user:op='manual'>"
               + "".join(f"<groupfilter function='member' level='[:Measure Names]' member='&quot;{src.ref(m, 'avg')}&quot;' />" for m in measures)
               + f"</groupfilter></filter><manual-sort column='{names}' direction='ASC'><dictionary>"
               + "".join(f"<bucket>&quot;{src.ref(m, 'avg')}&quot;</bucket>" for m in measures) + "</dictionary></manual-sort>")
        sliced.append(names)
    for f in filters:
        fx += (f"<filter class='categorical' column='{src.ref(f)}' context='true' filter-group='{FILTER_GROUPS[f]}'>"
               f"<groupfilter function='level-members' level='{inst(f)}' user:ui-enumeration='all' user:ui-marker='enumerate' /></filter>")
        sliced.append(src.ref(f))
    for f in only:  # boolean calculations that must be true
        fx += (f"<filter class='categorical' column='{src.ref(f)}'><groupfilter function='member' level='{inst(f)}' "
               "member='true' user:ui-domain='database' user:ui-enumeration='inclusive' user:ui-marker='enumerate' /></filter>")
        sliced.append(src.ref(f))
    if top:
        by, count = top
        fx += (f"<filter class='categorical' column='{src.ref('label')}'><groupfilter count='{count}' end='top' function='end' "
               "units='records' user:ui-marker='end' user:ui-top-by-field='true'>"
               f"<groupfilter direction='DESC' expression='AVG([{by}])' function='order' user:ui-marker='order'>"
               f"<groupfilter function='level-members' level='{inst('label')}' user:ui-enumeration='all' user:ui-marker='enumerate' />"
               "</groupfilter></groupfilter></filter>")
        sliced.append(src.ref("label"))
    for m in not_null:
        fx += f"<filter class='quantitative' column='{src.ref(m, 'avg')}' included-values='non-null' />"
        sliced.append(src.ref(m, "avg"))
    params = ""
    if any(c in src.calcs for c, _ in used):
        params = f"<datasource-dependencies datasource='Parameters'>{PARAM_COLUMNS}</datasource-dependencies>"
    return (
        f"<worksheet name='{attr(name)}'>"
        + (f"<layout-options><title>{runs(*title)}</title></layout-options>" if title else "")
        + "<table><view><datasources>"
        + f"<datasource caption='{src.caption}' name='{src.name}' />"
        + ("<datasource caption='Parameters' name='Parameters' />" if params else "") + "</datasources>"
        + ("<mapsources><mapsource name='Tableau' /></mapsources>" if is_map else "")
        + params + src.dependencies(used) + fx + sort
        + ("<slices>" + "".join(f"<column>{c}</column>" for c in sliced) + "</slices>" if sliced else "")
        + "<aggregation value='true' /></view>"
        + "<style><style-rule element='table'><format attr='show-null-value-warning' value='false' /></style-rule>"
          "<style-rule element='worksheet'><format attr='display-field-labels' scope='rows' value='false' />"
          "<format attr='display-field-labels' scope='cols' value='false' /></style-rule>"
          f"<style-rule element='gridline'><format attr='stroke-color' value='{GRID}' /></style-rule>"
          "<style-rule element='zeroline'><format attr='line-visibility' value='off' /></style-rule>"
          "<style-rule element='table-div'><format attr='line-visibility' scope='rows' value='off' />"
          "<format attr='line-visibility' scope='cols' value='off' /></style-rule>"
        + ("<style-rule element='map'><format attr='washout' value='0.0' /><format attr='map-style' value='light' />"
           "</style-rule>" if is_map else "")
        + style + "</style>"
        + "<panes><pane selection-relaxation-option='selection-relaxation-allow'>"
          "<view><breakdown value='auto' /></view>"
        + f"<mark class='{mark}' />"
        + (f"<encodings>{encodings}</encodings>" if encodings else "")
        + extras + tip + (f"<customized-label>{label}</customized-label>" if label else "")
        + f"<style><style-rule element='mark'>{mark_style}</style-rule></style>"
        + f"</pane></panes><rows>{rows}</rows><cols>{cols}</cols></table>"
        + f"<simple-id uuid='{uid(name)}' /></worksheet>")


def enc(kind: str, src: Source, col: str, how: str = "none") -> str:
    return f"<{kind} column='{src.ref(col, how)}' />"


def refline(src: Source, i: int, axis: str, value: str, label: str = "", scope: str = "per-table", formula: str = "average") -> str:
    kind = f"label='{attr(label)}' label-type='custom'" if label else "label-type='none'"
    return (f"<reference-line axis-column='{src.ref(axis, 'avg')}' enable-instant-analytics='true' formula='{formula}' "
            f"id='refline{i}' {kind} scope='{scope}' value-column='{src.ref(value, 'avg')}' z-order='{i + 1}' />")


def line_style(*lines: tuple[str, int]) -> str:
    """(color, width) for refline0, refline1, ..."""
    return "<style-rule element='refline'>" + "".join(
        f"<format attr='stroke-size' id='refline{i}' value='{width}' /><format attr='stroke-color' id='refline{i}' value='{color}' />"
        f"<format attr='line-pattern-only' id='refline{i}' value='solid' /><format attr='color' id='refline{i}' value='{INK}' />" for i, (color, width) in enumerate(lines)) + "</style-rule>"


def axis(src: Source, col: str, scope: str, low: float | None = None, high: float | None = None, show: bool = True,
         title: str = "") -> str:
    """Title an axis with the plain caption (not "Avg. ..."), fix its range, or hide it."""
    field = f"class='0' field='{src.ref(col, 'avg')}'"
    caption = title or (src.columns.get(col) or src.calcs[col])[0]
    space = "" if low is None else (
        f"<encoding attr='space' {field} field-type='quantitative'" + ("" if high is None else f" max='{high}'")
        + f" min='{low}' range-type='{'fixedmin' if high is None else 'fixed'}' scope='{scope}' type='space' />")
    return (f"<style-rule element='axis'><format attr='title' {field} scope='{scope}' value='{attr(caption)}' />"
            + space + ("" if show else f"<format attr='display' {field} scope='{scope}' value='false' />") + "</style-rule>")


def manual_sort(src: Source, col: str, values) -> str:
    return (f"<manual-sort column='{src.ref(col)}' direction='ASC'><dictionary>"
            + "".join(f"<bucket>{bucket(v)}</bucket>" for v in values) + "</dictionary></manual-sort>")


def by_value(src: Source, field: str, col: str, direction: str = "DESC") -> str:
    return f"<computed-sort column='{src.ref(field)}' direction='{direction}' using='{src.ref(col, 'avg')}' />"


LABEL_ABOVE = "<style-rule element='cell'><format attr='vertical-align' value='top' /></style-rule>"
NAMES_WIDTH = f"<style-rule element='header'><format attr='width' field='{D.ref('label')}' value='175' /></style-rule>"
SHOW_LABELS = "<format attr='mark-labels-show' value='true' />"
WHITE_EDGE = "<format attr='has-stroke' value='true' /><format attr='stroke-color' value='#ffffff' />"
RATIO_TIP = [("Rent as a share of pay", "ratio_value", "attr"), ("Median monthly rent", "median_rent_monthly", "avg"),
             ("Estimated pay per teacher", "pay_value", "attr"), ("Students", "enrollment", "avg"), ("", "quality_note", "attr")]
STAFF_TIP = [("Students per counselor", "spc", "avg"), ("Students per nurse", "spn_value", "attr"),
             ("Child poverty", "child_poverty_pct", "avg"), ("Suspended out of school", "suspension_rate_value", "attr"),
             ("Largest gaps vs. peers", "largest_gaps", "attr")]


def tip_enc(src: Source, rows: list[tuple[str, str, str]]) -> str:
    return "".join(enc("tooltip", src, c, h) for _, c, h in rows)


def tip_used(rows: list[tuple[str, str, str]]) -> list[tuple[str, str]]:
    return [(c, h) for _, c, h in rows]


# ---------------------------------------------------------------- sheets

def sentence(name: str, src: Source, calc: str, title: str = "", filters: tuple = (), size: int = 10, color: str = MUTED) -> str:
    """A chart heading plus one live sentence, or just the sentence."""
    heading = ((title, {"fontsize": "12", "bold": "true", "fontcolor": INK}),) if title else ()
    if title.startswith("<["):  # heading that names the chosen measure
        heading += ((" by county (click one)", {"fontsize": "12", "bold": "true", "fontcolor": INK}),)
    return worksheet(name, src, mark="Text", title=heading, filters=filters, used=[(calc, "none")],
                     encodings=enc("text", src, calc), mark_style=SHOW_LABELS,
                     label=runs((f"<{src.ref(calc)}>", {"fontsize": str(size), "fontcolor": color})))


def tile(name: str, heading: str, src: Source, key: str, only: tuple = ()) -> str:
    value, context = f"{key}_value", f"{key}_context"
    return worksheet(
        name, src, mark="Text", used=[(value, "none"), (context, "none")], only=only, mark_style=SHOW_LABELS,
        encodings=enc("text", src, value) + enc("text", src, context),
        label=runs((heading, {"fontsize": "10", "fontcolor": MUTED}), ("\n", {}),
                   (f"<{src.ref(value)}>", {"fontsize": "18", "bold": "true", "fontcolor": INK}), ("\n", {}),
                   (f"<{src.ref(context)}>", {"fontsize": "9", "fontcolor": MUTED})))


def strip(name: str, col: str) -> str:
    """Every county as a tick, with the median and the selected county marked."""
    value = [(D.columns[col][0], col, "avg")]
    return worksheet(
        name, D, mark="GanttBar", cols=D.ref(col, "avg"), not_null=(col,),
        used=[("label", "none"), (col, "avg"), (f"{col}_selected", "avg")],
        encodings=enc("lod", D, "label") + enc("lod", D, f"{col}_selected", "avg"),
        extras=refline(D, 0, col, col, formula="median") + refline(D, 1, col, f"{col}_selected"),
        style=axis(D, col, "cols", show=False) + line_style((INK, 1), (BLUE, 4)) + "<style-rule element='gridline'>"
              "<format attr='line-visibility' scope='cols' value='off' /></style-rule>",
        tip=tooltip(D, "label", value), mark_style="<format attr='mark-color' value='#b9c1ca' /><format attr='size' value='2.5' />")


def county_map(name: str, color: str, how: str, tip_rows: list, **kw) -> str:
    return worksheet(
        name, D, mark="Multipolygon", is_map=True, filters=FILTERS,
        rows=f"[{D.name}].[Latitude (generated)]", cols=f"[{D.name}].[Longitude (generated)]",
        used=[("label", "none"), (color, how), ("geometry", "clct"), *tip_used(tip_rows)],
        encodings=enc("color", D, color, how) + tip_enc(D, tip_rows) + enc("lod", D, "label") + enc("lod", D, "geometry", "clct")
        + f"<geometry column='[{D.name}].[Geometry (generated)]' />",
        tip=tooltip(D, "label", tip_rows), mark_style=WHITE_EDGE, **kw)


def top_bars(name: str, col: str, tip_rows: list, count: int, **kw) -> str:
    return worksheet(
        name, D, filters=FILTERS, top=(col, count), not_null=(col,), rows=D.ref("label"),
        sort=by_value(D, "label", col), tip=tooltip(D, "label", tip_rows), mark_style=SHOW_LABELS, **kw)


def worksheets() -> str:
    ramp = (
        f"<style-rule element='mark'><encoding attr='color' field='{D.ref('map_kpi', 'avg')}' type='custom-interpolated'>"
        "<color-palette custom='true' name='' type='ordered-sequential'>"
        "<color>#cce3fd</color><color>#6aabf1</color><color>#257de0</color><color>#0e3d7e</color></color-palette></encoding></style-rule>"
        f"<style-rule element='legend-title-text'><format attr='color' field='{D.ref('map_kpi', 'avg')}' "
        "value='Chosen measure (unshaded: no usable data)' /></style-rule>")
    values = f"[{D.name}].[Multiple Values]"
    better_worse = (
        f"<style-rule element='mark'><encoding attr='color' center='0.0' field='{values}' max='1.0' min='-1.0' type='custom-interpolated'>"
        f"<color-palette custom='true' name='' type='ordered-diverging'><color>{BLUE}</color><color>#9dc8f7</color><color>#f0f0f0</color>"
        f"<color>#fbc3a5</color><color>{ORANGE}</color></color-palette></encoding></style-rule>")
    raise_tip = [("Raise needed", "shortfall", "avg"), *RATIO_TIP]
    hire_tip = [("Counselors to hire", "hire", "avg"), ("Counselors now", "counselor_fte", "avg"), ("Students per counselor", "spc", "avg")]
    spend_tip = [("Child poverty", "child_poverty_pct", "avg"), ("Spending per pupil", "spend_trend", "avg")]
    pay_tip = [("Middle half starts at", "p25", "avg"), ("Median", "median", "avg"), ("Middle half ends at", "p75", "avg"), ("People surveyed", "n", "avg")]
    law_tip = [("Teachers under a union contract", "teacher_coverage", "avg"), ("Cents on the dollar", "cents", "avg"), ("Bargaining law", "law", "attr")]
    counties = {"filters": FILTERS}
    return "".join([
        # --- pay vs. rent
        sentence("Rent headline", D, "rent_headline", size=12, color=INK, **counties),
        tile("Ratio", "Rent as a share of teacher pay", D, "ratio", ("is_selected",)), strip("Ratio strip", "ratio"),
        tile("Pay", "Estimated pay per teacher", D, "pay", ("is_selected",)), strip("Pay strip", "pay"),
        tile("Rent", "Median rent per year", D, "rent", ("is_selected",)), strip("Rent strip", "rent"),
        tile("Enrollment", "Students enrolled", D, "enrollment", ("is_selected",)), strip("Enrollment strip", "enrollment"),
        sentence("Rent map note", D, "rent_map_note", "Where does rent take the most? (click a county)", **counties),
        county_map("Rent map", "band", "none", RATIO_TIP, sort=manual_sort(D, "band", BANDS)),
        sentence("Rent vs pay note", D, "rent_pay_note", "Does teacher pay keep up with rent?", **counties),
        worksheet(
            "Rent vs pay", D, mark="Circle", not_null=("ratio",), cols=D.ref("median_rent_monthly", "avg"), rows=D.ref("pay", "avg"),
            used=[("label", "none"), ("band", "none"), ("pay", "avg"), ("selected_label", "attr"), ("median_rent_line", "avg"),
                  ("median_pay_line", "avg"), *tip_used(RATIO_TIP)],
            encodings=enc("color", D, "band") + enc("size", D, "enrollment", "avg") + enc("text", D, "selected_label", "attr")
            + tip_enc(D, RATIO_TIP) + enc("lod", D, "label") + enc("lod", D, "median_rent_line", "avg") + enc("lod", D, "median_pay_line", "avg"),
            extras=refline(D, 0, "median_rent_monthly", "median_rent_line", "Median rent <Value>")
            + refline(D, 1, "pay", "median_pay_line", "Median pay <Value>"),
            tip=tooltip(D, "label", RATIO_TIP), sort=manual_sort(D, "band", BANDS),
            mark_style=WHITE_EDGE + SHOW_LABELS + "<format attr='size' value='2.2' />",
            style=axis(D, "median_rent_monthly", "cols", 500, 2600) + axis(D, "pay", "rows", 45_000, 150_000), **counties),
        sentence("Raise note", D, "raise_note", "What raise would bring rent down to the target?", **counties),
        top_bars("Raise needed", "shortfall", raise_tip, 12, mark="GanttBar", cols=D.ref("pay", "avg"),
                 used=[("label", "none"), ("pay", "avg"), ("is_selected", "none"), *tip_used(raise_tip)],
                 encodings=enc("color", D, "is_selected") + enc("size", D, "shortfall", "avg") + enc("text", D, "shortfall", "avg") + tip_enc(D, raise_tip),
                 style=axis(D, "pay", "cols", 40_000, title="Estimated pay per teacher: from today to pay needed") + NAMES_WIDTH),
        sentence("Place note", D, "place_note", "Which kinds of places are squeezed?", **counties),
        worksheet(
            "Rent by place", D, mark="Circle", not_null=("ratio",), rows=D.ref("locale_group"), cols=D.ref("ratio", "avg"),
            used=[("label", "none"), ("locale_group", "none"), ("area_color", "none"), ("ratio", "avg"), ("selected_label", "attr"),
                  ("rent_target_line", "avg"), *tip_used(RATIO_TIP)],
            encodings=enc("color", D, "area_color") + enc("lod", D, "label") + enc("text", D, "selected_label", "attr")
            + tip_enc(D, RATIO_TIP) + enc("lod", D, "rent_target_line", "avg"),
            extras=refline(D, 0, "ratio", "ratio", "<Value>", "per-cell", "median") + refline(D, 1, "ratio", "rent_target_line", "Target <Value>"),
            sort=manual_sort(D, "locale_group", ("City", "Suburb", "Town", "Rural"))
            + manual_sort(D, "area_color", ("Selected county", "DC metro", "Elsewhere")), tip=tooltip(D, "label", RATIO_TIP),
            mark_style=WHITE_EDGE + SHOW_LABELS + "<format attr='mark-transparency' value='215' />",
            style=axis(D, "ratio", "cols", 0.05, 0.4, title="Rent as a share of teacher pay (black line: median)") + line_style((INK, 3), (MUTED, 1)) + LABEL_ABOVE, **counties),

        # --- resources and needs
        sentence("Need headline", D, "need_headline", size=12, color=INK, **counties),
        tile("Counselors", "Students per counselor", D, "spc", ("is_selected",)), strip("Counselors strip", "spc"),
        tile("Nurses", "Students per nurse", D, "spn", ("is_selected",)), strip("Nurses strip", "spn"),
        tile("Teachers", "Pupils per teacher", D, "ptr", ("is_selected",)), strip("Teachers strip", "ptr"),
        tile("Suspensions", "Students suspended out of school", D, "suspension_rate", ("is_selected",)),
        strip("Suspensions strip", "suspension_rate"),
        sentence("Needs map note", D, "need_map_note", "<[Parameters].[Map Measure]>", **counties),
        county_map("Needs map", "map_kpi", "avg", STAFF_TIP, style=ramp, not_null=("map_kpi",)),
        sentence("Need vs staffing note", D, "need_poverty_note", "Do counselors go where need is highest?", **counties),
        worksheet(
            "Need vs staffing", D, mark="Circle", cols=D.ref("child_poverty_pct", "avg"), rows=D.ref("spc", "avg"),
            used=[("label", "none"), ("need_color", "none"), ("selected_label", "attr"), ("counselor_target_line", "avg"),
                  ("median_poverty_line", "avg"), *tip_used(STAFF_TIP)],
            encodings=enc("color", D, "need_color") + enc("text", D, "selected_label", "attr") + tip_enc(D, STAFF_TIP) + enc("lod", D, "label")
            + enc("lod", D, "counselor_target_line", "avg") + enc("lod", D, "median_poverty_line", "avg"),
            extras=refline(D, 0, "spc", "counselor_target_line", "Target <Value>")
            + refline(D, 1, "child_poverty_pct", "median_poverty_line", "Median poverty <Value>"),
            sort=manual_sort(D, "need_color", ("Selected county", "Priority", "Sources conflict", "Other")),
            tip=tooltip(D, "label", STAFF_TIP), mark_style=WHITE_EDGE + SHOW_LABELS,
            style=axis(D, "child_poverty_pct", "cols") + axis(D, "spc", "rows") + LABEL_ABOVE, **counties),
        sentence("Hire note", D, "hire_note", "How many counselors are missing?", **counties),
        top_bars("Counselors to hire", "hire", hire_tip, 12, mark="Bar", cols=D.ref("hire", "avg"),
                 used=[("label", "none"), ("is_selected", "none"), *tip_used(hire_tip)],
                 encodings=enc("color", D, "is_selected") + enc("text", D, "hire", "avg") + tip_enc(D, hire_tip),
                 style=axis(D, "hire", "cols", show=False) + NAMES_WIDTH),
        sentence("Spending note", D, "spend_note", "Does money follow need?", **counties),
        worksheet(
            "Spending vs poverty", D, mark="Circle", not_null=("spend_trend",), cols=D.ref("child_poverty_pct", "avg"), rows=D.ref("spend_trend", "avg"),
            used=[("label", "none"), ("state_abbr", "none"), ("selected_label", "attr"), *tip_used(spend_tip)],
            encodings=enc("color", D, "state_abbr") + enc("lod", D, "label") + enc("text", D, "selected_label", "attr"),
            extras="<trendline enable-confidence-bands='false' enable-instant-analytics='true' enabled='true' "
                   "exclude-color='false' exclude-intercept='false' fit='linear' />",
            tip=tooltip(D, "label", spend_tip), mark_style=WHITE_EDGE + SHOW_LABELS,
            style=axis(D, "child_poverty_pct", "cols") + axis(D, "spend_trend", "rows", 9_000, 33_000), **counties),
        sentence("Scorecard note", D, "score_note", "Where does each priority county trail its peers?", **counties),
        worksheet(
            "Scorecard", D, mark="Square", only=("in_scorecard",), measures=tuple(GAPS), rows=D.ref("label"), cols=f"[{D.name}].[:Measure Names]",
            used=[("label", "none"), ("score_order", "avg")], sort=by_value(D, "label", "score_order"),
            encodings=f"<color column='{values}' /><text column='{values}' />", style=better_worse, mark_style=SHOW_LABELS, **counties),

        # --- pay penalty
        sentence("Pay headline", S, "pay_headline", size=12, color=INK),
        tile("Cents tile", "For each dollar other graduates earn", S, "cents"),
        tile("Weekly tile", "Typical teacher pay per week", S, "weekly"),
        tile("Coverage tile", "Teachers covered by a union contract", S, "coverage"),
        tile("Law tile", "Collective bargaining for teachers", S, "law"),
        sentence("Cents note", S, "cents_note", "Cents teachers earn for each dollar paid to comparable graduates (95% range)"),
        worksheet(
            "Cents on the dollar", C, mark="Square", rows=C.ref("up", "avg"), cols=f"({C.ref('place')} / ({C.ref('law')} / ({C.ref('cents_label')} * {C.ref('across', 'avg')})))",
            used=[("place", "none"), ("cents_label", "none"), ("across", "avg"), ("up", "avg"), ("cent_id", "none"), ("law", "none"), ("earned", "none"), ("gap", "avg")],
            encodings=enc("color", C, "earned") + enc("lod", C, "cent_id"), sort=by_value(C, "place", "gap", "ASC"),
            style=axis(C, "across", "cols", -3.2, 12.2, show=False) + axis(C, "up", "rows", -0.7, 9.7, show=False)
            + "<style-rule element='gridline'><format attr='line-visibility' scope='cols' value='off' /><format attr='line-visibility' scope='rows' value='off' /></style-rule>",
            tip=tooltip(C, "place", [("Cents on the dollar", "cents_label", "none")]), mark_style=WHITE_EDGE + "<format attr='size' value='2.1' />"),
        sentence("Pay spread note", S, "spread_note", "How do ordinary paychecks compare? (middle half of earners, before adjustment)"),
        worksheet(
            "Pay spread", S, mark="GanttBar", rows=f"({S.ref('place')} / {S.ref('group')})", cols=S.ref("p25", "avg"),
            used=[("place", "none"), ("group", "none"), ("gap", "avg"), ("middle_half", "avg"), *tip_used(pay_tip)],
            encodings=enc("color", S, "group") + enc("size", S, "middle_half", "avg") + enc("lod", S, "median", "avg") + tip_enc(S, pay_tip),
            extras=refline(S, 0, "p25", "median", "<Value>", "per-cell"), sort=by_value(S, "place", "gap", "ASC") + manual_sort(S, "group", ("Teachers", "Other college graduates")),
            style=axis(S, "p25", "cols", title="Weekly pay (black line: median)") + line_style((INK, 2)), tip=tooltip(S, "place", pay_tip)),
        sentence("Coverage note", S, "coverage_note", "Is pay closer where more teachers have a union contract?"),
        worksheet(
            "Coverage vs pay", S, mark="Circle", cols=S.ref("teacher_coverage", "avg"), rows=S.ref("cents", "avg"),
            used=[("place", "none"), ("is_place", "none"), *tip_used(law_tip)],
            encodings=enc("color", S, "is_place") + enc("lod", S, "place") + enc("text", S, "place") + tip_enc(S, law_tip),
            tip=tooltip(S, "place", law_tip), mark_style=WHITE_EDGE + SHOW_LABELS + "<format attr='size' value='3' />",
            style=axis(S, "teacher_coverage", "cols", 0, 1) + axis(S, "cents", "rows", 55, 90)),
    ])


# ---------------------------------------------------------------- dashboards

WIDTH = 1400


class Board:
    """Absolute layout in pixels, converted to Tableau's 0-100000 grid."""

    def __init__(self, name: str, height: int):
        self.name, self.height, self.zones, self.sheets, self.n = name, height, [], [], 1

    def add(self, x, y, w, h, body: str = "", **attrs) -> None:
        self.n += 1
        a = "".join(f" {k.replace('_', '-')}='{attr(v)}'" for k, v in attrs.items())
        across, down = 100_000 / WIDTH, 100_000 / self.height
        self.zones.append(
            f"<zone h='{h * down:.0f}' id='{self.n}' w='{w * across:.0f}' x='{x * across:.0f}' y='{y * down:.0f}'{a}>{body}"
            "<zone-style><format attr='border-style' value='none' /><format attr='margin' value='2' /></zone-style></zone>")

    def text(self, x, y, w, h, *parts) -> None:
        self.add(x, y, w, h, runs(*parts), type_v2="text")

    def sheet(self, name, x, y, w, h, title=False) -> None:
        self.sheets.append(name)
        self.add(x, y, w, h, name=name, **({} if title else {"show_title": "false"}))

    def panel(self, note: str, chart: str, x, y, w, h, note_h=88) -> None:
        """Heading and live sentence above a chart."""
        self.sheet(note, x, y, w, note_h, title=True)
        self.sheet(chart, x, y + note_h, w, h - note_h)

    def legend(self, src: Source, sheet, col, x, y, w, h, how="none") -> None:
        self.add(x, y, w, h, name=sheet, param=src.ref(col, how), type_v2="color", leg_item_layout="horz")

    def filter(self, sheet, col, x, y, w, h) -> None:
        self.add(x, y, w, h, name=sheet, param=D.ref(col), mode="checkdropdown", type_v2="filter")

    def parameter(self, name, x, y, w, h, mode="compact") -> None:
        self.add(x, y, w, h, param=f"[Parameters].[{name}]", mode=mode, type_v2="paramctrl")

    def tiles(self, names, y, strips=True) -> None:
        for i, name in enumerate(names):
            self.sheet(name, 10 + i * 347, y, 335, 74)
            if strips:
                self.sheet(f"{name} strip", 10 + i * 347, y + 74, 320, 28)

    def xml(self) -> str:
        return (f"<dashboard name='{self.name}'><style />"
                f"<size maxheight='{self.height}' maxwidth='{WIDTH}' minheight='{self.height}' minwidth='{WIDTH}' />"
                f"<zones><zone h='100000' id='1' type-v2='layout-basic' w='100000' x='0' y='0'>{''.join(self.zones)}</zone>"
                f"</zones><simple-id uuid='{uid(self.name)}' /></dashboard>")

    def window(self, first: bool) -> str:
        views = "".join(f"<viewpoint name='{s}'><zoom type='{'fit-width' if s == 'Scorecard' else 'entire-view'}' /></viewpoint>"
                        for s in self.sheets)
        return (f"<window class='dashboard'{' maximized=' + chr(39) + 'true' + chr(39) if first else ''} name='{self.name}'>"
                f"<viewpoints>{views}</viewpoints><active id='-1' /><simple-id uuid='{uid('w' + self.name)}' /></window>")


H1, NOTE = {"fontsize": "20", "bold": "true", "fontcolor": INK}, {"fontsize": "9", "fontcolor": MUTED}
TABS = ("Pay vs. Local Rent", "School Resources and Needs", "Pay Penalty and Bargaining")
COUNTIES_NOTE = ("Counties include Virginia's independent cities, the town school systems of Colonial Beach and West Point, and DC "
                 "(DC Public Schools only, no charter schools). ")
STRIP_NOTE = "Each grey tick is a county. Black line: median. Blue line: selected county."


def boards() -> list[Board]:
    """Fixed text here describes method only. Anything with a result in it is a live sheet."""
    b1 = Board(TABS[0], 1180)
    b1.text(10, 2, 1380, 38, ("Where can a teacher least afford to live in the county they serve?", H1))
    b1.sheet("Rent headline", 10, 38, 1380, 56)
    b1.parameter("Selected County", 10, 92, 290, 52)
    for i, col in enumerate(FILTERS):
        b1.filter("Rent map", col, 315 + i * 245, 92, 235, 52)
    b1.parameter("Target Rent Share", 1060, 92, 320, 52, mode="slider")
    b1.tiles(("Ratio", "Pay", "Rent", "Enrollment"), 148)
    b1.text(10, 253, 1380, 19, (STRIP_NOTE, NOTE))
    b1.panel("Rent map note", "Rent map", 10, 274, 685, 380)
    b1.panel("Rent vs pay note", "Rent vs pay", 705, 274, 685, 380)
    b1.legend(D, "Rent map", "band", 10, 656, 1380, 42)
    b1.panel("Raise note", "Raise needed", 10, 700, 685, 386)
    b1.panel("Place note", "Rent by place", 705, 700, 685, 346)
    b1.legend(D, "Rent by place", "area_color", 705, 1046, 685, 40)
    b1.text(10, 1092, 1380, 84,
            (COUNTIES_NOTE + "Estimated pay is not a salary: it is all instructional pay, including aides and substitutes, divided by the number of teachers, so it runs above "
             "average teacher pay and far above starting pay. Rent covers all renters and unit sizes. Pay is before tax, one earner. Grey counties are not rated because the rent "
             "estimate is too uncertain or two other sources contradict the reported teacher count.", NOTE), ("\n", {}),
            ("Sources: NCES Common Core of Data, EDGE and F-33 finance, school year 2023-24; Census ACS 5-Year 2020-2024.", NOTE))

    b2 = Board(TABS[1], 1180)
    b2.text(10, 2, 1380, 38, ("Do schools with the greatest need get the most support?", H1))
    b2.sheet("Need headline", 10, 38, 1380, 56)
    b2.parameter("Selected County", 10, 92, 260, 52)
    b2.parameter("Map Measure", 280, 92, 220, 52)
    for i, col in enumerate(FILTERS):
        b2.filter("Needs map", col, 510 + i * 195, 92, 185, 52)
    b2.parameter("Target Counselor Load", 1105, 92, 280, 52, mode="slider")
    b2.tiles(("Counselors", "Nurses", "Teachers", "Suspensions"), 148)
    b2.text(10, 253, 1380, 19, (STRIP_NOTE, NOTE))
    b2.panel("Needs map note", "Needs map", 10, 274, 685, 366)
    b2.legend(D, "Needs map", "map_kpi", 10, 642, 340, 50, how="avg")
    b2.panel("Need vs staffing note", "Need vs staffing", 705, 274, 685, 374)
    b2.legend(D, "Need vs staffing", "need_color", 705, 650, 685, 42)
    b2.panel("Hire note", "Counselors to hire", 10, 700, 435, 386)
    b2.panel("Spending note", "Spending vs poverty", 455, 700, 435, 346)
    b2.legend(D, "Spending vs poverty", "state_abbr", 455, 1046, 435, 40)
    b2.panel("Scorecard note", "Scorecard", 900, 700, 490, 386)
    b2.text(10, 1092, 1380, 84,
            (COUNTIES_NOTE + "Priority: child poverty and students per counselor both above the median of all counties. Counties whose counselor counts differ by more than 25% between two "
             "federal sources are grey or unshaded, and never a priority. Peers share a state and type of place; DC is compared with the DC metro. Where the county health department "
             "employs school nurses, the nurse figure overstates the shortage. Counties whose reported spending moved more than 25% in a year are left out of the spending chart.", NOTE), ("\n", {}),
            ("Sources: Civil Rights Data Collection, NCES Common Core of Data and F-33 finance, 2023-24; Census ACS 5-Year 2020-2024. The American School Counselor Association advises 250 students per counselor.", NOTE))

    b3 = Board(TABS[2], 1040)
    b3.text(10, 2, 1380, 38, ("How much less do teachers earn than comparable college graduates?", H1))
    b3.sheet("Pay headline", 10, 38, 1380, 56)
    b3.parameter("Selected Place", 10, 92, 290, 52)
    b3.text(320, 104, 1060, 30, ("State-level survey estimates, not county data.", {"fontsize": "11", "bold": "true", "fontcolor": ORANGE}))
    b3.tiles(("Cents tile", "Weekly tile", "Coverage tile", "Law tile"), 152, strips=False)
    b3.panel("Cents note", "Cents on the dollar", 10, 236, 1380, 350, note_h=60)
    b3.panel("Pay spread note", "Pay spread", 10, 592, 685, 360)
    b3.panel("Coverage note", "Coverage vs pay", 705, 592, 685, 360)
    b3.text(10, 958, 1380, 78,
            ("Differences between places are descriptive and do not show the effect of unions. Place is where people live, not where they work. Full-time workers aged 25-64 with a "
             "bachelor's degree or higher; teachers are public preschool to grade 12. Records with earnings filled in by Census are excluded. The survey caps very high earnings, which "
             "understates the gap. Weekly pay is in late-2026 dollars and excludes benefits.", NOTE), ("\n", {}),
            ("Source: Census/BLS Current Population Survey, outgoing rotation groups, December 2021 to November 2026 (October 2025 was not collected).", NOTE))
    return [b1, b2, b3]


def select_action(i: int, board: str, sheet: str, field: str, target: str) -> str:
    return (f"<edit-parameter-action caption='Select from {sheet}' name='[Action{i}]'><activation type='on-select' />"
            f"<source dashboard='{board}' type='sheet' worksheet='{sheet}' /><agg-type type='attr' />"
            "<clear-option type='do-nothing' value='' /><params>"
            f"<param name='source-field' value='{field}' /><param name='target-parameter' value='{target}' />"
            "</params></edit-parameter-action>")


def choice(name: str, caption: str, values: list[str], default: str) -> str:
    q = lambda v: attr(f'"{v}"')
    return (f"<column caption='{caption}' datatype='string' name='[{name}]' param-domain-type='list' role='measure' "
            f"type='nominal' value='{q(default)}'><calculation class='tableau' formula='{q(default)}' /><members>"
            + "".join(f"<member value='{q(v)}' />" for v in values) + "</members></column>")


def slider(name: str, caption: str, kind: str, fmt: str, low, high, step, default) -> str:
    return (f"<column caption='{caption}' datatype='{kind}' default-format='{fmt}' name='[{name}]' param-domain-type='range' role='measure' "
            f"type='quantitative' value='{default}'><calculation class='tableau' formula='{default}' />"
            f"<range granularity='{step}' max='{high}' min='{low}' /></column>")


PARAM_COLUMNS = ""


def build() -> None:
    global PARAM_COLUMNS
    counties, (pay, cents) = load_counties(), load_states()
    write_hyper({"counties": (counties, COUNTY_COLUMNS), "pay": (pay, PAY_COLUMNS), "cents": (cents, CENT_COLUMNS)})
    PARAM_COLUMNS = (
        choice("Selected County", "Select a county", sorted(counties["label"]), counties.loc[counties["ratio"].idxmax(), "label"])
        + choice("Map Measure", "Measure on the map", list(MAP_KPIS), next(iter(MAP_KPIS)))
        + choice("Selected Place", "Select a place", list(dict.fromkeys(pay["place"])), pay["place"].iloc[0])
        + slider("Target Rent Share", "Target: rent as a share of pay", "real", PCT, 0.1, 0.35, 0.01, 0.25)
        + slider("Target Counselor Load", "Target: students per counselor", "integer", NUM, 150, 450, 10, 250))
    bs, sheets = boards(), worksheets()
    # tabs show the dashboards only; right-click a dashboard > Unhide All Sheets to edit a chart
    hidden = "".join(f"<window class='worksheet' hidden='true' name='{n}'><cards /><simple-id uuid='{uid('w' + n)}' /></window>"
                     for b in bs for n in b.sheets)
    clicks = [
        *((TABS[0], n, D.ref("label"), COUNTY) for n in ("Rent map", "Rent vs pay", "Raise needed", "Rent by place")),
        *((TABS[1], n, D.ref("label"), COUNTY) for n in ("Needs map", "Need vs staffing", "Counselors to hire", "Spending vs poverty", "Scorecard")),
        (TABS[2], "Cents on the dollar", C.ref("place"), PLACE), (TABS[2], "Coverage vs pay", S.ref("place"), PLACE)]
    twb = (
        "<?xml version='1.0' encoding='utf-8' ?>\n"
        "<workbook source-build='2026.3.0' source-platform='mac' version='18.1' xmlns:user='http://www.tableausoftware.com/xml/user'>"
        "<document-format-change-manifest><MapboxVectorStylesAndLayers /><ParameterAction /><ParameterActionClearSelection />"
        "<SheetIdentifierTracking /><SortTagCleanup /><WindowsPersistSimpleIdentifiers /></document-format-change-manifest>"
        "<preferences />"
        "<datasources><datasource hasconnection='false' inline='true' name='Parameters' version='18.1'>"
        f"<aliases enabled='yes' />{PARAM_COLUMNS}</datasource>{D.xml()}{S.xml()}{C.xml()}</datasources>"
        "<mapsources><mapsource name='Tableau' /></mapsources>"
        "<actions>" + "".join(select_action(i, *c) for i, c in enumerate(clicks, 1)) + "</actions>"
        f"<worksheets>{sheets}</worksheets>"
        f"<dashboards>{''.join(b.xml() for b in bs)}</dashboards>"
        f"<windows>{''.join(b.window(i == 0) for i, b in enumerate(bs))}{hidden}</windows></workbook>")
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("districtlens.twb", twb)
        z.write(HYPER, "Data/districtlens.hyper")
    HYPER.unlink()
    print("wrote", OUT.relative_to(ROOT))


if __name__ == "__main__":
    build()
