"""Fetch historical forecast data from Open-Meteo Historical Forecast API."""

import logging
import time
from datetime import date, timedelta

import requests

from db.database import init_db, executemany

logger = logging.getLogger(__name__)

OPENMETEO_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
LONDON_LAT = 51.5074
LONDON_LON = -0.1278
MAX_LEAD_DAYS = 7
SLEEP_BETWEEN_REQUESTS = 0.1


def _fetch_forecast_window(forecast_date: date) -> dict[str, float]:
    """
    Fetch the forecast issued on forecast_date for the next MAX_LEAD_DAYS days.
    Returns {target_date_iso: max_temp_c} for all days in the window.
    """
    fd_str = forecast_date.isoformat()
    end_str = (forecast_date + timedelta(days=MAX_LEAD_DAYS)).isoformat()
    params = {
        "latitude": LONDON_LAT,
        "longitude": LONDON_LON,
        "daily": "temperature_2m_max",
        "start_date": fd_str,
        "end_date": end_str,
        "timezone": "UTC",
    }

    try:
        resp = requests.get(OPENMETEO_URL, params=params, timeout=30)
    except requests.RequestException as exc:
        logger.warning("Open-Meteo request error for forecast_date=%s: %s", fd_str, exc)
        return {}

    if not resp.ok:
        logger.warning(
            "Open-Meteo HTTP %s for forecast_date=%s: %s",
            resp.status_code,
            fd_str,
            resp.text[:200],
        )
        return {}

    data = resp.json()
    times = data.get("daily", {}).get("time", [])
    temps = data.get("daily", {}).get("temperature_2m_max", [])

    return {
        t: float(v)
        for t, v in zip(times, temps)
        if v is not None
    }


def fetch_forecasts(start_date: str, end_date: str) -> int:
    """Fetch Open-Meteo historical forecasts and upsert into forecast_temps. Returns row count."""
    init_db()

    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)

    # For each unique forecast_date (= target_date - lead for lead in 1..MAX_LEAD_DAYS),
    # make one API call covering all target days in its window.  This is O(N) calls
    # instead of O(N * MAX_LEAD_DAYS).
    forecast_dates = sorted({
        current - timedelta(days=lead)
        for current in (start + timedelta(days=i) for i in range((end - start).days + 1))
        for lead in range(1, MAX_LEAD_DAYS + 1)
    })

    rows = []
    for forecast_date in forecast_dates:
        window = _fetch_forecast_window(forecast_date)
        if not window:
            time.sleep(SLEEP_BETWEEN_REQUESTS)
            continue

        current = start
        while current <= end:
            target_str = current.isoformat()
            lead = (current - forecast_date).days
            if 1 <= lead <= MAX_LEAD_DAYS and target_str in window:
                rows.append((
                    forecast_date.isoformat(),
                    target_str,
                    lead,
                    window[target_str],
                ))
            current += timedelta(days=1)

        time.sleep(SLEEP_BETWEEN_REQUESTS)

    if rows:
        executemany(
            """INSERT OR IGNORE INTO forecast_temps
               (forecast_date, target_date, lead_days, max_temp_c)
               VALUES (?, ?, ?, ?)""",
            rows,
        )

    return len(rows)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    count = fetch_forecasts("2024-01-01", "2024-01-03")
    print(f"Upserted {count} rows into forecast_temps")
