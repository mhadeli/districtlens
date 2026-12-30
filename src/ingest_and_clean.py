"""Download the raw federal files, then run sql/*.sql to build the marts.

    uv run src/ingest_and_clean.py            # download what is missing, build marts
    uv run src/ingest_and_clean.py --no-cps   # skip the ~7 GB CPS stream (Tab 3)

Year alignment: F-33 FY2024 = school year 2023-24, the latest year in which F-33, CCD,
EDGE, ACS 5-Year (2020-2024), CRDC and the boundary files all exist.
"""

import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import pandas as pd
import requests
from urllib3.exceptions import HTTPError

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
MARTS = ROOT / "data" / "marts"

NCES = "https://nces.ed.gov"
CENSUS = "https://www2.census.gov"
ACS = f"{CENSUS}/programs-surveys/acs/summary_file/2024/table-based-SF/data/5YRData"
CPS = f"{CENSUS}/programs-surveys/cps/datasets"

FILES = [
    f"{NCES}/ccd/Data/zip/ccd_lea_029_2324_w_1a_073124.zip",  # directory
    f"{NCES}/ccd/Data/zip/ccd_lea_052_2324_l_1a_073124.zip",  # membership
    f"{NCES}/ccd/Data/zip/ccd_lea_059_2324_l_1a_073124.zip",  # staff
    f"{NCES}/ccd/Data/txt/sdf24_1a.txt",  # F-33 finance
    f"{NCES}/programs/edge/data/EDGE_GEOCODE_PUBLICLEA_2324.zip",  # locale, metro
    # The Census API now needs a key; these ACS summary files hold the same tables without one.
    f"{ACS}/acsdt5y2024-b25064.dat",  # median gross rent
    f"{ACS}/acsdt5y2024-b19013.dat",  # median household income
    f"{ACS}/acsdt5y2024-b17020.dat",  # poverty by age
    f"{ACS}/acsdt5y2024-b25003.dat",  # owner and renter households (weights)
    *(f"{CENSUS}/geo/tiger/GENZ2024/shp/cb_2024_{s}_unsd_500k.zip" for s in (11, 24, 51)),
    f"{CENSUS}/geo/tiger/GENZ2024/shp/cb_2024_51_elsd_500k.zip",  # Lexington City (K-8)
    # Prior year, used only to catch reporting errors in the current year.
    f"{NCES}/ccd/data/zip/ccd_lea_059_2223_l_1a_083023.zip",
    f"{NCES}/ccd/Data/zip/sdf23_2a.zip",
    "https://civilrightsdata.ed.gov/assets/ocr/docs/2023-24-crdc-data.zip",
]
# Only these members are unpacked; the CRDC and CCD zips hold far more than we use.
EXTRACT = (".csv", ".txt", ".TXT", ".shp", ".shx", ".dbf", ".prj", ".cpg")
CRDC_KEEP = ("SCH/School Support.csv", "SCH/Enrollment.csv", "SCH/Suspensions.csv")

# Latest 60 months. October 2025 was never collected (federal shutdown), so 59 files.
CPS_MONTHS = [m for m in pd.period_range("2021-12", "2026-11", freq="M") if str(m) != "2025-10"]
CPS_COLUMNS = (
    "HRHHID HRHHID2 HRYEAR4 HRMONTH HRMIS GESTFIPS PRTAGE PESEX PTDTRACE PEHSPNON PEEDUCA PRFTLF "
    "PRERELG PEIO1COW PTIO1OCD PTERNWA PTWK PRWERNAL PEERNLAB PEERNCOV PWORWGT"
).split()


def retry(fetch, item) -> None:
    """A dropped connection (a laptop going to sleep, say) restarts that file, not the whole run."""
    for attempt in range(3):
        try:
            return fetch(item)
        except (requests.RequestException, HTTPError) as e:  # raw streams raise urllib3's own errors
            if attempt == 2:
                raise
            print("retrying", item, type(e).__name__, flush=True)


def download(url: str) -> None:
    path = RAW / url.rsplit("/", 1)[1]
    if not path.exists():
        print("downloading", path.name, flush=True)
        part = path.with_name(path.name + ".part")
        with requests.get(url, stream=True, timeout=120) as r:
            r.raise_for_status()
            with part.open("wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        part.rename(path)  # an interrupted download never looks complete
    if path.suffix == ".zip":
        out = RAW / path.stem
        if not out.exists():
            with zipfile.ZipFile(path) as z:
                names = [n for n in z.namelist() if n.endswith(EXTRACT)]
                if "crdc" in path.name:
                    names = [n for n in names if n in CRDC_KEEP]
                z.extractall(out, names)


def download_cps(month: pd.Period) -> None:
    """Stream one month, keeping only earner records and CPS_COLUMNS (120 MB -> about 1 MB)."""
    path = RAW / "cps" / f"{month}.csv"
    if path.exists():
        return
    url = f"{CPS}/{month.year}/basic/{month.strftime('%b%y').lower()}pub.csv"
    kept = []
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        r.raw.decode_content = True
        for chunk in pd.read_csv(
            r.raw, dtype=str, chunksize=50_000, usecols=lambda c: c.upper() in CPS_COLUMNS
        ):
            chunk.columns = chunk.columns.str.upper()
            if month == pd.Period("2024-05"):
                chunk["PTWK"] = pd.NA  # this month was published without the top-code flag
            kept.append(chunk.loc[chunk["PRERELG"].str.strip() == "1", CPS_COLUMNS])
    part = path.with_suffix(".part")
    pd.concat(kept).to_csv(part, index=False)
    part.rename(path)
    print("cps", month, flush=True)


def build_marts(scripts: list[str]) -> None:
    con = duckdb.connect()
    con.execute(f"SET file_search_path = '{ROOT}'")
    for name in scripts:
        con.execute((ROOT / "sql" / name).read_text())
    for (table,) in con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE table_name LIKE 'mart_%'"
    ).fetchall():
        con.sql(f"SELECT * FROM {table} ORDER BY ALL").write_csv(str(MARTS / f"{table}.csv"))
        print("wrote", table)


if __name__ == "__main__":
    (RAW / "cps").mkdir(parents=True, exist_ok=True)
    MARTS.mkdir(parents=True, exist_ok=True)
    for url in FILES:
        retry(download, url)
    build_marts(
        ["01_district_crosswalk.sql", "02_mart_district_pay_rent.sql", "03_mart_district_needs.sql"]
    )
    if "--no-cps" not in sys.argv:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda month: retry(download_cps, month), CPS_MONTHS))
        import pay_gap  # needs the CPS files

        pay_gap.build()
