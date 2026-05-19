"""Fetch today's forecast from Open-Meteo Historical Forecast API."""

import logging
from datetime import date, timedelta

import requests

from db.database import init_db, executemany

logger = logging.getLogger(__name__)

OPENMETEO_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"
PREVIOUS_RUNS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"
LONDON_LAT = 51.505   # EGLC London City Airport (East London, positive longitude)
LONDON_LON = 0.055    # matches Polymarket settlement station
MAX_LEAD_DAYS = 7
BACKFILL_LEAD_DAYS = [1, 2, 3, 5]   # lead_days=7 not supported by Previous Runs API
BACKFILL_CHUNK_DAYS = 90             # days per API request to keep payloads manageable


def fetch_today_forecasts() -> int:
    """Fetch today's forecast for the next MAX_LEAD_DAYS days and insert into forecast_temps.

    Each row stores (forecast_date=today, target_date=today+N, lead_days=N).
    Uses INSERT OR IGNORE so re-running on the same day is idempotent.
    Returns the number of rows inserted.
    """
    init_db()

    today = date.today()
    end = today + timedelta(days=MAX_LEAD_DAYS)

    params = {
        "latitude": LONDON_LAT,
        "longitude": LONDON_LON,
        "daily": "temperature_2m_max",
        "start_date": today.isoformat(),
        "end_date": end.isoformat(),
        "timezone": "UTC",
    }

    try:
        resp = requests.get(OPENMETEO_URL, params=params, timeout=30)
    except requests.RequestException as exc:
        logger.warning("Open-Meteo request error: %s", exc)
        return 0

    if not resp.ok:
        logger.warning("Open-Meteo HTTP %s: %s", resp.status_code, resp.text[:200])
        return 0

    data = resp.json()
    times = data.get("daily", {}).get("time", [])
    temps = data.get("daily", {}).get("temperature_2m_max", [])

    rows = []
    for t, v in zip(times, temps):
        if v is None:
            continue
        target = date.fromisoformat(t)
        lead = (target - today).days
        if lead >= 1:
            rows.append((today.isoformat(), t, lead, float(v)))

    if rows:
        executemany(
            """INSERT OR IGNORE INTO forecast_temps
               (forecast_date, target_date, lead_days, max_temp_c)
               VALUES (?, ?, ?, ?)""",
            rows,
        )

    return len(rows)


def fetch_historical_forecasts(start_date: str, end_date: str) -> int:
    """Backfill historical lead-day forecasts using the Open-Meteo Previous Runs API.

    For each target_date in [start_date, end_date], fetches what the model predicted
    1/2/3/5 days before that date and stores as forecast_temps rows.
    Data is generally available from 2024-01-01 onwards.
    Uses INSERT OR IGNORE so re-runs are safe.
    Returns total rows inserted.
    """
    init_db()

    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if start > end:
        return 0

    max_prev_day = 5
    hourly_vars = ",".join(
        f"temperature_2m_previous_day{n}" for n in range(1, max_prev_day + 1)
    )

    total_inserted = 0
    chunk_start = start

    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=BACKFILL_CHUNK_DAYS - 1), end)

        params = {
            "latitude": LONDON_LAT,
            "longitude": LONDON_LON,
            "hourly": hourly_vars,
            "start_date": chunk_start.isoformat(),
            "end_date": chunk_end.isoformat(),
            "timezone": "UTC",
        }

        try:
            resp = requests.get(PREVIOUS_RUNS_URL, params=params, timeout=60)
        except requests.RequestException as exc:
            logger.warning("Previous Runs API request error: %s", exc)
            chunk_start = chunk_end + timedelta(days=1)
            continue

        if not resp.ok:
            logger.warning(
                "Previous Runs API HTTP %s: %s", resp.status_code, resp.text[:200]
            )
            chunk_start = chunk_end + timedelta(days=1)
            continue

        hourly = resp.json().get("hourly", {})
        times = hourly.get("time", [])
        if not times:
            chunk_start = chunk_end + timedelta(days=1)
            continue

        # Group hour indices by date string ("YYYY-MM-DD")
        date_to_indices: dict[str, list[int]] = {}
        for i, ts in enumerate(times):
            date_to_indices.setdefault(ts[:10], []).append(i)

        rows = []
        for n in range(1, max_prev_day + 1):
            if n not in BACKFILL_LEAD_DAYS:
                continue
            values = hourly.get(f"temperature_2m_previous_day{n}", [])
            if not values:
                continue
            for target_date_str, indices in date_to_indices.items():
                day_vals = [
                    values[i]
                    for i in indices
                    if i < len(values) and values[i] is not None
                ]
                if not day_vals:
                    continue
                try:
                    forecast_dt = date.fromisoformat(target_date_str) - timedelta(days=n)
                except ValueError:
                    continue
                rows.append((
                    forecast_dt.isoformat(),
                    target_date_str,
                    n,
                    float(max(day_vals)),
                ))

        if rows:
            executemany(
                """INSERT OR IGNORE INTO forecast_temps
                   (forecast_date, target_date, lead_days, max_temp_c)
                   VALUES (?, ?, ?, ?)""",
                rows,
            )
            total_inserted += len(rows)

        chunk_start = chunk_end + timedelta(days=1)

    return total_inserted


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    count = fetch_today_forecasts()
    print(f"Inserted {count} rows into forecast_temps")
