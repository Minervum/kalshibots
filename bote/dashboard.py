"""
Bot E – Unified dashboard data provider.

Exposes get_dashboard_data() which returns a structured dict that the shared
Kalshi dashboard ingests from all bots (A–E, …) and renders in a single view.

The dashboard renderer is external to this module; we just supply clean data.
"""

from datetime import datetime, timezone
from typing import Any

from bote.config import BOT_ID, BOT_NAME
from bote.db import db_cursor
from bote.data.nws import latest_forecasts
from bote.data.noaa_alerts import get_active_alerts


def _recent_signals(limit: int = 20) -> list[dict]:
    with db_cursor() as cur:
        rows = cur.execute(
            "SELECT * FROM signals ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def _open_positions() -> list[dict]:
    with db_cursor() as cur:
        rows = cur.execute("SELECT * FROM positions ORDER BY opened_at DESC").fetchall()
    return [dict(r) for r in rows]


def _pnl_stats() -> dict:
    with db_cursor() as cur:
        row = cur.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) AS wins,
                COALESCE(SUM(pnl), 0) AS total_pnl,
                COALESCE(MAX(pnl), 0) AS best_trade,
                COALESCE(MIN(pnl), 0) AS worst_trade
            FROM paper_trades
            WHERE status = 'settled'
            """
        ).fetchone()
    return dict(row) if row else {}


def _alert_counts() -> dict:
    alerts = get_active_alerts()
    by_severity: dict[str, int] = {}
    for a in alerts:
        sev = a.get("severity") or "Unknown"
        by_severity[sev] = by_severity.get(sev, 0) + 1
    return {"total": len(alerts), "by_severity": by_severity}


def get_dashboard_data() -> dict[str, Any]:
    """
    Aggregate all Bot E data into a single dict for the unified dashboard.

    Schema
    ------
    {
      "bot_id":          str,
      "bot_name":        str,
      "as_of":           ISO-8601 str,
      "forecasts":       [ {city, high, low, pop, snow, rain, updated} ],
      "signals":         [ {city, direction, edge, bet_usd, created_at} ],
      "positions":       [ {ticker, direction, contracts, cost_basis} ],
      "pnl":             { total, wins, best, worst },
      "alerts":          { total, by_severity },
    }
    """
    now      = datetime.now(timezone.utc).isoformat()
    forecasts= latest_forecasts()
    signals  = _recent_signals()
    positions= _open_positions()
    pnl      = _pnl_stats()
    alerts   = _alert_counts()

    # Trim forecast rows to dashboard-friendly subset
    fc_slim = [
        {
            "city":    f["city"],
            "high_f":  f.get("high_temp_f"),
            "low_f":   f.get("low_temp_f"),
            "pop_pct": f.get("pop_percent"),
            "snow_in": f.get("snow_inches_expected"),
            "rain_in": f.get("precip_inches_expected"),
            "updated": (f.get("forecast_updated_at") or "")[:19],
        }
        for f in forecasts
    ]

    sig_slim = [
        {
            "city":      s["city"],
            "ticker":    s["market_ticker"],
            "direction": s["direction"],
            "edge_pct":  round(s["edge"] * 100, 1),
            "bet_usd":   s["recommended_bet"],
            "created":   (s["created_at"] or "")[:19],
        }
        for s in signals
    ]

    return {
        "bot_id":    BOT_ID,
        "bot_name":  BOT_NAME,
        "as_of":     now,
        "forecasts": fc_slim,
        "signals":   sig_slim,
        "positions": positions,
        "pnl":       {
            "total_trades": pnl.get("total", 0),
            "wins":         pnl.get("wins", 0),
            "total_pnl":    round(pnl.get("total_pnl", 0.0), 2),
            "best_trade":   round(pnl.get("best_trade", 0.0), 2),
            "worst_trade":  round(pnl.get("worst_trade", 0.0), 2),
        },
        "alerts":    alerts,
    }
