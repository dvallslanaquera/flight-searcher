"""Flight data sources.

`build_providers` returns only the sources that are both enabled in config and
actually usable (credentials present, dependencies installed). Anything that
cannot start is reported as a warning rather than killing the run -- losing one
source degrades the results, it does not invalidate them.
"""

from __future__ import annotations

import logging

from .base import (
    PriceGridEntry,
    ProviderBlocked,
    ProviderError,
    ResultCache,
    SearchProvider,
    SearchRequest,
)

log = logging.getLogger(__name__)

__all__ = [
    "PriceGridEntry",
    "ProviderBlocked",
    "ProviderError",
    "ResultCache",
    "SearchProvider",
    "SearchRequest",
    "build_providers",
]


def build_providers(config) -> tuple[list[SearchProvider], list[str]]:  # noqa: ANN001
    """Instantiate every enabled, usable provider.

    Returns (providers, warnings).
    """
    providers: list[SearchProvider] = []
    warnings: list[str] = []
    settings = config.providers or {}

    # One browser for every scraper. Playwright's sync API keeps its event
    # loop in the calling thread, so a second session started in that same
    # thread dies with "Sync API inside the asyncio loop" -- which silently
    # cost this run its entire second source until it was tracked down.
    browser = None
    scrapers = ("momondo", "skyscanner")
    if any(settings.get(name, {}).get("enabled", True) for name in scrapers):
        try:
            from .browser import shared_session

            browser = shared_session(config)
        except Exception as exc:
            warnings.append(f"Browser session unavailable: {exc}")

    if settings.get("momondo", {}).get("enabled", True):
        try:
            from .momondo import MomondoProvider

            providers.append(MomondoProvider(config, session=browser))
        except Exception as exc:
            warnings.append(f"Momondo unavailable: {exc}")

    if settings.get("skyscanner", {}).get("enabled", True):
        try:
            from .skyscanner import SkyscannerProvider

            providers.append(SkyscannerProvider(config, session=browser))
        except Exception as exc:
            warnings.append(f"Skyscanner unavailable: {exc}")

    if settings.get("amadeus", {}).get("enabled", True):
        try:
            from .amadeus import AmadeusProvider

            providers.append(AmadeusProvider(config))
        except Exception as exc:
            warnings.append(f"Amadeus unavailable: {exc}")

    if not providers:
        raise RuntimeError(
            "No usable providers. Enable at least one in config.yaml and make "
            "sure its prerequisites are met:\n"
            "  - Momondo / Skyscanner: pip install playwright && "
            "python -m playwright install chromium\n"
            "  - Amadeus: set AMADEUS_CLIENT_ID / AMADEUS_CLIENT_SECRET in .env\n"
            + ("\nReasons:\n  " + "\n  ".join(warnings) if warnings else "")
        )

    return providers, warnings
