"""Fetch London temperature markets from the Polymarket Gamma API."""

import json
import logging
import re
from datetime import datetime

import requests

from db.database import init_db, executemany

logger = logging.getLogger(__name__)

GAMMA_SEARCH_URL = "https://gamma-api.polymarket.com/public-search"
PAGE_SIZE = 50

# Regex patterns for parsing dates from event titles
_DATE_ISO_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_DATE_WORDS_RE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+(\d{1,2})(?:st|nd|rd|th)?"
    r"(?:[\s,]+(\d{4}))?",
    re.IGNORECASE,
)
_MONTH_MAP = {
    "january": 1, "february": 2, "march": 3, "april": 4,
    "may": 5, "june": 6, "july": 7, "august": 8,
    "september": 9, "october": 10, "november": 11, "december": 12,
}

# Bound extraction patterns for groupItemTitle (order matters — most specific first)
_RANGE_DASH_RE = re.compile(r"^([-\d.]+)\s*[-–]\s*([-\d.]+)\s*\xb0?([CF])?", re.IGNORECASE)
_OR_BELOW_RE = re.compile(r"^([-\d.]+)\s*\xb0?([CF])?\s+or\s+below", re.IGNORECASE)
_OR_HIGHER_RE = re.compile(r"^([-\d.]+)\s*\xb0?([CF])?\s+or\s+(?:higher|above)", re.IGNORECASE)
_SINGLE_VAL_RE = re.compile(r"^([-\d.]+)\s*\xb0?([CF])?$", re.IGNORECASE)


def _f_to_c(f: float) -> float:
    return round((f - 32) * 5 / 9, 1)


def _is_london_temp_event(title: str) -> bool:
    t = title.lower()
    return "london" in t and "temperature" in t


def _parse_target_date(title: str, start_date: str | None, end_date: str | None) -> str | None:
    # Try ISO date in title
    m = _DATE_ISO_RE.search(title)
    if m:
        return m.group(1)

    # Try "Month DD YYYY" or "Month DD" in title
    m = _DATE_WORDS_RE.search(title)
    if m:
        month_name = m.group(1).lower()
        day = int(m.group(2))
        year = int(m.group(3)) if m.group(3) else None
        month = _MONTH_MAP[month_name]
        if year:
            try:
                return datetime(year, month, day).date().isoformat()
            except ValueError:
                pass
        else:
            for yr in (datetime.now().year, datetime.now().year + 1):
                try:
                    return datetime(yr, month, day).date().isoformat()
                except ValueError:
                    continue

    # Fallback to API dates (prefer endDate for target date)
    for d in (end_date, start_date):
        if d:
            try:
                return datetime.fromisoformat(d.replace("Z", "+00:00")).date().isoformat()
            except ValueError:
                return d[:10] if len(d) >= 10 else None
    return None


def _parse_bounds(group_title: str) -> tuple[float | None, float | None]:
    """Parse (lower_bound, upper_bound) from groupItemTitle like '18\xb0C', '16-17\xb0C', '16\xb0C or below'.

    Converts Fahrenheit values to Celsius automatically.
    """
    t = group_title.strip()

    # "X-Y\xb0C" or "X-Y\xb0F" range
    m = _RANGE_DASH_RE.match(t)
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        unit = (m.group(3) or "C").upper()
        if unit == "F":
            return _f_to_c(lo), _f_to_c(hi)
        return lo, hi

    # "X\xb0C or below" / "X\xb0F or below"
    m = _OR_BELOW_RE.match(t)
    if m:
        val = float(m.group(1))
        unit = (m.group(2) or "C").upper()
        upper = _f_to_c(val) if unit == "F" else val
        return None, upper

    # "X\xb0C or higher" / "X\xb0F or higher"
    m = _OR_HIGHER_RE.match(t)
    if m:
        val = float(m.group(1))
        unit = (m.group(2) or "C").upper()
        lower = _f_to_c(val) if unit == "F" else val
        return lower, None

    # Single value "18\xb0C" or "18\xb0F"
    m = _SINGLE_VAL_RE.match(t)
    if m:
        val = float(m.group(1))
        unit = (m.group(2) or "C").upper()
        converted = _f_to_c(val) if unit == "F" else val
        return converted, converted

    return None, None


def _parse_outcome(market: dict) -> int | None:
    """Return 1 (Yes won), 0 (No won), or None (unresolved/unknown).

    negRisk markets settle with outcomePrices exactly ["1","0"] (Yes won) or ["0","1"] (No won).
    """
    if market.get("umaResolutionStatus") != "resolved":
        return None

    outcome_prices_raw = market.get("outcomePrices")
    if not outcome_prices_raw:
        return None

    try:
        prices = json.loads(outcome_prices_raw) if isinstance(outcome_prices_raw, str) else outcome_prices_raw
        if not prices:
            return None
        yes_price = float(prices[0])
        if yes_price >= 0.99:
            return 1
        no_price = float(prices[1]) if len(prices) > 1 else 0.0
        if no_price >= 0.99:
            return 0
    except (json.JSONDecodeError, ValueError, TypeError, IndexError):
        pass

    return None


def _parse_close_price(market: dict) -> float | None:
    raw = market.get("outcomePrices")
    if not raw:
        return None
    try:
        prices = json.loads(raw) if isinstance(raw, str) else raw
        return float(prices[0]) if prices else None
    except (json.JSONDecodeError, ValueError, TypeError, IndexError):
        return None


def _parse_volume(market: dict) -> float | None:
    for key in ("volumeNum", "volume"):
        val = market.get(key)
        if val is not None:
            try:
                return float(val)
            except (ValueError, TypeError):
                continue
    return None


def fetch_markets() -> int:
    """Fetch London temperature markets from Polymarket and upsert into markets. Returns row count."""
    init_db()

    rows = []
    page_num = 1

    while True:
        params = {
            "q": "London temperature",
            "limit_per_type": PAGE_SIZE,
            "keep_closed_markets": 1,
            "page": page_num,
        }
        try:
            resp = requests.get(GAMMA_SEARCH_URL, params=params, timeout=30)
        except requests.RequestException as exc:
            logger.warning("Polymarket request error (page=%d): %s", page_num, exc)
            break

        if not resp.ok:
            logger.warning(
                "Polymarket HTTP %s (page=%d): %s",
                resp.status_code, page_num, resp.text[:200],
            )
            break

        data = resp.json()
        if not isinstance(data, dict):
            logger.warning("Unexpected Polymarket response type: %s", type(data))
            break

        events = data.get("events", [])

        for event in events:
            event_title = event.get("title", "")
            if not _is_london_temp_event(event_title):
                continue

            target_date = _parse_target_date(
                event_title,
                event.get("startDate"),
                event.get("endDate"),
            )

            for market in event.get("markets", []):
                group_title = market.get("groupItemTitle") or ""
                lower_bound, upper_bound = _parse_bounds(group_title)

                resolved = 1 if (
                    market.get("umaResolutionStatus") == "resolved" or market.get("closed")
                ) else 0
                outcome = _parse_outcome(market)
                close_price = _parse_close_price(market)
                volume_usd = _parse_volume(market)

                title = market.get("question") or group_title

                rows.append((
                    str(market.get("id", "")),
                    title,
                    target_date,
                    lower_bound,
                    upper_bound,
                    close_price,
                    volume_usd,
                    resolved,
                    outcome,
                ))

        if not data.get("pagination", {}).get("hasMore"):
            break
        page_num += 1

    if rows:
        executemany(
            """INSERT OR REPLACE INTO markets
               (market_id, title, target_date, lower_bound, upper_bound,
                close_price, volume_usd, resolved, outcome)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            rows,
        )

    return len(rows)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    count = fetch_markets()
    print(f"Upserted {count} markets into markets table")
