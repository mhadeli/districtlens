"""Q4: teacher weekly pay gap vs. comparable college graduates, from CPS earnings microdata.

Writes data/marts/mart_state_cps.csv, one row per state (+ US) x group.
Run by ingest_and_clean.py, or alone once data/raw/cps/ is filled.
"""

from pathlib import Path

import numpy as np
import pandas as pd
import requests
import statsmodels.formula.api as smf

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
STATES = {51: "VA", 24: "MD", 11: "DC"}
MIN_TEACHERS = 50  # unweighted; below this an estimate is suppressed
BARGAINING = {  # context label, not an estimate
    "VA": "Local opt-in since May 2021",
    "MD": "Required by state law",
    "DC": "Permitted by DC law",
    "US": "Varies by state",
}


def load_cpi() -> pd.Series:
    """CPI-U, not seasonally adjusted, monthly (cached; the open BLS API allows 25 calls a day)."""
    path = RAW / "cpi_u.csv"
    if not path.exists():
        # Must be a POST: the GET form ignores the years and returns only the last three.
        r = requests.post(
            "https://api.bls.gov/publicAPI/v1/timeseries/data/",
            json={"seriesid": ["CUUR0000SA0"], "startyear": "2021", "endyear": "2026"},
            timeout=60,
        )
        r.raise_for_status()
        rows = r.json()["Results"]["series"][0]["data"]
        cpi = pd.DataFrame(
            [(f"{x['year']}-{x['period'][1:]}", x["value"]) for x in rows if x["period"] != "M13"],
            columns=["month", "cpi"],
        )
        cpi[pd.to_numeric(cpi["cpi"], errors="coerce").notna()].to_csv(path, index=False)
    return pd.read_csv(path, index_col="month")["cpi"]


def load_sample() -> pd.DataFrame:
    files = sorted((RAW / "cps").glob("*.csv"))
    ids = {"HRHHID": str, "HRHHID2": str}
    d = pd.concat(pd.read_csv(f, dtype=ids).assign(month=f.stem) for f in files)
    d["earn"] = d["PTERNWA"] / 100  # two implied decimals
    d["weight"] = d["PWORWGT"] / 10_000  # four implied decimals
    d = d[
        d["PRTAGE"].between(25, 64)
        & (d["PEEDUCA"] >= 43)  # bachelor's or higher
        & (d["PRFTLF"] == 1)  # full time
        & d["PEIO1COW"].between(1, 5)  # wage and salary; drops self-employed
        & (d["earn"] >= 100)  # full-time pay below $100 a week is a data error
        & (d["weight"] > 0)
        # Earnings Census filled in ignore occupation, which would shrink the gap artificially.
        & (d["PRWERNAL"] != 1)
    ].copy()
    d["teacher"] = (d["PTIO1OCD"].between(2300, 2330) & d["PEIO1COW"].isin([2, 3])).astype(int)
    d["log_earn"] = np.log(d["earn"])
    d["race"] = np.select(
        [d["PEHSPNON"] == 1, d["PTDTRACE"] == 1, d["PTDTRACE"] == 2, d["PTDTRACE"] == 4],
        ["Hispanic", "White", "Black", "Asian"],
        "Other",
    )
    cpi = load_cpi()
    latest = min(cpi.index.max(), d["month"].max())
    d["real_earn"] = d["earn"] * cpi[latest] / d["month"].map(cpi)
    assert d["real_earn"].notna().all(), "CPI is missing for some CPS months"
    # The same person is interviewed twice a year apart, so errors are clustered by household.
    d["household"] = pd.factorize(d["HRHHID"] + d["HRHHID2"])[0]
    return d


def weighted_quantile(x: pd.Series, w: pd.Series, q: float) -> float:
    order = np.argsort(x.to_numpy())
    cum = w.to_numpy()[order].cumsum()
    return float(x.to_numpy()[order][np.searchsorted(cum, cum[-1] * q)])


def pay_gap(d: pd.DataFrame) -> dict:
    fit = smf.wls(
        "log_earn ~ teacher + PRTAGE + I(PRTAGE**2) + C(PESEX) + C(race) + C(PEEDUCA) + C(HRYEAR4)",
        data=d,
        weights=d["weight"],
    ).fit(cov_type="cluster", cov_kwds={"groups": d["household"]})
    low, high = fit.conf_int().loc["teacher"]
    return {
        "adjusted_gap_pct": np.expm1(fit.params["teacher"]),
        "gap_ci_low": np.expm1(low),
        "gap_ci_high": np.expm1(high),
    }


def build() -> None:
    sample = load_sample()
    rows = []
    for state in [*STATES.values(), "US"]:
        fips = {v: k for k, v in STATES.items()}.get(state)
        d = sample if state == "US" else sample[sample["GESTFIPS"] == fips]
        enough = d["teacher"].sum() >= MIN_TEACHERS
        for is_teacher, group in ((1, "Teachers"), (0, "Other college graduates")):
            g = d[d["teacher"] == is_teacher]
            covered = (g["PEERNLAB"] == 1) | (g["PEERNCOV"] == 1)
            show = enough or not is_teacher
            rows.append(
                {
                    "state_fips": f"{fips:02d}" if fips else "00",
                    "state_abbr": state,
                    "group": group,
                    "n_unweighted": len(g),
                    **{
                        name: weighted_quantile(g["real_earn"], g["weight"], q) if show else np.nan
                        for name, q in (("p25_weekly_earnings", 0.25), ("median_weekly_earnings", 0.5),
                                        ("p75_weekly_earnings", 0.75))
                    },
                    "union_coverage_pct": np.average(covered, weights=g["weight"]) if show else np.nan,
                    "topcoded_pct": np.average(g["PTWK"].fillna(0) == 1, weights=g["weight"]),
                    **(pay_gap(d) if is_teacher and enough else {}),
                    "bargaining_law": BARGAINING[state],
                    "period": f"{sample['month'].min()} to {sample['month'].max()}",
                }
            )
    out = ROOT / "data" / "marts" / "mart_state_cps.csv"
    pd.DataFrame(rows).to_csv(out, index=False)
    print("wrote mart_state_cps")


if __name__ == "__main__":
    build()
