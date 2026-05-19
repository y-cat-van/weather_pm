from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from backtester.engine import run_all_backtests
from collectors.asos import fetch_asos
from collectors.openmeteo import fetch_today_forecasts, fetch_historical_forecasts
from collectors.polymarket import fetch_markets
from collectors.polymarket_clob import resolve_slug, find_event, find_market_in_event, get_token_id, get_price_at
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
    "页面",
    ["数据概览", "预测 vs 实际", "回测结果", "当前信号", "Polymarket 查价"],
)

st.sidebar.header("数据更新")
start_date = st.sidebar.date_input("开始日期", value=date.today() - timedelta(days=90))
end_date = st.sidebar.date_input("结束日期", value=date.today())

if st.sidebar.button("获取实际温度 (ASOS)"):
    with st.spinner("正在获取 ASOS 数据..."):
        n = fetch_asos(start_date.isoformat(), end_date.isoformat())
    st.sidebar.success(f"已写入 {n} 行")
    st.cache_data.clear()

if st.sidebar.button("采集今日预测 (Open-Meteo)"):
    with st.spinner("正在获取 Open-Meteo 数据..."):
        n = fetch_today_forecasts()
    st.sidebar.success(f"已写入 {n} 行")
    st.cache_data.clear()

if st.sidebar.button("获取市场 (Polymarket)"):
    with st.spinner("正在获取 Polymarket 数据..."):
        n = fetch_markets()
    st.sidebar.success(f"已写入 {n} 条市场")
    st.cache_data.clear()

if st.sidebar.button("回填历史预测"):
    with st.spinner("回填历史预测（提前 1–5 天）..."):
        n = fetch_historical_forecasts(start_date.isoformat(), end_date.isoformat())
    st.sidebar.success(f"已写入 {n} 行（提前 1–5 天）")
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
    if resolved_filter == "开放中":
        return query_df("SELECT * FROM markets WHERE resolved = 0 ORDER BY target_date")
    elif resolved_filter == "已结算":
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
    best_forecasts = forecasts.drop_duplicates(subset=["target_date"], keep="first")
    return open_markets, best_forecasts


# ---------------------------------------------------------------------------
# Page 1: 数据概览
# ---------------------------------------------------------------------------
if page == "数据概览":
    st.title("数据概览")

    tab_actual, tab_forecast, tab_markets = st.tabs(["🌡 实际温度", "📈 预测温度", "📋 市场"])

    with tab_actual:
        col1, col2 = st.columns(2)
        with col1:
            at_start = st.date_input("从", value=date.today() - timedelta(days=90), key="at_start")
        with col2:
            at_end = st.date_input("至", value=date.today(), key="at_end")

        actual_df = load_actual_temps(at_start.isoformat(), at_end.isoformat())
        st.metric("记录数", len(actual_df))
        display_df = actual_df.rename(columns={
            "date": "日期", "max_temp_c": "最高温(°C)", "source": "数据源"
        })
        st.dataframe(display_df, use_container_width=True)

    with tab_forecast:
        col3, col4, col5 = st.columns(3)
        with col3:
            ft_start = st.date_input("从", value=date.today() - timedelta(days=90), key="ft_start")
        with col4:
            ft_end = st.date_input("至", value=date.today(), key="ft_end")
        with col5:
            all_lead = [1, 2, 3, 5, 7]
            selected_lead = st.multiselect("提前天数", options=all_lead, default=all_lead)

        forecast_df = load_forecast_temps(ft_start.isoformat(), ft_end.isoformat(), tuple(selected_lead))
        st.metric("记录数", len(forecast_df))
        display_fc = forecast_df.rename(columns={
            "forecast_date": "预测日期", "target_date": "目标日期",
            "lead_days": "提前天数", "max_temp_c": "最高温(°C)", "source": "数据源"
        })
        st.dataframe(display_fc, use_container_width=True)

    with tab_markets:
        resolved_filter = st.selectbox("状态", ["全部", "开放中", "已结算"])
        markets_df = load_markets(resolved_filter)
        st.metric("记录数", len(markets_df))
        display_mkt = markets_df.rename(columns={
            "market_id": "市场ID", "title": "标题", "target_date": "目标日期",
            "lower_bound": "下限(°C)", "upper_bound": "上限(°C)",
            "close_price": "收盘价", "volume_usd": "成交量($)",
            "resolved": "已结算", "outcome": "结果"
        })
        st.dataframe(display_mkt, use_container_width=True)

# ---------------------------------------------------------------------------
# Page 2: 预测 vs 实际
# ---------------------------------------------------------------------------
elif page == "预测 vs 实际":
    st.title("预测 vs 实际温度")

    actuals = load_actual_chart_data(start_date.isoformat(), end_date.isoformat())
    forecasts = load_forecast_chart_data(start_date.isoformat(), end_date.isoformat())

    if actuals.empty and forecasts.empty:
        st.info("暂无数据，请使用侧边栏获取数据。")
    else:
        # Summary metrics
        if not actuals.empty:
            m1, m2, m3 = st.columns(3)
            latest_actual = actuals.iloc[-1]
            m1.metric("最新实测温度", f"{latest_actual['max_temp_c']:.1f} °C", latest_actual["date"])
            if not forecasts.empty:
                latest_fc = forecasts[forecasts["lead_days"] == forecasts["lead_days"].min()].iloc[-1]
                m2.metric("最新预测温度", f"{latest_fc['max_temp_c']:.1f} °C", f"提前 {latest_fc['lead_days']} 天")
            m3.metric("数据时段", f"{actuals['date'].iloc[0]}  →  {actuals['date'].iloc[-1]}")

        fig = go.Figure()

        if not actuals.empty:
            fig.add_trace(
                go.Scatter(
                    x=actuals["date"],
                    y=actuals["max_temp_c"],
                    mode="lines+markers",
                    name="实际",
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
                        name=f"预测（提前 {ld} 天）",
                        line=dict(dash="dash", color=colors.get(ld)),
                    )
                )

        fig.update_layout(
            xaxis_title="日期",
            yaxis_title="最高温度 (°C)",
            legend_title="数据系列",
            hovermode="x unified",
        )
        st.plotly_chart(fig, use_container_width=True)

# ---------------------------------------------------------------------------
# Page 3: 回测结果
# ---------------------------------------------------------------------------
elif page == "回测结果":
    st.title("回测结果")

    results = load_backtests()

    total_trades = sum(r["n_trades"] for r in results)
    if total_trades == 0:
        st.info("暂无已结算市场的预测数据。")
    else:
        # Summary metrics
        overall_accuracy = sum(r["accuracy"] * r["n_trades"] for r in results) / total_trades
        total_pnl = sum(r["total_pnl"] for r in results)
        m1, m2, m3 = st.columns(3)
        m1.metric("总交易笔数", total_trades)
        m2.metric("整体准确率", f"{overall_accuracy * 100:.1f}%")
        m3.metric("总 PnL", f"${total_pnl:.2f}")

        # Summary table
        summary_rows = [
            {
                "提前天数": r["lead_days"],
                "交易笔数": r["n_trades"],
                "准确率(%)": round(r["accuracy"] * 100, 1),
                "总PnL($)": round(r["total_pnl"], 2),
                "胜率(%)": round(r["win_rate"] * 100, 1),
            }
            for r in results
        ]
        summary_df = pd.DataFrame(summary_rows)
        st.subheader("汇总")
        st.dataframe(summary_df, use_container_width=True, hide_index=True)

        # PnL line chart
        st.subheader("各提前天数总 PnL")
        fig_pnl = go.Figure(
            go.Scatter(
                x=summary_df["提前天数"],
                y=summary_df["总PnL($)"],
                mode="lines+markers",
                marker=dict(size=8),
            )
        )
        fig_pnl.update_layout(
            xaxis_title="提前天数",
            yaxis_title="总 PnL ($)",
        )
        st.plotly_chart(fig_pnl, use_container_width=True)

        # Per-lead expanders
        st.subheader("单笔交易明细")
        trade_col_map = {
            "market_id": "市场ID", "target_date": "目标日期",
            "forecast_temp": "预测温度", "lower_bound": "下限",
            "upper_bound": "上限", "prediction": "预测方向",
            "outcome": "结果", "correct": "正确",
            "close_price": "收盘价", "pnl": "盈亏",
        }
        for r in results:
            with st.expander(f"提前 {r['lead_days']} 天 — {r['n_trades']} 笔交易"):
                if r["trades"]:
                    trades_df = pd.DataFrame(r["trades"]).rename(columns=trade_col_map)
                    st.dataframe(trades_df, use_container_width=True)
                else:
                    st.write("此提前期暂无交易。")

# ---------------------------------------------------------------------------
# Page 4: 当前信号
# ---------------------------------------------------------------------------
elif page == "当前信号":
    st.title("当前信号")
    st.caption("基于最新预测，对当前开放市场的建议方向（YES = 预测温度在合约范围内）")

    open_markets, best_forecasts = load_signals()

    if open_markets.empty:
        st.info("暂无开放市场。")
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
                    "合约标题": market.get("title", ""),
                    "目标日期": target_date_str,
                    "下限(°C)": market.get("lower_bound"),
                    "上限(°C)": market.get("upper_bound"),
                    "预测温度(°C)": None,
                    "提前天数": None,
                    "建议方向": "N/A",
                    "当前价格": market.get("close_price"),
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
                    "合约标题": market.get("title", ""),
                    "目标日期": target_date_str,
                    "下限(°C)": lower,
                    "上限(°C)": upper,
                    "预测温度(°C)": forecast_temp,
                    "提前天数": lead_days,
                    "建议方向": prediction,
                    "当前价格": market.get("close_price"),
                })

        signals_df = pd.DataFrame(rows)
        st.dataframe(
            signals_df,
            use_container_width=True,
            column_config={
                "建议方向": st.column_config.TextColumn("建议方向"),
            },
        )

# ---------------------------------------------------------------------------
# Page 5: Polymarket 查价
# ---------------------------------------------------------------------------
elif page == "Polymarket 查价":
    from datetime import datetime, timezone, timedelta as _timedelta

    st.title("Polymarket 查价")

    # --- 阶段一：输入 URL / slug，查 event ---
    url_input = st.text_input(
        "Polymarket URL 或 slug",
        placeholder="https://polymarket.com/event/nba-cle-det-2026-05-17  或  nba-cle-det-2026-05-17",
        key="pm_url_input",
    )

    if st.button("查询市场", key="pm_fetch_event"):
        if not url_input.strip():
            st.error("请输入 URL 或 slug")
        else:
            slug = resolve_slug(url_input.strip())
            with st.spinner(f"查询 event: {slug} ..."):
                try:
                    event = find_event(slug)
                    st.session_state["pm_event"] = event
                    st.session_state["pm_event_slug"] = slug
                    st.session_state.pop("pm_price_rows", None)
                except ValueError as e:
                    st.error(str(e))
                    st.session_state.pop("pm_event", None)
                except Exception as e:
                    st.error(f"网络错误：{e}")
                    st.session_state.pop("pm_event", None)

    # --- 阶段二：选择子市场 + 时间，查价格 ---
    if "pm_event" in st.session_state:
        event = st.session_state["pm_event"]
        markets = event.get("markets", [])

        st.success(f"**{event.get('title', '')}**  ·  共 {len(markets)} 个子市场")

        market_questions = [m.get("question") or m.get("slug", "") for m in markets]
        selected_idx = st.selectbox(
            "子市场",
            options=range(len(market_questions)),
            format_func=lambda i: market_questions[i],
            key="pm_market_select",
        )
        selected_market = markets[selected_idx]

        import json as _json
        outcomes_raw = selected_market.get("outcomes", "[]")
        outcomes = _json.loads(outcomes_raw) if isinstance(outcomes_raw, str) else outcomes_raw
        st.caption(f"结果：{', '.join(str(o) for o in outcomes)}")

        st.divider()

        col1, col2, col3 = st.columns(3)
        with col1:
            query_date = st.date_input("日期", value=date.today(), key="pm_date")
        with col2:
            query_time_str = st.text_input("时间 (HH:MM)", value="12:00", key="pm_time")
        with col3:
            tz_choice = st.selectbox("时区", ["UTC+8", "UTC"], key="pm_tz")

        if st.button("查询价格", key="pm_fetch_price"):
            try:
                hh, mm = [int(x) for x in query_time_str.strip().split(":")]
            except ValueError:
                st.error("时间格式错误，请输入 HH:MM（如 08:39）")
                st.stop()

            tz_offset = 8 if tz_choice == "UTC+8" else 0
            tz = timezone(_timedelta(hours=tz_offset))
            target_dt = datetime(query_date.year, query_date.month, query_date.day, hh, mm, tzinfo=tz)

            clob_ids_raw = selected_market.get("clobTokenIds", "[]")
            clob_ids = _json.loads(clob_ids_raw) if isinstance(clob_ids_raw, str) else clob_ids_raw

            rows = []
            with st.spinner("查询价格中..."):
                for outcome_label, token_id in zip(outcomes, clob_ids):
                    try:
                        result = get_price_at(token_id, target_dt)
                        if result.get("error"):
                            rows.append({
                                "结果": outcome_label,
                                "价格": None,
                                "隐含概率": None,
                                "数据点时间": result["error"],
                            })
                        else:
                            price_ts = datetime.fromtimestamp(result["timestamp"], tz=timezone.utc)
                            price_local = price_ts.astimezone(tz)
                            rows.append({
                                "结果": outcome_label,
                                "价格": round(result["price"], 4),
                                "隐含概率": f"{result['price']*100:.1f}%",
                                "数据点时间": price_local.strftime("%Y-%m-%d %H:%M:%S"),
                            })
                    except Exception as e:
                        rows.append({
                            "结果": outcome_label,
                            "价格": None,
                            "隐含概率": None,
                            "数据点时间": f"错误: {e}",
                        })

            st.session_state["pm_price_rows"] = rows
            st.session_state["pm_price_label"] = (
                f"{selected_market.get('question', '')}  ·  "
                f"{target_dt.strftime('%Y-%m-%d %H:%M')} {tz_choice}"
            )

        if "pm_price_rows" in st.session_state:
            st.subheader(st.session_state["pm_price_label"])
            result_df = pd.DataFrame(st.session_state["pm_price_rows"])
            st.dataframe(result_df, use_container_width=True, hide_index=True)
