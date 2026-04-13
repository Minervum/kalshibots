"""
Bot E – SQLite database initialisation and connection helpers.

Tables
------
locations        – 20 target cities with NWS grid metadata (cached once)
nws_forecasts    – per-city NWS forecast snapshots (refreshed every 2 h)
noaa_alerts      – active weather alerts for all 50 states (refreshed every 30 min)
signals          – arbitrage signal log (NOAA prob vs Kalshi price)
paper_trades     – paper-trade execution log
positions        – open paper positions
"""

import sqlite3
import threading
from contextlib import contextmanager

from bote.config import DB_PATH

# Thread-local storage so each thread gets its own connection
_local = threading.local()


def get_connection() -> sqlite3.Connection:
    """Return a thread-local SQLite connection with row factory set."""
    if not hasattr(_local, "conn") or _local.conn is None:
        conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        _local.conn = conn
    return _local.conn


@contextmanager
def db_cursor():
    """Yield a cursor inside an auto-committed transaction."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def init_db() -> None:
    """Create all tables if they don't exist."""
    with db_cursor() as cur:
        cur.executescript("""
            -- ── locations ──────────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS locations (
                city            TEXT PRIMARY KEY,
                state           TEXT NOT NULL,
                lat             REAL NOT NULL,
                lon             REAL NOT NULL,
                nws_office      TEXT,           -- e.g. "OKX"
                grid_x          INTEGER,
                grid_y          INTEGER,
                forecast_url    TEXT,
                hourly_url      TEXT,
                initialized_at  TEXT            -- ISO-8601 timestamp
            );

            -- ── nws_forecasts ───────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS nws_forecasts (
                id                      INTEGER PRIMARY KEY AUTOINCREMENT,
                city                    TEXT NOT NULL,
                period_name             TEXT,           -- e.g. "Tonight", "Monday"
                is_daytime              INTEGER,        -- 1 / 0
                forecast_time           TEXT NOT NULL,  -- when NWS issued the forecast
                valid_start             TEXT,           -- start of the forecast period
                valid_end               TEXT,           -- end of the forecast period
                high_temp_f             REAL,
                low_temp_f              REAL,
                pop_percent             REAL,           -- probability of precipitation (0-100)
                precip_inches_expected  REAL,
                snow_inches_expected    REAL,
                wind_speed_mph          REAL,
                wind_direction          TEXT,
                short_forecast          TEXT,
                forecast_updated_at     TEXT NOT NULL,  -- when we wrote this row
                FOREIGN KEY (city) REFERENCES locations(city)
            );

            CREATE INDEX IF NOT EXISTS idx_nws_forecasts_city_valid
                ON nws_forecasts (city, valid_start);

            -- ── noaa_alerts ─────────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS noaa_alerts (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_id        TEXT UNIQUE NOT NULL,   -- NWS alert id
                state           TEXT NOT NULL,
                event_type      TEXT NOT NULL,          -- e.g. "Winter Storm Warning"
                severity        TEXT,
                urgency         TEXT,
                certainty       TEXT,
                headline        TEXT,
                description     TEXT,
                instruction     TEXT,
                onset           TEXT,
                expires         TEXT,
                areas           TEXT,                   -- comma-separated area names
                fetched_at      TEXT NOT NULL           -- when we wrote this row
            );

            CREATE INDEX IF NOT EXISTS idx_noaa_alerts_state_event
                ON noaa_alerts (state, event_type);

            -- ── signals ─────────────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS signals (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at      TEXT NOT NULL,
                city            TEXT NOT NULL,
                market_ticker   TEXT NOT NULL,
                direction       TEXT NOT NULL,          -- "YES" or "NO"
                noaa_prob       REAL NOT NULL,          -- NOAA probability (0-1)
                kalshi_price    REAL NOT NULL,          -- Kalshi market price (0-1)
                edge            REAL NOT NULL,          -- |noaa_prob - kalshi_price|
                kelly_fraction  REAL NOT NULL,
                recommended_bet REAL NOT NULL,          -- USD
                acted_on        INTEGER DEFAULT 0       -- 1 if a paper trade was placed
            );

            -- ── paper_trades ─────────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS paper_trades (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                signal_id       INTEGER,
                executed_at     TEXT NOT NULL,
                city            TEXT NOT NULL,
                market_ticker   TEXT NOT NULL,
                direction       TEXT NOT NULL,
                contracts       INTEGER NOT NULL,
                entry_price     REAL NOT NULL,          -- cents
                cost_basis      REAL NOT NULL,          -- USD (contracts * entry_price / 100)
                status          TEXT DEFAULT 'open',    -- open | settled
                settlement_price REAL,                  -- final settlement price
                pnl             REAL,                   -- realised P&L in USD
                settled_at      TEXT,
                FOREIGN KEY (signal_id) REFERENCES signals(id)
            );

            -- ── positions ────────────────────────────────────────────────────
            CREATE TABLE IF NOT EXISTS positions (
                market_ticker   TEXT PRIMARY KEY,
                city            TEXT NOT NULL,
                direction       TEXT NOT NULL,
                contracts       INTEGER NOT NULL,
                avg_price       REAL NOT NULL,          -- cents
                cost_basis      REAL NOT NULL,
                opened_at       TEXT NOT NULL,
                last_updated    TEXT NOT NULL
            );
        """)


def drop_all_tables() -> None:
    """Utility for testing – wipes all Bot E tables."""
    with db_cursor() as cur:
        cur.executescript("""
            DROP TABLE IF EXISTS positions;
            DROP TABLE IF EXISTS paper_trades;
            DROP TABLE IF EXISTS signals;
            DROP TABLE IF EXISTS noaa_alerts;
            DROP TABLE IF EXISTS nws_forecasts;
            DROP TABLE IF EXISTS locations;
        """)
