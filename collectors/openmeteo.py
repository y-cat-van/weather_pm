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
LEAD_DAYS_RANGE = range(1, 8)  # 1..7 inclusive
SLEEP_BETWEEN_REQUESTS = 0.1


def _fetch_single_forecast(forecast_date: date, target_date: date) -> float | None:
    """Fetch the forecast issued on forecast_date for target_date. Returns max_temp_c or None."""
    fd_str = forecast_date.isoformat()
    params = {
        "latitude": LONDON_LAT,
        "longitude": LONDON_LON,
        "daily": "temperature_2m_max",
        "start_date": fd_str,
        "end_date": target_date.isoformat(),
        "timezone": "UTC",
    }

    try:
        resp = requests.get(OPENMETEO_URL, params=params, timeout=30)
    except requests.RequestException as exc:
        logger.warning("Open-Meteo request error for forecast_date=%s: %s", fd_str, exc)
        return None

    if not resp.ok:
        logger.warning(
            "Open-Meteo HTTP %s for forecast_date=%s: %s",
            resp.status_code,
            fd_str,
            resp.text[:200],
        )
        return None

    data = resp.json()
    times = data.get("daily", {}).get("time", [])
    temps = data.get("daily", {}).get("temperature_2m_max", [])

    target_str = target_date.isoformat()
    # The forecast issued on forecast_date covers multiple future days.
    # We need the value for target_date.
    if target_str in times:
        idx = times.index(target_str)
        val = temps[idx]
        return float(val) if val is not None else None

    # If the target_date is not within the forecast window (shouldn't happen for 7-day
    # lead), return None.
    logger.warning(
        "target_date %s not found in forecast issued on %s", target_str, fd_str
    )
    return None


def fetch_forecasts(start_date: str, end_date: str) -> int:
    """Fetch Open-Meteo historical forecasts and upsert into forecast_temps. Returns row count."""
    init_db()

    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)

    rows = []
    current = start
    while current <= end:
        for lead in LEAD_DAYS_RANGE:
            forecast_date = current - timedelta(days=lead)
            max_temp_c = _fetch_single_forecast(forecast_date, current)
            if max_temp_c is not None:
                rows.append(
                    (forecast_date.isoformat(), current.isoformat(), lead, max_temp_c)
                )
            time.sleep(SLEEP_BETWEEN_REQUESTS)
        current += timedelta(days=1)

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
