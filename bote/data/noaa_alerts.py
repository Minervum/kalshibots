"""
Bot E – NOAA/NWS active alert puller.

Endpoint used
-------------
GET /alerts/active?area={state_code}

Refreshed every 30 minutes for all 50 US states.  Active alerts are stored in
the `noaa_alerts` table.  Expired alerts are left in the table with their
`expires` timestamp for historical reference.

Arbitrage relevance
-------------------
A Winter Storm Warning for Chicago, if not yet priced into Kalshi's snow
market, is a direct YES signal.  The signal engine reads from this table.
"""

import time
import logging
from datetime import datetime, timezone

import requests

from bote.config import (
    NWS_BASE_URL,
    NWS_HEADERS,
    NWS_TIMEOUT,
    NWS_MAX_RETRIES,
    NWS_RETRY_BACKOFF,
    US_STATES,
)
from bote.db import db_cursor

log = logging.getLogger(__name__)

# ── High-impact event types we care about ─────────────────────────────────
SIGNIFICANT_EVENTS = {
    "Winter Storm Warning",
    "Winter Storm Watch",
    "Winter Weather Advisory",
    "Blizzard Warning",
    "Ice Storm Warning",
    "Freezing Rain Advisory",
    "Heavy Snow Advisory",
    "Flood Warning",
    "Flash Flood Warning",
    "Tornado Warning",
    "Tornado Watch",
    "Severe Thunderstorm Warning",
    "Excessive Heat Warning",
    "Heat Advisory",
    "Dense Fog Advisory",
    "Wind Advisory",
    "High Wind Warning",
    "Fire Weather Watch",
    "Red Flag Warning",
}


# ── HTTP helper ────────────────────────────────────────────────────────────

def _get_alerts(state: str) -> dict:
    url = f"{NWS_BASE_URL}/alerts/active"
    for attempt, backoff in enumerate(NWS_RETRY_BACKOFF[:NWS_MAX_RETRIES]):
        try:
            resp = requests.get(
                url,
                headers=NWS_HEADERS,
                params={"area": state},
                timeout=NWS_TIMEOUT,
            )
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (429, 500, 503):
                log.warning("Alert API %s → %d, retry in %ds", state, resp.status_code, backoff)
                time.sleep(backoff)
                continue
            resp.raise_for_status()
        except requests.RequestException as exc:
            log.warning("Alert request error %s (attempt %d): %s", state, attempt + 1, exc)
            if attempt < NWS_MAX_RETRIES - 1:
                time.sleep(backoff)
    raise RuntimeError(f"NWS alerts API permanently failed for state: {state}")


# ── Core fetch + store ─────────────────────────────────────────────────────

def fetch_alerts_by_state(state: str) -> list[dict]:
    """
    Fetch active alerts for *state* (2-letter abbreviation).

    Returns a list of parsed alert dicts and upserts them into `noaa_alerts`.
    """
    now  = datetime.now(timezone.utc).isoformat()
    data = _get_alerts(state)
    features = data.get("features", [])
    parsed = []

    for feature in features:
        props = feature.get("properties", {})
        alert_id = props.get("id", "")
        if not alert_id:
            continue

        event_type = props.get("event", "")
        areas = props.get("areaDesc", "")

        row = {
            "alert_id":    alert_id,
            "state":       state,
            "event_type":  event_type,
            "severity":    props.get("severity"),
            "urgency":     props.get("urgency"),
            "certainty":   props.get("certainty"),
            "headline":    props.get("headline"),
            "description": (props.get("description") or "")[:1000],
            "instruction": (props.get("instruction") or "")[:500],
            "onset":       props.get("onset"),
            "expires":     props.get("expires"),
            "areas":       areas[:500],
            "fetched_at":  now,
        }
        parsed.append(row)

        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO noaa_alerts (
                    alert_id, state, event_type, severity, urgency, certainty,
                    headline, description, instruction, onset, expires, areas, fetched_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(alert_id) DO UPDATE SET
                    expires    = excluded.expires,
                    fetched_at = excluded.fetched_at,
                    headline   = excluded.headline
                """,
                (
                    row["alert_id"], row["state"], row["event_type"],
                    row["severity"], row["urgency"], row["certainty"],
                    row["headline"], row["description"], row["instruction"],
                    row["onset"], row["expires"], row["areas"], row["fetched_at"],
                ),
            )

    return parsed


# ── Bulk refresh ───────────────────────────────────────────────────────────

def refresh_all_alerts() -> dict:
    """
    Fetch active alerts for all 50 US states.

    Returns a summary dict:
        { "states_polled": int, "total_alerts": int, "significant": int }
    """
    total     = 0
    sig_count = 0

    for state in US_STATES:
        try:
            alerts = fetch_alerts_by_state(state)
            total += len(alerts)
            sig_count += sum(
                1 for a in alerts if a["event_type"] in SIGNIFICANT_EVENTS
            )
            if alerts:
                log.info("  %s: %d alerts (%d significant)",
                         state, len(alerts),
                         sum(1 for a in alerts if a["event_type"] in SIGNIFICANT_EVENTS))
        except Exception as exc:
            log.error("Alert refresh failed for %s: %s", state, exc)
        time.sleep(0.2)   # polite pacing (~10 s for 50 states)

    summary = {
        "states_polled": len(US_STATES),
        "total_alerts":  total,
        "significant":   sig_count,
    }
    log.info("Alert refresh complete: %s", summary)
    return summary


# ── Queries ────────────────────────────────────────────────────────────────

def get_active_alerts(state: str | None = None) -> list[dict]:
    """
    Return non-expired alerts from SQLite, optionally filtered by state.
    'Active' means expires > now (or expires is NULL).
    """
    now = datetime.now(timezone.utc).isoformat()
    if state:
        sql = """
            SELECT * FROM noaa_alerts
            WHERE state = ?
              AND (expires IS NULL OR expires > ?)
            ORDER BY onset
        """
        params = (state, now)
    else:
        sql = """
            SELECT * FROM noaa_alerts
            WHERE (expires IS NULL OR expires > ?)
            ORDER BY state, onset
        """
        params = (now,)

    with db_cursor() as cur:
        rows = cur.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def get_significant_alerts_for_city(city: str, state: str) -> list[dict]:
    """
    Return high-impact active alerts for a specific city's state.
    Used by the signal engine to detect unpriced weather events.
    """
    all_alerts = get_active_alerts(state=state)
    return [a for a in all_alerts if a["event_type"] in SIGNIFICANT_EVENTS]


def print_alert_summary() -> None:
    """Print a compact summary of all currently active significant alerts."""
    alerts = get_active_alerts()
    sig    = [a for a in alerts if a["event_type"] in SIGNIFICANT_EVENTS]
    now    = datetime.now(timezone.utc).isoformat()

    print(f"\n{'─'*72}")
    print(f"Active Significant Alerts  |  as of {now[:19]}Z")
    print(f"{'─'*72}")
    if not sig:
        print("  No significant active alerts.")
    else:
        col = "{:<4} {:<30} {:<8} {:<20}"
        print(col.format("ST", "Event", "Severity", "Expires"))
        print("─" * 72)
        for a in sig:
            exp = (a["expires"] or "")[:16].replace("T", " ")
            print(col.format(
                a["state"],
                a["event_type"][:30],
                (a["severity"] or "")[:8],
                exp,
            ))
    print(f"{'─'*72}")
    print(f"Total active: {len(alerts)}  |  Significant: {len(sig)}\n")
