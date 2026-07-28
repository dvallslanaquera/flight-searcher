"""Currency conversion.

Scraped fares arrive in whatever currency the site decided to serve, which
depends on where it thinks the browser is -- Momondo happily quotes USD to a
session that asked for EUR. Treating those numbers as if they were already in
`search.currency` silently rescales every price in the report, so fares are
converted explicitly and the rate used is recorded.

One live lookup per process, memoised. If it fails, a stale-but-sane table
keeps the run working: a price wrong by a few percent beats a run that dies
because a free FX endpoint was down. `is_live()` says which happened, so the
report can admit it.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

ENDPOINT = "https://open.er-api.com/v6/latest/EUR"

# Units of each currency per 1 EUR. Only consulted when the live lookup fails.
FALLBACK_PER_EUR: dict[str, float] = {
    "EUR": 1.0,
    "USD": 1.08,
    "GBP": 0.85,
    "JPY": 165.0,
    "CHF": 0.94,
    "CAD": 1.47,
    "AUD": 1.63,
    "SGD": 1.45,
    "HKD": 8.45,
    "SEK": 11.3,
    "NOK": 11.6,
    "DKK": 7.46,
    "PLN": 4.3,
    "CZK": 25.2,
    "AED": 3.97,
    "QAR": 3.94,
    "CNY": 7.85,
    "KRW": 1490.0,
    "TRY": 38.0,
}

_rates: dict[str, float] | None = None
_live = False


def rates_per_eur(refresh: bool = False) -> dict[str, float]:
    """Every known rate, expressed as units per 1 EUR.

    Fetched once per process. The fallback table is merged underneath the live
    rates so an endpoint that omits an exotic currency still resolves.
    """
    global _rates, _live
    if _rates is not None and not refresh:
        return _rates

    merged = dict(FALLBACK_PER_EUR)
    try:
        import httpx

        resp = httpx.get(ENDPOINT, timeout=10.0)
        payload = resp.json().get("rates", {})
        live = {
            str(code).upper(): float(value)
            for code, value in payload.items()
            if isinstance(value, (int, float)) and value > 0
        }
        if live:
            merged.update(live)
            _live = True
    except Exception as exc:  # network errors must never kill a run
        log.debug("Live FX rates unavailable (%s); using the fallback table", exc)

    _rates = merged
    return _rates


def is_live() -> bool:
    """True when the rates in use came from the network, not the fallback."""
    return _live


def rate(base: str, quote: str) -> float | None:
    """How many `quote` units one `base` unit buys. None if either is unknown."""
    base, quote = base.upper(), quote.upper()
    if base == quote:
        return 1.0
    table = rates_per_eur()
    per_base, per_quote = table.get(base), table.get(quote)
    if not per_base or not per_quote:
        return None
    return per_quote / per_base


def convert(amount: float, base: str, quote: str) -> float | None:
    """Convert an amount between currencies. None if the pair is unknown."""
    factor = rate(base, quote)
    return None if factor is None else amount * factor


def reset_cache() -> None:
    """Drop the memoised rates. For tests."""
    global _rates, _live
    _rates = None
    _live = False
