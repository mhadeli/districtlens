"""Fail loudly on broken marts, then write data/marts/qa_summary.txt.

    uv run src/qa_checks.py
"""

from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
MARTS = ROOT / "data" / "marts"
EXPECTED = {"VA": 131, "MD": 24, "DC": 1}
PLAUSIBLE = {  # outside the range = listed for review, not a failure
    "median_rent_monthly": (500, 3500),
    "pay_proxy": (40_000, 130_000),
    "pupil_teacher_ratio": (8, 25),
    "spend_per_pupil": (8_000, 35_000),
}


def boundary_ids() -> set[str]:
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    ids: set[str] = set()
    for shp in (ROOT / "data" / "raw").glob("cb_2024_*/*.shp"):
        ids |= {r[0] for r in con.execute("SELECT GEOID FROM ST_Read(?)", [str(shp)]).fetchall()}
    return ids


def main() -> None:
    pay = pd.read_csv(MARTS / "mart_district_pay_rent.csv", dtype={"leaid": str})
    needs = pd.read_csv(MARTS / "mart_district_needs.csv", dtype={"leaid": str})
    cps = pd.read_csv(MARTS / "mart_state_cps.csv", dtype={"state_fips": str})

    for name, mart in (("pay_rent", pay), ("needs", needs)):
        assert mart["leaid"].is_unique, f"{name}: duplicate leaid"
        assert mart["leaid"].str.fullmatch(r"\d{7}").all(), f"{name}: malformed leaid"
        assert mart["state_abbr"].value_counts().to_dict() == EXPECTED, f"{name}: district count"
    assert set(pay["leaid"]) == set(needs["leaid"]), "the two district marts cover different districts"
    required = ["enrollment", "teacher_fte", "pay_proxy", "spend_per_pupil", "locale_group"]
    assert pay[required].notna().all().all(), "district missing from CCD, EDGE or F-33"
    for col in ("child_poverty_pct", "rent_to_pay_pct"):
        assert pay[col].dropna().between(0, 1).all(), f"{col} is not a share"
    assert (pay["affordability_tier"] == "Not rated").equals(pay["low_reliability"])
    assert needs["suspension_rate"].between(0, 1).all()
    assert not cps.duplicated(["state_abbr", "group"]).any() and len(cps) == 8
    gaps = cps.dropna(subset="adjusted_gap_pct")
    assert (gaps["gap_ci_low"] < gaps["adjusted_gap_pct"]).all()
    assert (gaps["adjusted_gap_pct"] < gaps["gap_ci_high"]).all()
    shapes = boundary_ids()
    served = pd.read_csv(ROOT / "data" / "reference" / "served_places.csv", dtype=str)
    assert set(pay["leaid"]) <= shapes, "a district has no map polygon"
    assert set(served["leaid"]) <= set(pay["leaid"]) and set(served["geo_leaid"]) <= shapes
    # Quantico and Dahlgren are Defense Department school districts, outside this project.
    assert shapes - set(pay["leaid"]) - set(served["geo_leaid"]) == {"5100023", "5100022"}, "new unmatched polygon"

    lines = [f"Districts: {len(pay)} ({', '.join(f'{k} {v}' for k, v in EXPECTED.items())}); all mapped"]

    def listing(title: str, mart: pd.DataFrame, mask: pd.Series, cols: list[str]) -> None:
        lines.append(f"\n{title}: {mask.sum()}")
        if mask.any():
            lines.append(mart.loc[mask, ["district_name", *cols]].round(3).to_string(index=False))

    listing("Missing from ACS rent", pay, pay["median_rent_monthly"].isna(), [])
    listing("Rent too uncertain to rank (CV > 30%)", pay, pay["rent_unreliable"],
            ["median_rent_monthly", "moe_rent", "cv_rent"])
    listing("Teacher count contradicted by CRDC and by the prior year (not ranked)", pay,
            pay["teacher_fte_suspect"], ["teacher_fte", "crdc_teacher_fte", "prior_teacher_fte"])
    listing("Spending per pupil changed more than 25% in a year (left out of Q2 trends)", pay,
            pay["spend_suspect"], ["spend_per_pupil", "prior_spend_per_pupil"])
    listing("CRDC enrollment more than 10% off CCD", needs, needs["enrollment_mismatch"],
            ["enrollment", "crdc_enrollment"])
    listing("Counselor count differs more than 25% between CRDC and CCD (never a priority district)",
            needs, needs["counselor_data_conflict"], ["counselor_fte", "ccd_counselor_fte"])
    listing("No nurses reported", needs, needs["nurse_fte"].fillna(0) == 0, [])
    for col, (low, high) in PLAUSIBLE.items():
        listing(f"{col} outside {low:,}-{high:,}", pay, ~pay[col].between(low, high), [col])
    ranked = pay[~pay["low_reliability"] & (pay["state_abbr"] == "VA")]
    rho = ranked["rent_to_pay_pct"].corr(
        ranked["annual_rent"] / ranked["pay_proxy_teacher_only"], method="spearman")
    lines.append(f"\nVA ranking vs. a teacher-salary-only pay proxy: Spearman rho = {rho:.2f}")

    (MARTS / "qa_summary.txt").write_text("\n".join(lines) + "\n")
    print("\n".join(lines), "\n\nAll assertions passed")


if __name__ == "__main__":
    main()
