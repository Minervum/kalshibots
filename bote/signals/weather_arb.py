"""
Bot E – Weather Arbitrage Signal Engine.

Logic
-----
1. Pull the latest NOAA forecast for each city (pop_percent, snow_inches_expected).
2. Look up the current Kalshi market price for the corresponding binary contract.
3. Compute edge = |NOAA_prob - kalshi_price|.
4. If edge > MIN_EDGE_THRESHOLD → generate a signal (YES or NO).
5. Also scan NOAA active alerts – a high-severity alert in a city's state that
   hasn't been priced in yet is treated as an additional confirmation.

Kalshi market mapping
---------------------
Each city has one or more Kalshi weather markets, e.g.:
  - "Will it rain ≥0.1 in in [City] on [date]?"  → mapped to pop_percent
  - "Will it snow ≥1 in in [City] on [date]?"    → mapped to snow_inches_expected
  - "Will the high temp be ≥X°F in [City]?"      → mapped to high_temp_f

The `MARKET_REGISTRY` dict maps (city, event_type) → Kalshi ticker pattern.
In production this is populated by querying the Kalshi markets API.
Here we keep it as a stub with examples showing the integration surface.
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from bote.config import MIN_EDGE_THRESHOLD, DEFAULT_BANKROLL
from bote.db import db_cursor
from bote.data.nws import latest_forecasts
from bote.data.noaa_alerts import get_significant_alerts_for_city
from bote.sizing.kelly import compute_bet

log = logging.getLogger(__name__)


# ── Kalshi market stub ─────────────────────────────────────────────────────
# In production, replace `_mock_kalshi_price` with a live Kalshi API call.
# The stub returns a plausible but slightly-off price so signals can be tested.

def _mock_kalshi_price(ticker: str, event_type: str, noaa_prob: float) -> float:
    """
    Stub: simulate Kalshi prices that lag NOAA by a random-ish offset.
    In production, replace with: kalshi_client.get_market(ticker).yes_price / 100
    """
    import hashlib
    # Deterministic "lag" so tests are reproducible
    seed = int(hashlib.md5(ticker.encode()).hexdigest()[:8], 16) % 100
    lag  = (seed - 50) / 400.0          # ±12.5 % drift
    price = max(0.05, min(0.95, noaa_prob + lag))
    return round(price, 2)


def get_kalshi_price(city: str, event_type: str, noaa_prob: float) -> Optional[float]:
    """
    Return the current Kalshi YES market price (0-1) for a city / event pair.

    Parameters
    ----------
    city       : city name, e.g. "Chicago"
    event_type : "rain" | "snow" | "temp_high"
    noaa_prob  : NOAA probability (used only by the stub)

    Returns None if no active Kalshi market is found.
    """
    ticker = f"WEATHER-{city.upper().replace(' ', '')}-{event_type.upper()}"
    return _mock_kalshi_price(ticker, event_type, noaa_prob)


# ── City → state lookup ────────────────────────────────────────────────────

def _city_to_state(city: str) -> str:
    with db_cursor() as cur:
        row = cur.execute(
            "SELECT state FROM locations WHERE city = ?", (city,)
        ).fetchone()
    return row["state"] if row else ""


# ── Signal generation ──────────────────────────────────────────────────────

def generate_signals(
    bankroll: float = DEFAULT_BANKROLL,
    min_edge: float = MIN_EDGE_THRESHOLD,
) -> list[dict]:
    """
    Run the full signal pipeline and return a list of actionable signal dicts.

    Each signal dict contains:
        city, market_ticker, event_type,
        direction, noaa_prob, kalshi_price, edge,
        kelly_fraction, recommended_bet_usd,
        alert_confirmation (bool),
        created_at
    """
    forecasts = latest_forecasts()
    if not forecasts:
        log.warning("No forecast data available – run NWS refresh first")
        return []

    signals = []
    now     = datetime.now(timezone.utc).isoformat()

    for fc in forecasts:
        city  = fc["city"]
        state = _city_to_state(city)

        # ── Rain signal ────────────────────────────────────────────────────
        pop = fc.get("pop_percent")
        if pop is not None:
            noaa_rain_prob = pop / 100.0
            kalshi_rain    = get_kalshi_price(city, "rain", noaa_rain_prob)
            if kalshi_rain is not None:
                bet = compute_bet(noaa_rain_prob, kalshi_rain, bankroll, min_edge)
                if bet["direction"] != "PASS":
                    ticker = f"WEATHER-{city.upper().replace(' ', '')}-RAIN"
                    alerts = get_significant_alerts_for_city(city, state)
                    sig = {
                        "city":                city,
                        "market_ticker":       ticker,
                        "event_type":          "rain",
                        "direction":           bet["direction"],
                        "noaa_prob":           round(noaa_rain_prob, 4),
                        "kalshi_price":        kalshi_rain,
                        "edge":                round(bet["edge"], 4),
                        "kelly_fraction":      bet["kelly_f"],
                        "recommended_bet_usd": bet["bet_usd"],
                        "alert_confirmation":  any(
                            "flood" in a["event_type"].lower() or
                            "thunderstorm" in a["event_type"].lower()
                            for a in alerts
                        ),
                        "created_at": now,
                    }
                    signals.append(sig)
                    log.info(
                        "RAIN signal %s %s | edge=%.1f%% bet=$%.2f alert=%s",
                        bet["direction"], city,
                        bet["edge"] * 100, bet["bet_usd"],
                        sig["alert_confirmation"],
                    )

        # ── Snow signal ────────────────────────────────────────────────────
        snow = fc.get("snow_inches_expected")
        if snow is not None and snow > 0:
            # Convert expected inches to a probability (simplified: >1 in → 80%, >0 → 40%)
            if snow >= 1.0:
                noaa_snow_prob = min(0.95, 0.50 + snow * 0.10)
            else:
                noaa_snow_prob = min(0.90, 0.25 + snow * 0.30)

            kalshi_snow = get_kalshi_price(city, "snow", noaa_snow_prob)
            if kalshi_snow is not None:
                bet = compute_bet(noaa_snow_prob, kalshi_snow, bankroll, min_edge)
                if bet["direction"] != "PASS":
                    ticker  = f"WEATHER-{city.upper().replace(' ', '')}-SNOW"
                    alerts  = get_significant_alerts_for_city(city, state)
                    winter  = any(
                        "winter" in a["event_type"].lower() or
                        "blizzard" in a["event_type"].lower() or
                        "snow" in a["event_type"].lower()
                        for a in alerts
                    )
                    sig = {
                        "city":                city,
                        "market_ticker":       ticker,
                        "event_type":          "snow",
                        "direction":           bet["direction"],
                        "noaa_prob":           round(noaa_snow_prob, 4),
                        "kalshi_price":        kalshi_snow,
                        "edge":                round(bet["edge"], 4),
                        "kelly_fraction":      bet["kelly_f"],
                        "recommended_bet_usd": bet["bet_usd"],
                        "alert_confirmation":  winter,
                        "created_at":          now,
                    }
                    signals.append(sig)
                    log.info(
                        "SNOW signal %s %s | snow=%.2fin edge=%.1f%% alert=%s",
                        bet["direction"], city,
                        snow, bet["edge"] * 100, winter,
                    )

    return signals


def persist_signals(signals: list[dict]) -> None:
    """Write generated signals to the `signals` table."""
    now = datetime.now(timezone.utc).isoformat()
    for s in signals:
        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO signals (
                    created_at, city, market_ticker, direction,
                    noaa_prob, kalshi_price, edge,
                    kelly_fraction, recommended_bet, acted_on
                ) VALUES (?,?,?,?,?,?,?,?,?,0)
                """,
                (
                    s.get("created_at", now),
                    s["city"],
                    s["market_ticker"],
                    s["direction"],
                    s["noaa_prob"],
                    s["kalshi_price"],
                    s["edge"],
                    s["kelly_fraction"],
                    s["recommended_bet_usd"],
                ),
            )


def run_signal_cycle(bankroll: float = DEFAULT_BANKROLL) -> list[dict]:
    """
    Generate signals and persist them.  Called by the orchestrator each cycle.
    Returns the list of new signals.
    """
    signals = generate_signals(bankroll=bankroll)
    persist_signals(signals)
    log.info("Signal cycle complete: %d signals generated", len(signals))
    return signals
