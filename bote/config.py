"""
Bot E – Weather Arbitrage Bot Configuration
"""

import os

# ── Paths ──────────────────────────────────────────────────────────────────
BASE_DIR    = os.path.dirname(os.path.abspath(__file__))
DB_PATH     = os.path.join(BASE_DIR, "bote.db")

# ── NWS API ────────────────────────────────────────────────────────────────
NWS_BASE_URL  = "https://api.weather.gov"
NWS_HEADERS   = {
    "User-Agent":  "(kalshibots weather-arb bot, contact@example.com)",
    "Accept":      "application/geo+json",
}
NWS_TIMEOUT         = 15        # seconds
NWS_MAX_RETRIES     = 4
NWS_RETRY_BACKOFF   = [2, 4, 8, 16]   # seconds between retries

# ── Scheduler intervals ────────────────────────────────────────────────────
FORECAST_REFRESH_MINUTES = 120   # every 2 h
ALERTS_REFRESH_MINUTES   = 30    # every 30 min

# ── Trading parameters ─────────────────────────────────────────────────────
HALF_KELLY_FRACTION  = 0.5
MIN_EDGE_THRESHOLD   = 0.08      # minimum |NOAA_prob - kalshi_price| to signal
MAX_POSITION_PCT     = 0.05      # never risk more than 5 % of bankroll on one bet
DEFAULT_BANKROLL     = 10_000.0  # paper-trading starting bankroll (USD)

# ── Kalshi API (stub – replace with real credentials) ─────────────────────
KALSHI_API_KEY       = os.getenv("KALSHI_API_KEY", "")
KALSHI_BASE_URL      = os.getenv("KALSHI_BASE_URL", "https://trading-api.kalshi.com/v2")
KALSHI_TIMEOUT       = 10

# ── 20 target cities with lat / lon ───────────────────────────────────────
# Grid office + gridX / gridY are fetched once via /points/ and cached in SQLite.
CITIES = [
    {"city": "New York",      "state": "NY", "lat": 40.7128, "lon": -74.0060},
    {"city": "Chicago",       "state": "IL", "lat": 41.8781, "lon": -87.6298},
    {"city": "Los Angeles",   "state": "CA", "lat": 34.0522, "lon": -118.2437},
    {"city": "Houston",       "state": "TX", "lat": 29.7604, "lon": -95.3698},
    {"city": "Phoenix",       "state": "AZ", "lat": 33.4484, "lon": -112.0740},
    {"city": "Philadelphia",  "state": "PA", "lat": 39.9526, "lon": -75.1652},
    {"city": "San Antonio",   "state": "TX", "lat": 29.4241, "lon": -98.4936},
    {"city": "San Diego",     "state": "CA", "lat": 32.7157, "lon": -117.1611},
    {"city": "Dallas",        "state": "TX", "lat": 32.7767, "lon": -96.7970},
    {"city": "San Jose",      "state": "CA", "lat": 37.3382, "lon": -121.8863},
    {"city": "Austin",        "state": "TX", "lat": 30.2672, "lon": -97.7431},
    {"city": "Jacksonville",  "state": "FL", "lat": 30.3322, "lon": -81.6557},
    {"city": "Fort Worth",    "state": "TX", "lat": 32.7555, "lon": -97.3308},
    {"city": "Columbus",      "state": "OH", "lat": 39.9612, "lon": -82.9988},
    {"city": "Charlotte",     "state": "NC", "lat": 35.2271, "lon": -80.8431},
    {"city": "Indianapolis",  "state": "IN", "lat": 39.7684, "lon": -86.1581},
    {"city": "San Francisco", "state": "CA", "lat": 37.7749, "lon": -122.4194},
    {"city": "Seattle",       "state": "WA", "lat": 47.6062, "lon": -122.3321},
    {"city": "Denver",        "state": "CO", "lat": 39.7392, "lon": -104.9903},
    {"city": "Boston",        "state": "MA", "lat": 42.3601, "lon": -71.0589},
]

# ── All 50 US state abbreviations (used for alert polling) ────────────────
US_STATES = [
    "AL","AK","AZ","AR","CA","CO","CT","DE","FL","GA",
    "HI","ID","IL","IN","IA","KS","KY","LA","ME","MD",
    "MA","MI","MN","MS","MO","MT","NE","NV","NH","NJ",
    "NM","NY","NC","ND","OH","OK","OR","PA","RI","SC",
    "SD","TN","TX","UT","VT","VA","WA","WV","WI","WY",
]

# ── Bot metadata ───────────────────────────────────────────────────────────
BOT_ID      = "E"
BOT_NAME    = "Weather Arbitrage"
BOT_VERSION = "1.0.0"
