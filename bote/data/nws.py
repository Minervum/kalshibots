"""
Bot E – NWS (National Weather Service) data puller.

Endpoints used
--------------
GET /points/{lat},{lon}
    → resolves a lat/lon to an NWS grid office + gridX/gridY.  Results are
      stable and cached permanently in the `locations` table.

GET /gridpoints/{office}/{gridX},{gridY}/forecast
    → 7-day period forecast (high/low temp, PoP, short description).

GET /gridpoints/{office}/{gridX},{gridY}/forecast/hourly
    → hourly forecast for the next 7 days (temp, PoP, wind, humidity).

GET /gridpoints/{office}/{gridX},{gridY}
    → raw gridded QPF data: probabilityOfPrecipitation, quantitativePrecipitation,
      snowfallAmount – the exact series compared against Kalshi binary thresholds.

All HTTP calls have retry logic with exponential back-off.
"""

import re
import time
import logging
from datetime import datetime, timezone
from typing import Optional

import requests

from bote.config import (
    NWS_BASE_URL,
    NWS_HEADERS,
    NWS_TIMEOUT,
    NWS_MAX_RETRIES,
    NWS_RETRY_BACKOFF,
    CITIES,
)
from bote.db import db_cursor

log = logging.getLogger(__name__)


# ── HTTP helpers ───────────────────────────────────────────────────────────

def _get(url: str, params: dict | None = None) -> dict:
    """HTTP GET with retry / back-off.  Raises on permanent failure."""
    for attempt, backoff in enumerate(NWS_RETRY_BACKOFF[:NWS_MAX_RETRIES]):
        try:
            resp = requests.get(
                url,
                headers=NWS_HEADERS,
                params=params,
                timeout=NWS_TIMEOUT,
            )
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (429, 500, 503):
                log.warning("NWS %s → %d, retry in %ds", url, resp.status_code, backoff)
                time.sleep(backoff)
                continue
            resp.raise_for_status()
        except requests.RequestException as exc:
            log.warning("NWS request error (attempt %d): %s", attempt + 1, exc)
            if attempt < NWS_MAX_RETRIES - 1:
                time.sleep(backoff)
    raise RuntimeError(f"NWS API permanently failed for: {url}")


# ── Wind-speed parser ──────────────────────────────────────────────────────

def _parse_wind_mph(wind_str: str) -> Optional[float]:
    """
    Convert NWS wind speed strings like '10 mph', '10 to 15 mph',
    '5 to 10 mph' to a single float (average for range).
    """
    if not wind_str:
        return None
    numbers = re.findall(r"\d+(?:\.\d+)?", wind_str)
    if not numbers:
        return None
    floats = [float(n) for n in numbers]
    return sum(floats) / len(floats)


# ── ISO-8601 duration parser ───────────────────────────────────────────────

def _iso_duration_hours(duration: str) -> float:
    """
    Parse NWS ISO-8601 interval strings like 'PT1H', 'PT6H', 'P1DT6H'
    and return the total duration in hours.
    Used to determine which hour a QPF value corresponds to.
    """
    hours = 0.0
    m = re.search(r"(\d+)D", duration)
    if m:
        hours += int(m.group(1)) * 24
    m = re.search(r"(\d+)H", duration)
    if m:
        hours += int(m.group(1))
    return hours


# ── Point metadata ─────────────────────────────────────────────────────────

def fetch_point_metadata(lat: float, lon: float) -> dict:
    """
    GET /points/{lat},{lon}

    Returns a dict with keys:
        office, grid_x, grid_y, forecast_url, hourly_url
    """
    url  = f"{NWS_BASE_URL}/points/{lat:.4f},{lon:.4f}"
    data = _get(url)
    props = data["properties"]
    return {
        "office":       props["gridId"],
        "grid_x":       props["gridX"],
        "grid_y":       props["gridY"],
        "forecast_url": props["forecast"],
        "hourly_url":   props["forecastHourly"],
    }


# ── City initialisation ────────────────────────────────────────────────────

def initialize_cities(force: bool = False) -> None:
    """
    Pre-fetch NWS grid metadata for all 20 target cities and persist to the
    `locations` table.  Safe to call on every startup – skips cities that
    already have grid data unless *force=True*.
    """
    now = datetime.now(timezone.utc).isoformat()

    for city_cfg in CITIES:
        city  = city_cfg["city"]
        state = city_cfg["state"]
        lat   = city_cfg["lat"]
        lon   = city_cfg["lon"]

        with db_cursor() as cur:
            # Upsert base row (lat/lon) if not present
            cur.execute(
                """
                INSERT OR IGNORE INTO locations (city, state, lat, lon)
                VALUES (?, ?, ?, ?)
                """,
                (city, state, lat, lon),
            )
            row = cur.execute(
                "SELECT nws_office FROM locations WHERE city = ?", (city,)
            ).fetchone()

        already_init = row and row["nws_office"]
        if already_init and not force:
            log.debug("Skipping %s – grid already cached", city)
            continue

        log.info("Fetching NWS grid metadata for %s, %s", city, state)
        try:
            meta = fetch_point_metadata(lat, lon)
        except Exception as exc:
            log.error("Failed to fetch point metadata for %s: %s", city, exc)
            continue

        with db_cursor() as cur:
            cur.execute(
                """
                UPDATE locations
                SET nws_office     = ?,
                    grid_x         = ?,
                    grid_y         = ?,
                    forecast_url   = ?,
                    hourly_url     = ?,
                    initialized_at = ?
                WHERE city = ?
                """,
                (
                    meta["office"],
                    meta["grid_x"],
                    meta["grid_y"],
                    meta["forecast_url"],
                    meta["hourly_url"],
                    now,
                    city,
                ),
            )
        log.info("  %s → %s %d/%d", city, meta["office"], meta["grid_x"], meta["grid_y"])
        time.sleep(0.5)   # be polite to the free API


def get_cached_cities() -> list[dict]:
    """Return all initialised location rows from SQLite."""
    with db_cursor() as cur:
        rows = cur.execute("SELECT * FROM locations WHERE nws_office IS NOT NULL").fetchall()
    return [dict(r) for r in rows]


# ── Period forecast ────────────────────────────────────────────────────────

def fetch_period_forecast(forecast_url: str) -> list[dict]:
    """
    GET /gridpoints/{office}/{gridX},{gridY}/forecast

    Returns a list of period dicts with keys:
        period_name, is_daytime, start_time, end_time,
        temperature_f, wind_speed_mph, short_forecast, pop_percent
    """
    data    = _get(forecast_url)
    periods = data["properties"]["periods"]
    result  = []
    for p in periods:
        pop = None
        raw_pop = p.get("probabilityOfPrecipitation", {})
        if isinstance(raw_pop, dict):
            pop = raw_pop.get("value")

        result.append({
            "period_name":     p.get("name"),
            "is_daytime":      bool(p.get("isDaytime", True)),
            "start_time":      p.get("startTime"),
            "end_time":        p.get("endTime"),
            "temperature_f":   p.get("temperature"),
            "wind_speed_mph":  _parse_wind_mph(p.get("windSpeed", "")),
            "wind_direction":  p.get("windDirection"),
            "short_forecast":  p.get("shortForecast"),
            "pop_percent":     pop,   # 0-100 or None
        })
    return result


# ── Hourly forecast ────────────────────────────────────────────────────────

def fetch_hourly_forecast(hourly_url: str) -> list[dict]:
    """
    GET /gridpoints/{office}/{gridX},{gridY}/forecast/hourly

    Returns a list of hourly dicts with keys:
        start_time, end_time, temperature_f, pop_percent,
        wind_speed_mph, wind_direction, humidity_pct, short_forecast
    """
    data    = _get(hourly_url)
    periods = data["properties"]["periods"]
    result  = []
    for p in periods:
        pop = None
        raw_pop = p.get("probabilityOfPrecipitation", {})
        if isinstance(raw_pop, dict):
            pop = raw_pop.get("value")

        humidity = None
        raw_hum = p.get("relativeHumidity", {})
        if isinstance(raw_hum, dict):
            humidity = raw_hum.get("value")

        result.append({
            "start_time":     p.get("startTime"),
            "end_time":       p.get("endTime"),
            "temperature_f":  p.get("temperature"),
            "pop_percent":    pop,
            "wind_speed_mph": _parse_wind_mph(p.get("windSpeed", "")),
            "wind_direction": p.get("windDirection"),
            "humidity_pct":   humidity,
            "short_forecast": p.get("shortForecast"),
        })
    return result


# ── Quantitative Precipitation Forecast (QPF) ──────────────────────────────

def _extract_first_value(series: dict | None) -> Optional[float]:
    """
    Pull the first numeric value from an NWS time-series property dict
    (e.g. probabilityOfPrecipitation, quantitativePrecipitation).
    Returns None if not available.
    """
    if not series or "values" not in series:
        return None
    values = series["values"]
    if not values:
        return None
    return values[0].get("value")


def _mm_to_inches(mm: Optional[float]) -> Optional[float]:
    return round(mm / 25.4, 3) if mm is not None else None


def fetch_gridpoint_qpf(office: str, grid_x: int, grid_y: int) -> dict:
    """
    GET /gridpoints/{office}/{gridX},{gridY}

    Extracts the first-period values for:
        pop_percent, precip_inches, snow_inches
    These are the raw numbers compared against Kalshi binary thresholds.
    """
    url  = f"{NWS_BASE_URL}/gridpoints/{office}/{grid_x},{grid_y}"
    data = _get(url)
    props = data["properties"]

    pop_series    = props.get("probabilityOfPrecipitation")
    precip_series = props.get("quantitativePrecipitation")
    snow_series   = props.get("snowfallAmount")

    pop = _extract_first_value(pop_series)
    # NWS returns precip in wmoUnit:mm
    precip_mm = _extract_first_value(precip_series)
    snow_mm   = _extract_first_value(snow_series)

    return {
        "pop_percent":     pop,
        "precip_inches":   _mm_to_inches(precip_mm),
        "snow_inches":     _mm_to_inches(snow_mm),
        "updated_at":      props.get("updateTime"),
    }


# ── Full refresh for all cities ────────────────────────────────────────────

def refresh_all_forecasts() -> None:
    """
    Pull period forecasts + QPF for all 20 initialised cities and persist
    to the `nws_forecasts` table.  Called by the scheduler every 2 hours.
    """
    now = datetime.now(timezone.utc).isoformat()
    cities = get_cached_cities()

    if not cities:
        log.warning("No initialised cities found – run initialize_cities() first")
        return

    for loc in cities:
        city = loc["city"]
        log.info("Refreshing forecast for %s", city)

        # ── Period forecast ────────────────────────────────────────────────
        try:
            periods = fetch_period_forecast(loc["forecast_url"])
        except Exception as exc:
            log.error("Period forecast failed for %s: %s", city, exc)
            periods = []

        # ── QPF ────────────────────────────────────────────────────────────
        try:
            qpf = fetch_gridpoint_qpf(loc["nws_office"], loc["grid_x"], loc["grid_y"])
        except Exception as exc:
            log.error("QPF failed for %s: %s", city, exc)
            qpf = {}

        if not periods:
            continue

        # Pair daytime (high) + overnight (low) periods
        daytime    = [p for p in periods if p["is_daytime"]]
        nighttime  = [p for p in periods if not p["is_daytime"]]
        first_day  = daytime[0]   if daytime   else periods[0]
        first_night= nighttime[0] if nighttime else {}

        high_temp  = first_day.get("temperature_f")
        low_temp   = first_night.get("temperature_f") if first_night else None

        # PoP: prefer QPF value (more precise), fall back to period string
        pop = qpf.get("pop_percent") or first_day.get("pop_percent")

        with db_cursor() as cur:
            cur.execute(
                """
                INSERT INTO nws_forecasts (
                    city, period_name, is_daytime,
                    forecast_time, valid_start, valid_end,
                    high_temp_f, low_temp_f,
                    pop_percent, precip_inches_expected, snow_inches_expected,
                    wind_speed_mph, wind_direction,
                    short_forecast, forecast_updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    city,
                    first_day.get("period_name"),
                    1,
                    qpf.get("updated_at") or now,
                    first_day.get("start_time"),
                    first_day.get("end_time"),
                    high_temp,
                    low_temp,
                    pop,
                    qpf.get("precip_inches"),
                    qpf.get("snow_inches"),
                    first_day.get("wind_speed_mph"),
                    first_day.get("wind_direction"),
                    first_day.get("short_forecast"),
                    now,
                ),
            )

        log.info(
            "  %s: high=%s°F low=%s°F PoP=%s%% snow=%sin",
            city, high_temp, low_temp, pop, qpf.get("snow_inches"),
        )
        time.sleep(0.4)   # polite pacing


# ── Latest snapshot per city ───────────────────────────────────────────────

def latest_forecasts() -> list[dict]:
    """
    Return the most recent nws_forecasts row for each city.
    Used by the signal engine and dashboard.
    """
    sql = """
        SELECT f.*
        FROM nws_forecasts f
        INNER JOIN (
            SELECT city, MAX(forecast_updated_at) AS max_ts
            FROM nws_forecasts
            GROUP BY city
        ) latest ON f.city = latest.city AND f.forecast_updated_at = latest.max_ts
        ORDER BY f.city
    """
    with db_cursor() as cur:
        rows = cur.execute(sql).fetchall()
    return [dict(r) for r in rows]


# ── Summary table ──────────────────────────────────────────────────────────

def print_summary_table() -> None:
    """Print a formatted summary of the latest NWS forecast for every city."""
    rows = latest_forecasts()
    if not rows:
        print("No forecast data yet – run refresh_all_forecasts() first.")
        return

    col = "{:<16} {:>8} {:>8} {:>8} {:>12} {:>10}"
    hr  = "-" * 68
    print(hr)
    print(col.format("City", "High°F", "Low°F", "PoP%", "Rain(in)", "Snow(in)"))
    print(hr)
    for r in rows:
        high  = f"{r['high_temp_f']:.0f}" if r["high_temp_f"] is not None else "N/A"
        low   = f"{r['low_temp_f']:.0f}"  if r["low_temp_f"]  is not None else "N/A"
        pop   = f"{r['pop_percent']:.0f}" if r["pop_percent"]  is not None else "N/A"
        rain  = f"{r['precip_inches_expected']:.2f}" if r["precip_inches_expected"] is not None else "N/A"
        snow  = f"{r['snow_inches_expected']:.2f}"   if r["snow_inches_expected"]   is not None else "N/A"
        print(col.format(r["city"][:16], high, low, pop, rain, snow))
    print(hr)
    print(f"Rows: {len(rows)} cities | Source: NWS api.weather.gov")
