from datetime import date, timedelta

from db.database import init_db, query_df


def run_backtest(lead_days: int) -> dict:
    """
    Run backtest for a given forecast lead_days.

    For each resolved market with a non-NULL outcome:
      1. Find the forecast issued lead_days before the target_date.
      2. Predict YES if forecast temp is within [lower_bound, upper_bound], else NO.
      3. Simulate a $100 bet on the prediction at the market close_price.
      4. Return summary metrics and per-trade details.
    """
    init_db()

    markets_df = query_df(
        """
        SELECT market_id, target_date, lower_bound, upper_bound,
               close_price, outcome
        FROM markets
        WHERE resolved = 1
          AND outcome IS NOT NULL
          AND lower_bound IS NOT NULL
          AND upper_bound IS NOT NULL
          AND close_price IS NOT NULL
          AND close_price != 0
        """
    )

    if markets_df.empty:
        return {
            "lead_days": lead_days,
            "n_trades": 0,
            "accuracy": 0.0,
            "total_pnl": 0.0,
            "win_rate": 0.0,
            "trades": [],
        }

    forecasts_df = query_df(
        """
        SELECT forecast_date, target_date, max_temp_c
        FROM forecast_temps
        WHERE lead_days = ?
        """,
        (lead_days,),
    )

    # Index forecasts by (forecast_date, target_date) for fast lookup.
    # We need forecast_date == target_date - lead_days.
    forecast_lookup: dict[tuple[str, str], float] = {}
    for _, row in forecasts_df.iterrows():
        key = (row["forecast_date"], row["target_date"])
        forecast_lookup[key] = row["max_temp_c"]

    trades = []

    for _, market in markets_df.iterrows():
        target_date_str: str = market["target_date"]
        try:
            target_dt = date.fromisoformat(target_date_str)
        except (ValueError, TypeError):
            continue

        forecast_dt = target_dt - timedelta(days=lead_days)
        forecast_date_str = forecast_dt.isoformat()

        key = (forecast_date_str, target_date_str)
        if key not in forecast_lookup:
            continue

        forecast_temp: float = forecast_lookup[key]
        lower: float = float(market["lower_bound"])
        upper: float = float(market["upper_bound"])
        close_price: float = float(market["close_price"])
        outcome: int = int(market["outcome"])

        # Guard against degenerate prices that would cause division by zero.
        if close_price <= 0 or close_price >= 1:
            continue

        prediction = "YES" if lower <= forecast_temp <= upper else "NO"
        correct = (prediction == "YES" and outcome == 1) or (
            prediction == "NO" and outcome == 0
        )

        if prediction == "YES":
            # Bet $100 on YES at price close_price.
            pnl = (100.0 / close_price - 100.0) if outcome == 1 else -100.0
        else:
            # Bet $100 on NO at price (1 - close_price).
            no_price = 1.0 - close_price
            pnl = (100.0 / no_price - 100.0) if outcome == 0 else -100.0

        trades.append(
            {
                "market_id": market["market_id"],
                "target_date": target_date_str,
                "forecast_temp": forecast_temp,
                "lower_bound": lower,
                "upper_bound": upper,
                "prediction": prediction,
                "outcome": outcome,
                "correct": correct,
                "close_price": close_price,
                "pnl": pnl,
            }
        )

    n_trades = len(trades)
    if n_trades == 0:
        return {
            "lead_days": lead_days,
            "n_trades": 0,
            "accuracy": 0.0,
            "total_pnl": 0.0,
            "win_rate": 0.0,
            "trades": [],
        }

    accuracy = sum(1 for t in trades if t["correct"]) / n_trades
    total_pnl = sum(t["pnl"] for t in trades)
    win_rate = sum(1 for t in trades if t["pnl"] > 0) / n_trades

    return {
        "lead_days": lead_days,
        "n_trades": n_trades,
        "accuracy": accuracy,
        "total_pnl": total_pnl,
        "win_rate": win_rate,
        "trades": trades,
    }


def run_all_backtests() -> list[dict]:
    """Run backtest for lead_days in [1, 2, 3, 5, 7] and return list of summary dicts."""
    return [run_backtest(n) for n in [1, 2, 3, 5, 7]]
