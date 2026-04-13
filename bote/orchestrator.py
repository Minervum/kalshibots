"""
Bot E – Orchestrator integration adapter.

Exposes the standard BotInterface that the shared Kalshi orchestrator expects
from every bot in the cohort.  All bots (A–E, …) implement this interface so
the orchestrator can drive them uniformly.

Standard interface (matches Bot A/B/C/D)
-----------------------------------------
  BotE.start()           → initialise DB, load cities, kick off scheduler
  BotE.stop()            → graceful shutdown
  BotE.run_cycle()       → one complete data-fetch + signal + trade cycle
  BotE.get_status()      → dict with health / P&L / position snapshot
  BotE.get_signals()     → latest signals list (for dashboard consumption)
"""

import logging
from datetime import datetime, timezone

from bote.config import BOT_ID, BOT_NAME, BOT_VERSION, DEFAULT_BANKROLL
from bote.db import init_db
from bote.data.nws import initialize_cities, refresh_all_forecasts
from bote.data.noaa_alerts import refresh_all_alerts
from bote.signals.weather_arb import run_signal_cycle
from bote.trading.paper_trader import PaperTrader
from bote.scheduler import start_scheduler, stop_scheduler, get_scheduler_status

log = logging.getLogger(__name__)


class BotE:
    """
    Weather Arbitrage Bot – orchestrator-compatible entry point.

    Parameters
    ----------
    bankroll         : starting paper-trading bankroll (USD)
    auto_trade       : if True, paper-trade every signal automatically
    """

    def __init__(
        self,
        bankroll: float = DEFAULT_BANKROLL,
        auto_trade: bool = True,
    ):
        self.bot_id      = BOT_ID
        self.bot_name    = BOT_NAME
        self.version     = BOT_VERSION
        self.bankroll    = bankroll
        self.auto_trade  = auto_trade
        self.trader      = None
        self._started    = False
        self._start_time = None

    # ── Lifecycle ──────────────────────────────────────────────────────────

    def start(self) -> None:
        """Initialise everything and start the background scheduler."""
        if self._started:
            log.warning("BotE.start() called but already running")
            return

        log.info("Starting Bot %s – %s v%s", self.bot_id, self.bot_name, self.version)
        init_db()
        initialize_cities()
        self.trader     = PaperTrader(starting_bankroll=self.bankroll)
        self._started   = True
        self._start_time= datetime.now(timezone.utc).isoformat()

        # Initial data load before starting the scheduler
        log.info("Running initial data fetch…")
        try:
            refresh_all_forecasts()
        except Exception as exc:
            log.error("Initial forecast refresh failed: %s", exc)
        try:
            refresh_all_alerts()
        except Exception as exc:
            log.error("Initial alert refresh failed: %s", exc)

        start_scheduler()
        log.info("Bot %s started at %s", self.bot_id, self._start_time)

    def stop(self) -> None:
        """Graceful shutdown – stop scheduler."""
        stop_scheduler()
        self._started = False
        log.info("Bot %s stopped", self.bot_id)

    # ── Main cycle ─────────────────────────────────────────────────────────

    def run_cycle(self) -> dict:
        """
        Execute one complete signal + trade cycle.
        Called by the orchestrator on demand (or by the scheduler job).

        Returns a summary dict.
        """
        if not self._started:
            raise RuntimeError("BotE.start() must be called before run_cycle()")

        signals = run_signal_cycle(bankroll=self.trader.bankroll)
        trades  = []

        if self.auto_trade:
            for sig in signals:
                if sig["direction"] != "PASS":
                    trade = self.trader.place_bet(sig)
                    if trade:
                        trades.append(trade)

        return {
            "bot_id":         self.bot_id,
            "cycle_at":       datetime.now(timezone.utc).isoformat(),
            "signals_count":  len(signals),
            "trades_placed":  len(trades),
            "bankroll":       self.trader.bankroll,
        }

    # ── Status ─────────────────────────────────────────────────────────────

    def get_status(self) -> dict:
        """
        Return a health + snapshot dict compatible with the unified dashboard.
        """
        pnl = self.trader.get_pnl_summary() if self.trader else {}
        return {
            "bot_id":      self.bot_id,
            "bot_name":    self.bot_name,
            "version":     self.version,
            "running":     self._started,
            "start_time":  self._start_time,
            "scheduler":   get_scheduler_status(),
            "bankroll":    pnl.get("bankroll", self.bankroll),
            "total_pnl":   pnl.get("total_pnl", 0.0),
            "win_rate":    pnl.get("win_rate", 0.0),
            "open_positions": len(self.trader.get_open_positions()) if self.trader else 0,
        }

    def get_signals(self, limit: int = 50) -> list[dict]:
        """Return the most recent signals from SQLite (for dashboard)."""
        from bote.db import db_cursor
        with db_cursor() as cur:
            rows = cur.execute(
                "SELECT * FROM signals ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]
