"""
Bot E – Paper Trader.

Simulates Kalshi trade execution without real money.

Flow
----
1. Signal engine produces a signal with direction + recommended_bet_usd.
2. PaperTrader.place_bet() converts USD → contracts (floor) and records the
   trade in `paper_trades` and the live position in `positions`.
3. settle_position() is called when the market resolves:
   - YES settles at 100 cents  → YES holders profit, NO holders lose
   - NO  settles at 0 cents   → NO  holders profit, YES holders lose
4. get_pnl() aggregates all settled trades to show running P&L.

Contract sizing
---------------
Kalshi contracts pay $1 (100 cents) on win.  If we buy a YES at 45 cents
and the market resolves YES, profit = 55 cents per contract.
contracts = floor(bet_usd * 100 / entry_price_cents)
"""

import logging
import math
from datetime import datetime, timezone

from bote.config import DEFAULT_BANKROLL
from bote.db import db_cursor

log = logging.getLogger(__name__)


class PaperTrader:
    """
    Paper-trading engine for Bot E.

    Attributes
    ----------
    bankroll : current paper bankroll (updated after each trade / settlement)
    """

    def __init__(self, starting_bankroll: float = DEFAULT_BANKROLL):
        self.bankroll = self._load_bankroll(starting_bankroll)

    # ── Bankroll ───────────────────────────────────────────────────────────

    def _load_bankroll(self, default: float) -> float:
        """Compute bankroll from starting amount + realised P&L."""
        with db_cursor() as cur:
            row = cur.execute(
                "SELECT COALESCE(SUM(pnl), 0) AS total_pnl FROM paper_trades WHERE status='settled'"
            ).fetchone()
        realised = row["total_pnl"] if row else 0.0
        return round(default + realised, 2)

    # ── Place bet ──────────────────────────────────────────────────────────

    def place_bet(self, signal: dict) -> dict | None:
        """
        Execute a paper bet based on a signal dict.

        Parameters
        ----------
        signal : output from signals/weather_arb.py :: run_signal_cycle()

        Returns
        -------
        trade dict if the bet was placed, None if sizing is zero.
        """
        direction    = signal["direction"]
        bet_usd      = signal["recommended_bet_usd"]
        city         = signal["city"]
        ticker       = signal["market_ticker"]
        signal_id    = signal.get("signal_db_id")   # set after persist_signals()
        kalshi_price = signal["kalshi_price"]        # 0-1 decimal

        if direction == "PASS" or bet_usd <= 0:
            log.debug("No bet for %s %s (PASS or zero size)", direction, city)
            return None

        # Convert to Kalshi price in cents (0-100)
        if direction == "YES":
            entry_cents = round(kalshi_price * 100)
        else:
            entry_cents = round((1.0 - kalshi_price) * 100)

        if entry_cents <= 0:
            return None

        # Number of contracts we can buy with bet_usd
        contracts = math.floor((bet_usd * 100) / entry_cents)
        if contracts <= 0:
            log.debug("Too few contracts for $%.2f at %d¢", bet_usd, entry_cents)
            return None

        cost_basis   = round(contracts * entry_cents / 100, 2)
        executed_at  = datetime.now(timezone.utc).isoformat()

        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO paper_trades (
                    signal_id, executed_at, city, market_ticker, direction,
                    contracts, entry_price, cost_basis, status
                ) VALUES (?,?,?,?,?,?,?,?,'open')
                """,
                (signal_id, executed_at, city, ticker,
                 direction, contracts, entry_cents, cost_basis),
            )
            trade_id = cur.lastrowid

            # Upsert position
            cur.execute(
                """
                INSERT INTO positions (
                    market_ticker, city, direction, contracts,
                    avg_price, cost_basis, opened_at, last_updated
                ) VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(market_ticker) DO UPDATE SET
                    contracts    = contracts + excluded.contracts,
                    cost_basis   = cost_basis + excluded.cost_basis,
                    avg_price    = (cost_basis + excluded.cost_basis) /
                                   (contracts + excluded.contracts),
                    last_updated = excluded.last_updated
                """,
                (ticker, city, direction, contracts,
                 entry_cents, cost_basis, executed_at, executed_at),
            )

        self.bankroll = round(self.bankroll - cost_basis, 2)

        trade = {
            "trade_id":    trade_id,
            "city":        city,
            "ticker":      ticker,
            "direction":   direction,
            "contracts":   contracts,
            "entry_cents": entry_cents,
            "cost_basis":  cost_basis,
            "bankroll":    self.bankroll,
            "executed_at": executed_at,
        }
        log.info(
            "PAPER TRADE | %s %s x%d @ %d¢ | cost=$%.2f | bankroll=$%.2f",
            direction, ticker, contracts, entry_cents, cost_basis, self.bankroll,
        )
        return trade

    # ── Settle ────────────────────────────────────────────────────────────

    def settle_position(self, ticker: str, resolved_yes: bool) -> dict | None:
        """
        Settle all open contracts for *ticker*.

        Parameters
        ----------
        ticker       : Kalshi market ticker
        resolved_yes : True if YES resolved (event occurred), False if NO resolved
        """
        settle_price = 100 if resolved_yes else 0
        now          = datetime.now(timezone.utc).isoformat()

        with db_cursor() as cur:
            trades = cur.execute(
                "SELECT * FROM paper_trades WHERE market_ticker=? AND status='open'",
                (ticker,),
            ).fetchall()

        if not trades:
            log.warning("No open trades found for %s", ticker)
            return None

        total_pnl   = 0.0
        total_contr = 0

        for t in trades:
            t = dict(t)
            direction = t["direction"]
            contracts = t["contracts"]
            cost      = t["cost_basis"]

            if direction == "YES":
                proceeds = contracts * settle_price / 100
            else:  # NO
                proceeds = contracts * (100 - settle_price) / 100

            pnl = round(proceeds - cost, 2)
            total_pnl   += pnl
            total_contr += contracts

            with db_cursor() as cur:
                cur.execute(
                    """
                    UPDATE paper_trades
                    SET status=?, settlement_price=?, pnl=?, settled_at=?
                    WHERE id=?
                    """,
                    ("settled", settle_price, pnl, now, t["id"]),
                )

        # Remove closed position
        with db_cursor() as cur:
            cur.execute("DELETE FROM positions WHERE market_ticker=?", (ticker,))

        self.bankroll = round(self.bankroll + sum(
            t["cost_basis"] for t in [dict(t) for t in trades]
        ) + total_pnl, 2)

        log.info(
            "SETTLED %s | resolved=%s | pnl=$%.2f | bankroll=$%.2f",
            ticker, resolved_yes, total_pnl, self.bankroll,
        )
        return {"ticker": ticker, "total_pnl": total_pnl, "bankroll": self.bankroll}

    # ── Reporting ─────────────────────────────────────────────────────────

    def get_open_positions(self) -> list[dict]:
        with db_cursor() as cur:
            rows = cur.execute("SELECT * FROM positions ORDER BY opened_at").fetchall()
        return [dict(r) for r in rows]

    def get_pnl_summary(self) -> dict:
        with db_cursor() as cur:
            row = cur.execute(
                """
                SELECT
                    COUNT(*) AS total_trades,
                    SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END) AS wins,
                    SUM(CASE WHEN pnl < 0 THEN 1 ELSE 0 END) AS losses,
                    COALESCE(SUM(pnl), 0) AS total_pnl,
                    COALESCE(AVG(pnl), 0) AS avg_pnl
                FROM paper_trades
                WHERE status = 'settled'
                """
            ).fetchone()

        return {
            "bankroll":     self.bankroll,
            "total_trades": row["total_trades"],
            "wins":         row["wins"],
            "losses":       row["losses"],
            "total_pnl":    round(row["total_pnl"], 2),
            "avg_pnl":      round(row["avg_pnl"], 2),
            "win_rate":     round(row["wins"] / row["total_trades"], 3)
                            if row["total_trades"] else 0.0,
        }

    def print_status(self) -> None:
        pnl     = self.get_pnl_summary()
        open_p  = self.get_open_positions()
        print(f"\n{'─'*60}")
        print(f"Bot E – Paper Trader Status")
        print(f"{'─'*60}")
        print(f"  Bankroll : ${pnl['bankroll']:,.2f}")
        print(f"  Total PnL: ${pnl['total_pnl']:+,.2f}")
        print(f"  Trades   : {pnl['total_trades']} settled  ({pnl['wins']}W / {pnl['losses']}L)")
        print(f"  Win Rate : {pnl['win_rate']:.1%}")
        print(f"  Open pos : {len(open_p)}")
        if open_p:
            for p in open_p:
                print(f"    {p['direction']} {p['market_ticker']} x{p['contracts']} "
                      f"@ {p['avg_price']:.0f}¢  cost=${p['cost_basis']:.2f}")
        print(f"{'─'*60}\n")
