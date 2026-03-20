"""Fetch London temperature markets from the Polymarket Gamma API."""

import json
import logging
import re
from datetime import datetime

import requests

from db.database import init_db, executemany

logger = logging.getLogger(__name__)

GAMMA_URL = "https://gamma-api.polymarket.com/markets"
PAGE_SIZE = 100

# Regex patterns for parsing dates and bounds from titles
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

# Bound extraction patterns (order matters — try most specific first)
_BETWEEN_RE = re.compile(
    r"between\s+([-\d.]+)\s*(?:and|&)\s*([-\d.]+)", re.IGNORECASE
)
_ABOVE_GT_RE = re.compile(
    r"(?:above|over|greater than|>)\s*([-\d.]+)\s*(?:°C|degrees?|C)?",
    re.IGNORECASE,
)
_BELOW_LT_RE = re.compile(
    r"(?:below|under|less than|<)\s*([-\d.]+)\s*(?:°C|degrees?|C)?",
    re.IGNORECASE,
)
_RANGE_DASH_RE = re.compile(r"([-\d.]+)\s*[-–]\s*([-\d.]+)\s*°?C")
_GT_SYMBOL_RE = re.compile(r">\s*([-\d.]+)")
_LT_SYMBOL_RE = re.compile(r"<\s*([-\d.]+)")


def _is_london_temp_market(title: str) -> bool:
    t = title.lower()
    return "london" in t and any(k in t for k in ("temperature", "°c", "degrees"))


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
            # Try current year, then next year
            for yr in (datetime.now().year, datetime.now().year + 1):
                try:
                    return datetime(yr, month, day).date().isoformat()
                except ValueError:
                    continue

    # Fallback to API dates
    for d in (start_date, end_date):
        if d:
            # Truncate to date if it's a full datetime string
            try:
                return datetime.fromisoformat(d.replace("Z", "+00:00")).date().isoformat()
            except ValueError:
                return d[:10] if len(d) >= 10 else None
    return None


def _parse_bounds(title: str) -> tuple[float | None, float | None]:
    """Return (lower_bound, upper_bound) parsed from title, or (None, None)."""
    # "between X and Y"
    m = _BETWEEN_RE.search(title)
    if m:
        return float(m.group(1)), float(m.group(2))

    # "X-Y°C" range dash
    m = _RANGE_DASH_RE.search(title)
    if m:
        return float(m.group(1)), float(m.group(2))

    # "above/over/> X"
    m = _ABOVE_GT_RE.search(title) or _GT_SYMBOL_RE.search(title)
    if m:
        return float(m.group(1)), None

    # "below/under/< X"
    m = _BELOW_LT_RE.search(title) or _LT_SYMBOL_RE.search(title)
    if m:
        return None, float(m.group(1))

    return None, None


def _parse_outcome(market: dict) -> int | None:
    """Return 1 (Yes won), 0 (No won), or None (unresolved/unknown)."""
    if not market.get("resolved"):
        return None

    outcomes_raw = market.get("outcomes")
    outcome_prices_raw = market.get("outcomePrices")

    if not outcomes_raw or not outcome_prices_raw:
        return None

    try:
        outcomes = json.loads(outcomes_raw) if isinstance(outcomes_raw, str) else outcomes_raw
        prices = json.loads(outcome_prices_raw) if isinstance(outcome_prices_raw, str) else outcome_prices_raw
    except (json.JSONDecodeError, TypeError):
        return None

    try:
        # Find 'Yes' outcome
        yes_idx = next(
            (i for i, o in enumerate(outcomes) if str(o).lower() == "yes"), None
        )
        if yes_idx is not None and yes_idx < len(prices):
            yes_price = float(prices[yes_idx])
            if yes_price >= 0.99:
                return 1
            no_idx = next(
                (i for i, o in enumerate(outcomes) if str(o).lower() == "no"), None
            )
            if no_idx is not None and no_idx < len(prices):
                no_price = float(prices[no_idx])
                if no_price >= 0.99:
                    return 0
    except (ValueError, TypeError, StopIteration):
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

    all_markets: list[dict] = []

    # Fetch both active (open) and inactive (resolved/closed) markets.
    # Two passes are needed because the Gamma API's `active` param is exclusive.
    for active_flag in ("true", "false"):
        offset = 0
        while True:
            params = {
                "limit": PAGE_SIZE,
                "offset": offset,
                "order": "startDate",
                "ascending": "false",
                "active": active_flag,
            }
            try:
                resp = requests.get(GAMMA_URL, params=params, timeout=30)
            except requests.RequestException as exc:
                logger.warning(
                    "Polymarket request error (active=%s, offset=%d): %s",
                    active_flag, offset, exc,
                )
                break

            if not resp.ok:
                logger.warning(
                    "Polymarket HTTP %s (active=%s, offset=%d): %s",
                    resp.status_code, active_flag, offset, resp.text[:200],
                )
                break

            page = resp.json()
            if not isinstance(page, list):
                logger.warning("Unexpected Polymarket response type: %s", type(page))
                break

            all_markets.extend(page)
            if len(page) < PAGE_SIZE:
                break
            offset += PAGE_SIZE

    # Filter for London temperature markets
    london_markets = [
        m for m in all_markets
        if _is_london_temp_market(m.get("question", "") or m.get("title", ""))
    ]

    rows = []
    for m in london_markets:
        title = m.get("question") or m.get("title") or ""
        market_id = str(m.get("id", ""))
        target_date = _parse_target_date(
            title, m.get("startDate"), m.get("endDate")
        )
        lower_bound, upper_bound = _parse_bounds(title)
        close_price = _parse_close_price(m)
        volume_usd = _parse_volume(m)
        resolved = 1 if m.get("resolved") else 0
        outcome = _parse_outcome(m)

        rows.append((
            market_id,
            title,
            target_date,
            lower_bound,
            upper_bound,
            close_price,
            volume_usd,
            resolved,
            outcome,
        ))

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
