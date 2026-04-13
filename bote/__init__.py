"""
Bot E – Weather Arbitrage Bot

Pure NOAA/NWS probability vs. Kalshi crowd-price arbitrage.
No weather modelling – we use NOAA's model as ground truth and exploit
the systematic lag between NWS forecast updates and Kalshi price discovery.

Architecture mirrors Bots A–D:
    bote/config.py            – configuration constants
    bote/db.py                – SQLite init + thread-safe connection helpers
    bote/data/nws.py          – NWS API puller (forecasts + QPF)
    bote/data/noaa_alerts.py  – NOAA active alert puller
    bote/signals/weather_arb.py – modular signal engine
    bote/sizing/kelly.py      – half-Kelly position sizing
    bote/trading/paper_trader.py – paper trade execution + P&L
    bote/scheduler.py         – APScheduler jobs (2 h forecasts, 30 m alerts)
    bote/orchestrator.py      – BotE class: shared orchestrator interface
    bote/dashboard.py         – get_dashboard_data() for unified dashboard
"""

from bote.config import BOT_ID, BOT_NAME, BOT_VERSION

__all__ = ["BOT_ID", "BOT_NAME", "BOT_VERSION"]
