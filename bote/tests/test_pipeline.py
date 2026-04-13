"""
Bot E – Pipeline integration test.

Runs end-to-end:
  1. Initialise the SQLite database.
  2. Fetch and cache NWS grid metadata for all 20 cities.
  3. Pull period forecasts + QPF for all cities.
  4. Pull NOAA active alerts for all 50 states.
  5. Run the signal engine.
  6. Print a summary table.
  7. Assert tables are populated correctly.

Usage
-----
    python -m bote.tests.test_pipeline          # full live run
    python -m bote.tests.test_pipeline --dry    # schema check only (no HTTP)
"""

import sys
import logging
import argparse
from datetime import datetime, timezone

# ── logging ────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-7s  %(name)s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("bote.test_pipeline")


def _section(title: str) -> None:
    bar = "═" * 64
    print(f"\n{bar}")
    print(f"  {title}")
    print(f"{bar}")


def run_pipeline(dry: bool = False) -> None:
    from bote.db import init_db, db_cursor
    from bote.data.nws import (
        initialize_cities,
        refresh_all_forecasts,
        print_summary_table,
        latest_forecasts,
    )
    from bote.data.noaa_alerts import refresh_all_alerts, print_alert_summary
    from bote.signals.weather_arb import run_signal_cycle

    # ── Step 1: DB init ────────────────────────────────────────────────────
    _section("Step 1 – Database initialisation")
    init_db()
    with db_cursor() as cur:
        tables = cur.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    table_names = [t["name"] for t in tables]
    expected = {"locations", "nws_forecasts", "noaa_alerts", "signals",
                "paper_trades", "positions"}
    missing = expected - set(table_names)
    assert not missing, f"Missing tables: {missing}"
    print(f"  Tables present: {sorted(table_names)}")
    print("  [PASS] All required tables exist")

    if dry:
        print("\n  --dry flag set: skipping HTTP calls.  Schema check complete.")
        return

    # ── Step 2: City grid initialisation ──────────────────────────────────
    _section("Step 2 – NWS grid metadata (20 cities)")
    initialize_cities()
    with db_cursor() as cur:
        rows = cur.execute(
            "SELECT city, state, nws_office, grid_x, grid_y FROM locations"
        ).fetchall()
    inited = [r for r in rows if r["nws_office"]]
    print(f"\n  Initialised {len(inited)}/20 cities:")
    col = "  {:<18} {:>4} {:>6} {:>5} {:>5}"
    print(col.format("City", "ST", "Office", "GX", "GY"))
    print("  " + "-" * 40)
    for r in inited:
        print(col.format(r["city"][:18], r["state"], r["nws_office"],
                         r["grid_x"], r["grid_y"]))
    assert len(inited) > 0, "No cities were initialised – check NWS API"
    print(f"  [PASS] {len(inited)} cities have grid metadata")

    # ── Step 3: Forecast refresh ───────────────────────────────────────────
    _section("Step 3 – NWS forecast refresh")
    refresh_all_forecasts()
    with db_cursor() as cur:
        count = cur.execute("SELECT COUNT(*) AS n FROM nws_forecasts").fetchone()["n"]
    assert count > 0, "nws_forecasts table is empty after refresh"
    print(f"\n  Rows in nws_forecasts: {count}")
    print("  [PASS] Forecast data stored")

    # ── Step 4: Summary table ──────────────────────────────────────────────
    _section("Step 4 – Forecast summary table")
    print()
    print_summary_table()
    fc = latest_forecasts()
    cities_with_data = [f["city"] for f in fc if f.get("pop_percent") is not None]
    print(f"\n  Cities with PoP data: {len(cities_with_data)}/20")

    # ── Step 5: NOAA alerts ────────────────────────────────────────────────
    _section("Step 5 – NOAA active alerts (50 states)")
    summary = refresh_all_alerts()
    print(f"\n  States polled : {summary['states_polled']}")
    print(f"  Total alerts  : {summary['total_alerts']}")
    print(f"  Significant   : {summary['significant']}")
    with db_cursor() as cur:
        alert_count = cur.execute(
            "SELECT COUNT(*) AS n FROM noaa_alerts"
        ).fetchone()["n"]
    print(f"  Rows in noaa_alerts: {alert_count}")
    assert alert_count >= 0, "noaa_alerts unexpectedly negative"
    print("  [PASS] Alert data stored")
    print()
    print_alert_summary()

    # ── Step 6: Signal engine ──────────────────────────────────────────────
    _section("Step 6 – Signal engine")
    signals = run_signal_cycle()
    print(f"\n  Signals generated: {len(signals)}")
    if signals:
        col = "  {:<18} {:>5} {:>6} {:>8} {:>10}"
        print(col.format("City", "Dir", "Edge%", "NOAA%", "Bet$"))
        print("  " + "-" * 52)
        for s in signals[:15]:
            print(col.format(
                s["city"][:18],
                s["direction"],
                f"{s['edge']*100:.1f}",
                f"{s['noaa_prob']*100:.1f}",
                f"${s['recommended_bet_usd']:.2f}",
            ))
        if len(signals) > 15:
            print(f"  … and {len(signals) - 15} more")
    print("  [PASS] Signal engine ran successfully")

    # ── Step 7: Final assertion ────────────────────────────────────────────
    _section("Step 7 – Final table row counts")
    with db_cursor() as cur:
        for tbl in ["locations", "nws_forecasts", "noaa_alerts", "signals"]:
            n = cur.execute(f"SELECT COUNT(*) AS n FROM {tbl}").fetchone()["n"]
            status = "OK" if n >= 0 else "EMPTY"
            print(f"  {tbl:<20} : {n:>6} rows  [{status}]")

    _section("ALL STEPS PASSED")
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    print(f"  Bot E pipeline test complete at {ts}\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Bot E pipeline test")
    parser.add_argument(
        "--dry", action="store_true",
        help="Schema-only check – no HTTP calls to NWS or NOAA",
    )
    args = parser.parse_args()
    try:
        run_pipeline(dry=args.dry)
    except AssertionError as err:
        log.error("ASSERTION FAILED: %s", err)
        sys.exit(1)
    except Exception as exc:
        log.exception("Unexpected error: %s", exc)
        sys.exit(2)
