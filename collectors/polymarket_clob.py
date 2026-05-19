"""
Polymarket 通用查价模块

典型用法：
    # 1. 从 URL 或 slug 找到 event
    slug = resolve_slug("https://polymarket.com/zh/sports/nba/nba-cle-det-2026-05-17")
    event = find_event(slug)

    # 2. 在 event 的 markets 里找目标子市场
    market = find_market_in_event(event["markets"], "moneyline")  # 或 "27", "spread -6.5" 等
    print(market["question"], market["outcomes"])

    # 3. 取某 outcome 的 token_id
    token_id = get_token_id(market, "Cleveland")  # 或 "Yes", "Over" 等

    # 4. 查历史价格
    from datetime import datetime, timezone, timedelta
    dt = datetime(2026, 5, 18, 8, 39, tzinfo=timezone(timedelta(hours=8)))
    result = get_price_at(token_id, dt)
    print(result["price"])  # 0~1 隐含概率
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

import requests

GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"

_session: Optional[requests.Session] = None


def _get_session() -> requests.Session:
    # SSL fix handled by collectors/__init__.py (truststore.inject_into_ssl)
    global _session
    if _session is None:
        _session = requests.Session()
    return _session


# ---------------------------------------------------------------------------
# 市场发现
# ---------------------------------------------------------------------------

def resolve_slug(url_or_slug: str) -> str:
    """
    从 Polymarket URL 提取 event-level slug（URL 最后路径段），或原样返回。

    Examples:
        "https://polymarket.com/zh/sports/nba/nba-cle-det-2026-05-17"
          → "nba-cle-det-2026-05-17"
        "nba-cle-det-2026-05-17"
          → "nba-cle-det-2026-05-17"
    """
    if url_or_slug.startswith("http"):
        path = urlparse(url_or_slug).path.rstrip("/")
        return path.split("/")[-1]
    return url_or_slug.strip("/")


def find_event(event_slug: str) -> dict:
    """
    用 event-level slug 查 Gamma API，返回完整 event dict（含 markets[]）。
    抛 ValueError 如果找不到。
    """
    s = _get_session()
    resp = s.get(
        f"{GAMMA_BASE}/events/keyset",
        params={"slug": event_slug, "limit": 100},
        timeout=15,
    )
    resp.raise_for_status()
    events = resp.json().get("events", [])

    for e in events:
        if e.get("slug") == event_slug:
            return e

    if events:
        found_slugs = [e.get("slug") for e in events[:3]]
        raise ValueError(
            f"Event slug {event_slug!r} not found. "
            f"Closest results: {found_slugs}"
        )
    raise ValueError(f"Event not found: slug={event_slug!r}")


def find_market_in_event(markets: list[dict], label: str) -> dict:
    """
    在 event 的 markets 列表中模糊匹配目标子市场。

    匹配优先级（均不区分大小写）：
    1. groupItemTitle 精确匹配
    2. groupItemTitle 包含 label
    3. question 包含 label
    4. slug 包含 label
    5. 特殊：label == "moneyline" → 返回 groupItemTitle 为空且 outcomes 为队名（非 Yes/No）的主市场

    找不到时打印所有可用 markets 供调试，抛 ValueError。
    """
    needle = label.lower().strip()

    # 特殊：moneyline → 优先返回全场主赛果市场（groupItemTitle 为空，outcomes 为队名）
    # 这类市场在 Polymarket 中 groupItemTitle 固定为空字符串
    if needle == "moneyline":
        for m in markets:
            gi = (m.get("groupItemTitle") or "").strip()
            if gi:
                continue
            outcomes_raw = m.get("outcomes", "[]")
            outcomes = json.loads(outcomes_raw) if isinstance(outcomes_raw, str) else outcomes_raw
            if outcomes and all(o.lower() not in ("yes", "no") for o in outcomes):
                return m

    # 1. groupItemTitle 精确匹配
    for m in markets:
        if (m.get("groupItemTitle") or "").lower().strip() == needle:
            return m

    # 2. groupItemTitle 包含
    for m in markets:
        if needle in (m.get("groupItemTitle") or "").lower():
            return m

    # 3. question 包含
    for m in markets:
        if needle in (m.get("question") or "").lower():
            return m

    # 4. slug 包含
    for m in markets:
        if needle in (m.get("slug") or "").lower():
            return m

    available = [
        f"  slug={m.get('slug', '?')}  groupItemTitle={m.get('groupItemTitle', '')!r:30s}  "
        f"q={( m.get('question') or '')[:60]}"
        for m in markets
    ]
    raise ValueError(
        f"No market matching {label!r}.\n"
        f"Available markets ({len(markets)}):\n" + "\n".join(available)
    )


def find_market(market_slug: str) -> dict:
    """
    用 market-level slug 直接查 Gamma API /markets?slug=。
    适用于已知具体子市场 slug 的场景（如 ...-27c）。
    抛 ValueError 如果找不到。
    """
    s = _get_session()
    resp = s.get(f"{GAMMA_BASE}/markets", params={"slug": market_slug}, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    markets = data if isinstance(data, list) else data.get("markets", [])

    for m in markets:
        if m.get("slug") == market_slug:
            return m

    raise ValueError(
        f"Market not found: slug={market_slug!r}. "
        f"For event-level slugs, use find_event() + find_market_in_event()."
    )


# ---------------------------------------------------------------------------
# Token 和价格
# ---------------------------------------------------------------------------

def get_token_id(market: dict, outcome_label: str = "Yes") -> str:
    """
    从 market 的 outcomes/clobTokenIds 中匹配 outcome_label，返回 token_id。
    支持部分匹配（大小写不敏感）。
    抛 ValueError 并列出所有可用 outcomes。
    """
    outcomes_raw = market.get("outcomes", "[]")
    clob_ids_raw = market.get("clobTokenIds", "[]")
    outcomes = json.loads(outcomes_raw) if isinstance(outcomes_raw, str) else outcomes_raw
    clob_ids = json.loads(clob_ids_raw) if isinstance(clob_ids_raw, str) else clob_ids_raw

    needle = outcome_label.lower().strip()

    # 精确匹配优先
    for label, token_id in zip(outcomes, clob_ids):
        if needle == str(label).lower():
            return token_id

    # 部分匹配
    for label, token_id in zip(outcomes, clob_ids):
        if needle in str(label).lower():
            return token_id

    raise ValueError(
        f"Outcome {outcome_label!r} not found. "
        f"Available outcomes: {outcomes}"
    )


def get_price_at(token_id: str, dt: datetime) -> dict:
    """
    查 CLOB API /prices-history，返回 dt 时刻附近的价格。
    先尝试 ±5 分钟，无数据则扩展到 ±30 分钟。

    返回:
        {
            "token_id": str,
            "timestamp": int,       # 最近数据点的 unix 时间
            "price": float,         # 0~1，隐含概率
            "source": "prices_history",
            "all_points": int,
        }
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = int(dt.timestamp())

    for window_min in (5, 30):
        result = _query_prices_history(token_id, ts - window_min * 60, ts + window_min * 60, ts)
        if result is not None:
            return result

    return {
        "token_id": token_id,
        "timestamp": None,
        "price": None,
        "source": "prices_history",
        "error": f"No price data within ±30 min of {dt.isoformat()}",
    }


def get_current_price(token_id: str) -> dict:
    """
    查 CLOB API /price，返回当前价格（best bid 方向）。
    适合活跃市场的现价，不适合历史查询。
    """
    s = _get_session()
    resp = s.get(
        f"{CLOB_BASE}/price",
        params={"token_id": token_id, "side": "buy"},
        timeout=10,
    )
    resp.raise_for_status()
    return {
        "token_id": token_id,
        "price": float(resp.json().get("price", 0)),
        "source": "clob_price",
    }


def _query_prices_history(
    token_id: str, start_ts: int, end_ts: int, target_ts: int
) -> Optional[dict]:
    s = _get_session()
    resp = s.get(
        f"{CLOB_BASE}/prices-history",
        params={
            "market": token_id,
            "startTs": start_ts,
            "endTs": end_ts,
            "fidelity": 1,
        },
        timeout=15,
    )
    resp.raise_for_status()
    history = resp.json().get("history", [])
    if not history:
        return None

    closest = min(history, key=lambda p: abs(p["t"] - target_ts))
    return {
        "token_id": token_id,
        "timestamp": closest["t"],
        "price": closest["p"],
        "source": "prices_history",
        "all_points": len(history),
    }
