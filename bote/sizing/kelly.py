"""
Bot E – Half-Kelly position sizing.

For binary Kalshi contracts the Kelly formula simplifies to:

    f* = (p - q) / 1   where q = 1 - p  (for fair-odds bets)

For Kalshi, which prices YES at k cents (0 < k < 1) and pays $1 on win:

    net_odds b = (1 - k) / k          (profit per $1 risked on YES)
    f*         = (p * b - (1-p)) / b  = p - (1-p)/b

Half-Kelly: f = f* / 2

Position size in USD = f * bankroll, capped at MAX_POSITION_PCT.
"""

from bote.config import HALF_KELLY_FRACTION, MAX_POSITION_PCT


def kelly_fraction(p: float, kalshi_price: float) -> float:
    """
    Return the full Kelly fraction for a binary YES bet.

    Parameters
    ----------
    p             : NOAA win probability (0-1)
    kalshi_price  : Kalshi YES price in decimal (0-1), e.g. 0.45 = 45 cents

    Returns
    -------
    Kelly fraction (can be negative → no bet)
    """
    if not (0 < kalshi_price < 1):
        return 0.0
    b = (1.0 - kalshi_price) / kalshi_price   # net odds for a YES bet
    q = 1.0 - p
    f = (p * b - q) / b
    return f


def half_kelly_size(
    p: float,
    kalshi_price: float,
    bankroll: float,
) -> float:
    """
    Return the recommended dollar bet (USD) using Half-Kelly sizing.

    Parameters
    ----------
    p             : NOAA win probability (0-1)
    kalshi_price  : Kalshi YES price in decimal (0-1)
    bankroll      : current paper-trading bankroll (USD)

    Returns
    -------
    Dollar amount to bet (0 if no edge, capped at MAX_POSITION_PCT * bankroll)
    """
    f = kelly_fraction(p, kalshi_price)
    if f <= 0:
        return 0.0

    half_f = f * HALF_KELLY_FRACTION
    raw    = half_f * bankroll
    cap    = MAX_POSITION_PCT * bankroll
    return round(min(raw, cap), 2)


def no_bet_size(
    p: float,
    kalshi_price: float,
    bankroll: float,
) -> float:
    """
    Return the recommended dollar bet on NO (the complement).

    A NO bet profits when the event does NOT occur.
    kalshi_no_price = 1 - kalshi_price
    """
    no_price = 1.0 - kalshi_price
    no_prob  = 1.0 - p
    return half_kelly_size(no_prob, no_price, bankroll)


def compute_bet(
    noaa_prob: float,
    kalshi_price: float,
    bankroll: float,
    min_edge: float = 0.08,
) -> dict:
    """
    Determine direction and size for a single weather-market bet.

    Returns a dict:
        direction   : "YES" | "NO" | "PASS"
        edge        : abs(noaa_prob - kalshi_price)
        kelly_f     : full Kelly fraction (for reference)
        bet_usd     : recommended bet in USD
        win_prob    : NOAA probability for the chosen direction
        market_price: Kalshi price for the chosen direction
    """
    edge = noaa_prob - kalshi_price

    if abs(edge) < min_edge:
        return {
            "direction":    "PASS",
            "edge":         abs(edge),
            "kelly_f":      0.0,
            "bet_usd":      0.0,
            "win_prob":     noaa_prob,
            "market_price": kalshi_price,
        }

    if edge > 0:
        # NOAA says higher prob than market → bet YES
        direction    = "YES"
        win_prob     = noaa_prob
        market_price = kalshi_price
    else:
        # NOAA says lower prob than market → bet NO
        direction    = "NO"
        win_prob     = 1.0 - noaa_prob
        market_price = 1.0 - kalshi_price

    f      = kelly_fraction(win_prob, market_price)
    bet    = half_kelly_size(win_prob, market_price, bankroll)
    return {
        "direction":    direction,
        "edge":         abs(edge),
        "kelly_f":      round(f, 4),
        "bet_usd":      bet,
        "win_prob":     win_prob,
        "market_price": market_price,
    }
