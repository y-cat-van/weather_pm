"""Fetch actual daily max temperatures for EGLC from Iowa State ASOS."""

import io
import logging
import warnings

import pandas as pd
import requests

from db.database import init_db, executemany

logger = logging.getLogger(__name__)

ASOS_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"


def fetch_asos(start_date: str, end_date: str) -> int:
    """Fetch EGLC actual max temps and upsert into actual_temps. Returns row count."""
    init_db()

    start = pd.Timestamp(start_date)
    end = pd.Timestamp(end_date)

    params = {
        "station": "EGLC",
        "data": "tmpf",
        "year1": start.year,
        "month1": start.month,
        "day1": start.day,
        "year2": end.year,
        "month2": end.month,
        "day2": end.day,
        "tz": "UTC",
        "format": "comma",
        "latlon": "no",
        "direct": "no",
    }

    resp = requests.get(ASOS_URL, params=params, timeout=60)
    if not resp.ok:
        logger.warning("ASOS request failed: %s %s", resp.status_code, resp.text[:200])
        resp.raise_for_status()

    # The API may return comment lines starting with '#'; skip them
    lines = [ln for ln in resp.text.splitlines() if not ln.startswith("#")]
    csv_text = "\n".join(lines)

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        df = pd.read_csv(io.StringIO(csv_text), na_values=["M", ""])

    # Keep only rows with a valid temperature reading
    df = df.dropna(subset=["tmpf"])
    df["tmpf"] = pd.to_numeric(df["tmpf"], errors="coerce")
    df = df.dropna(subset=["tmpf"])

    # Convert °F to °C
    df["max_temp_c"] = (df["tmpf"] - 32) * 5 / 9

    # Extract date from the 'valid' column (format: "YYYY-MM-DD HH:MM")
    df["date"] = pd.to_datetime(df["valid"], utc=True).dt.date.astype(str)

    # Compute daily max
    daily = df.groupby("date", as_index=False)["max_temp_c"].max()

    rows = list(zip(daily["date"], daily["max_temp_c"]))

    if rows:
        executemany(
            "INSERT OR REPLACE INTO actual_temps (date, max_temp_c) VALUES (?, ?)",
            rows,
        )

    return len(rows)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    count = fetch_asos("2024-01-01", "2024-01-07")
    print(f"Upserted {count} rows into actual_temps")
