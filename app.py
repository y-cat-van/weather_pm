from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from backtester.engine import run_all_backtests
from collectors.asos import fetch_asos
from collectors.openmeteo import fetch_today_forecasts, fetch_historical_forecasts
from collectors.polymarket import fetch_markets
from db.database import init_db, query_df

# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------
st.set_page_config(page_title="Weather PM", layout="wide")
if "db_initialised" not in st.session_state:
    init_db()
    st.session_state["db_initialised"] = True

# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------
page = st.sidebar.selectbox(
    "Page",
    ["Data Overview", "Forecast vs Actual", "Backtest Results", "Current Signals"],
)

st.sidebar.header("Data Update")
start_date = st.sidebar.date_input("Start date", value=date.today() - timedelta(days=90))
end_date = st.sidebar.date_input("End date", value=date.today())

if st.sidebar.button("Fetch Actual Temps (ASOS)"):
    with st.spinner("Fetching ASOS data..."):
        n = fetch_asos(start_date.isoformat(), end_date.isoformat())
    st.sidebar.success(f"Upserted {n} rows")
    st.cache_data.clear()

if st.sidebar.button("Collect Today's Forecasts (Open-Meteo)"):
    with st.spinner("Fetching Open-Meteo data..."):
        n = fetch_today_forecasts()
    st.sidebar.success(f"Inserted {n} rows")
    st.cache_data.clear()

if st.sidebar.button("Fetch Markets (Polymarket)"):
    with st.spinner("Fetching Polymarket data..."):
        n = fetch_markets()
    st.sidebar.success(f"Upserted {n} markets")
    st.cache_data.clear()

if st.sidebar.button("Backfill Forecasts (Previous Runs)"):
    with st.spinner("Backfilling historical forecasts (lead 1–5d)..."):
        n = fetch_historical_forecasts(start_date.isoformat(), end_date.isoformat())
    st.sidebar.success(f"Inserted {n} rows (lead 1–5d)")
    st.cache_data.clear()

# ---------------------------------------------------------------------------
# Helper: cached data loaders
# ---------------------------------------------------------------------------

@st.cache_data
def load_actual_temps(start: str, end: str) -> pd.DataFrame:
    return query_df(
        "SELECT * FROM actual_temps WHERE date BETWEEN ? AND ? ORDER BY date",
        (start, end),
    )


@st.cache_data
def load_forecast_temps(start: str, end: str, lead_days_filter: tuple) -> pd.DataFrame:
    df = query_df(
        "SELECT * FROM forecast_temps WHERE target_date BETWEEN ? AND ? ORDER BY target_date, lead_days",
        (start, end),
    )
    if not df.empty and lead_days_filter:
        df = df[df["lead_days"].isin(lead_days_filter)]
    return df


@st.cache_data
def load_markets(resolved_filter: str) -> pd.DataFrame:
    if resolved_filter == "Open":
        return query_df("SELECT * FROM markets WHERE resolved = 0 ORDER BY target_date")
    elif resolved_filter == "Resolved":
        return query_df("SELECT * FROM markets WHERE resolved = 1 ORDER BY target_date")
    else:
        return query_df("SELECT * FROM markets ORDER BY target_date")


@st.cache_data
def load_forecast_chart_data(start: str, end: str) -> pd.DataFrame:
    return query_df(
        """
        SELECT target_date, lead_days, max_temp_c
        FROM forecast_temps
        WHERE target_date BETWEEN ? AND ?
        ORDER BY target_date, lead_days
        """,
        (start, end),
    )


@st.cache_data
def load_actual_chart_data(start: str, end: str) -> pd.DataFrame:
    return query_df(
        """
        SELECT date, max_temp_c
        FROM actual_temps
        WHERE date BETWEEN ? AND ?
        ORDER BY date
        """,
        (start, end),
    )


@st.cache_data
def load_backtests() -> list:
    return run_all_backtests()


@st.cache_data
def load_signals():
    open_markets = query_df(
        "SELECT * FROM markets WHERE resolved = 0 ORDER BY target_date"
    )
    if open_markets.empty:
        return open_markets, pd.DataFrame()

    # Fetch all forecasts for open market target dates in one query
    # (smallest lead_days = most recently issued forecast)
    forecasts = query_df(
        """
        SELECT target_date, lead_days, max_temp_c
        FROM forecast_temps
        WHERE target_date IN (
            SELECT DISTINCT target_date FROM markets WHERE resolved = 0
        )
        ORDER BY target_date, lead_days ASC
        """
    )
    # Keep only the best (smallest lead_days) forecast per target_date
    best_forecasts = forecasts.drop_duplicates(subset=["target_date"], keep="first")
    return open_markets, best_forecasts


# ---------------------------------------------------------------------------
# Page 1: Data Overview
# ---------------------------------------------------------------------------
if page == "Data Overview":
    st.title("Data Overview")

    # --- Actual Temps ---
    st.subheader("Actual Temperatures")
    col1, col2 = st.columns(2)
    with col1:
        at_start = st.date_input("From", value=date.today() - timedelta(days=90), key="at_start")
    with col2:
        at_end = st.date_input("To", value=date.today(), key="at_end")

    actual_df = load_actual_temps(at_start.isoformat(), at_end.isoformat())
    st.write(f"Rows: {len(actual_df)}")
    st.dataframe(actual_df, use_container_width=True)

    st.divider()

    # --- Forecast Temps ---
    st.subheader("Forecast Temperatures")
    col3, col4, col5 = st.columns(3)
    with col3:
        ft_start = st.date_input("From", value=date.today() - timedelta(days=90), key="ft_start")
    with col4:
        ft_end = st.date_input("To", value=date.today(), key="ft_end")
    with col5:
        all_lead = [1, 2, 3, 5, 7]
        selected_lead = st.multiselect("Lead days", options=all_lead, default=all_lead)

    forecast_df = load_forecast_temps(ft_start.isoformat(), ft_end.isoformat(), tuple(selected_lead))
    st.write(f"Rows: {len(forecast_df)}")
    st.dataframe(forecast_df, use_container_width=True)

    st.divider()

    # --- Markets ---
    st.subheader("Markets")
    resolved_filter = st.selectbox("Status", ["All", "Open", "Resolved"])
    markets_df = load_markets(resolved_filter)
    st.write(f"Rows: {len(markets_df)}")
    st.dataframe(markets_df, use_container_width=True)

# ---------------------------------------------------------------------------
# Page 2: Forecast vs Actual
# ---------------------------------------------------------------------------
elif page == "Forecast vs Actual":
    st.title("Forecast vs Actual Temperatures")

    actuals = load_actual_chart_data(start_date.isoformat(), end_date.isoformat())
    forecasts = load_forecast_chart_data(start_date.isoformat(), end_date.isoformat())

    if actuals.empty and forecasts.empty:
        st.info("No data yet. Use the sidebar to fetch data.")
    else:
        fig = go.Figure()

        if not actuals.empty:
            fig.add_trace(
                go.Scatter(
                    x=actuals["date"],
                    y=actuals["max_temp_c"],
                    mode="lines+markers",
                    name="Actual",
                    line=dict(width=2, color="black"),
                )
            )

        if not forecasts.empty:
            colors = {1: "blue", 2: "green", 3: "orange", 5: "red", 7: "purple"}
            for ld in sorted(forecasts["lead_days"].unique()):
                subset = forecasts[forecasts["lead_days"] == ld]
                fig.add_trace(
                    go.Scatter(
                        x=subset["target_date"],
                        y=subset["max_temp_c"],
                        mode="lines",
                        name=f"Forecast (lead {ld}d)",
                        line=dict(dash="dash", color=colors.get(ld)),
                    )
                )

        fig.update_layout(
            xaxis_title="Date",
            yaxis_title="Max Temperature (°C)",
            legend_title="Series",
            hovermode="x unified",
        )
        st.plotly_chart(fig, use_container_width=True)

# ---------------------------------------------------------------------------
# Page 3: Backtest Results
# ---------------------------------------------------------------------------
elif page == "Backtest Results":
    st.title("Backtest Results")

    results = load_backtests()

    total_trades = sum(r["n_trades"] for r in results)
    if total_trades == 0:
        st.info("No resolved markets with forecast data yet.")
    else:
        # Summary table
        summary_rows = [
            {
                "lead_days": r["lead_days"],
                "n_trades": r["n_trades"],
                "accuracy (%)": round(r["accuracy"] * 100, 1),
                "total_pnl ($)": round(r["total_pnl"], 2),
                "win_rate (%)": round(r["win_rate"] * 100, 1),
            }
            for r in results
        ]
        summary_df = pd.DataFrame(summary_rows)
        st.subheader("Summary")
        st.dataframe(summary_df, use_container_width=True, hide_index=True)

        # PnL line chart
        st.subheader("Total PnL by Lead Days")
        fig_pnl = go.Figure(
            go.Scatter(
                x=summary_df["lead_days"],
                y=summary_df["total_pnl ($)"],
                mode="lines+markers",
                marker=dict(size=8),
            )
        )
        fig_pnl.update_layout(
            xaxis_title="Lead Days",
            yaxis_title="Total PnL ($)",
        )
        st.plotly_chart(fig_pnl, use_container_width=True)

        # Per-lead expanders
        st.subheader("Per-Trade Details")
        for r in results:
            with st.expander(f"Lead {r['lead_days']} days — {r['n_trades']} trades"):
                if r["trades"]:
                    st.dataframe(pd.DataFrame(r["trades"]), use_container_width=True)
                else:
                    st.write("No trades for this lead.")

# ---------------------------------------------------------------------------
# Page 4: Current Signals
# ---------------------------------------------------------------------------
elif page == "Current Signals":
    st.title("Current Signals")

    open_markets, best_forecasts = load_signals()

    if open_markets.empty:
        st.info("No open markets found.")
    else:
        forecast_map = {}
        if not best_forecasts.empty:
            for _, fr in best_forecasts.iterrows():
                forecast_map[fr["target_date"]] = fr

        rows = []
        for _, market in open_markets.iterrows():
            target_date_str = market["target_date"]
            fr = forecast_map.get(target_date_str)

            if fr is None:
                rows.append({
                    "title": market.get("title", ""),
                    "target_date": target_date_str,
                    "lower_bound": market.get("lower_bound"),
                    "upper_bound": market.get("upper_bound"),
                    "forecast_temp": None,
                    "lead_days": None,
                    "prediction": "N/A",
                    "close_price": market.get("close_price"),
                })
            else:
                forecast_temp = fr["max_temp_c"]
                lead_days = fr["lead_days"]
                lower = market.get("lower_bound")
                upper = market.get("upper_bound")
                try:
                    in_bounds = float(lower) <= float(forecast_temp) <= float(upper)
                    prediction = "YES" if in_bounds else "NO"
                except (TypeError, ValueError):
                    prediction = "N/A"

                rows.append({
                    "title": market.get("title", ""),
                    "target_date": target_date_str,
                    "lower_bound": lower,
                    "upper_bound": upper,
                    "forecast_temp": forecast_temp,
                    "lead_days": lead_days,
                    "prediction": prediction,
                    "close_price": market.get("close_price"),
                })

        signals_df = pd.DataFrame(rows)
        st.dataframe(signals_df, use_container_width=True)
