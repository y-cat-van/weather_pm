import os
import sqlite3
import pandas as pd

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "data", "weather_pm.db")
DB_PATH = os.path.normpath(DB_PATH)

_CREATE_ACTUAL_TEMPS = """
CREATE TABLE IF NOT EXISTS actual_temps (
    date        TEXT PRIMARY KEY,
    max_temp_c  REAL,
    source      TEXT DEFAULT 'ASOS_EGLC'
);
"""

_CREATE_FORECAST_TEMPS = """
CREATE TABLE IF NOT EXISTS forecast_temps (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    forecast_date   TEXT,
    target_date     TEXT,
    lead_days       INTEGER,
    max_temp_c      REAL,
    source          TEXT DEFAULT 'open_meteo',
    UNIQUE(forecast_date, target_date)
);
"""

_CREATE_MARKETS = """
CREATE TABLE IF NOT EXISTS markets (
    market_id       TEXT PRIMARY KEY,
    title           TEXT,
    target_date     TEXT,
    lower_bound     REAL,
    upper_bound     REAL,
    close_price     REAL,
    volume_usd      REAL,
    resolved        INTEGER DEFAULT 0,
    outcome         INTEGER
);
"""


def init_db() -> None:
    """Create the data/ directory if needed and initialise all tables."""
    data_dir = os.path.dirname(DB_PATH)
    os.makedirs(data_dir, exist_ok=True)
    with get_connection() as conn:
        conn.execute(_CREATE_ACTUAL_TEMPS)
        conn.execute(_CREATE_FORECAST_TEMPS)
        conn.execute(_CREATE_MARKETS)
        conn.commit()


def get_connection() -> sqlite3.Connection:
    """Return a sqlite3 connection with row_factory set to sqlite3.Row."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def query_df(sql: str, params: tuple = ()) -> pd.DataFrame:
    """Execute a SELECT query and return results as a pandas DataFrame."""
    with get_connection() as conn:
        return pd.read_sql_query(sql, conn, params=params)


def execute(sql: str, params: tuple = ()) -> None:
    """Execute a single DML statement and commit."""
    with get_connection() as conn:
        conn.execute(sql, params)
        conn.commit()


def executemany(sql: str, rows) -> None:
    """Execute a DML statement for multiple rows and commit."""
    with get_connection() as conn:
        conn.executemany(sql, rows)
        conn.commit()
