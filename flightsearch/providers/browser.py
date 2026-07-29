"""Shared Playwright session for the scraping providers.

Momondo and Skyscanner both run commercial bot detection. Nothing here defeats
that -- it is ordinary hygiene (a real browser engine, a plausible UA, human-ish
pacing) that keeps a low-volume personal search from tripping the obvious
heuristics. Expect intermittent blocks anyway; that is what the Amadeus
provider is for.

Install the browser binary once:  python -m playwright install chromium
"""

from __future__ import annotations

import logging
import random
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

# Cookie/consent buttons, in the order we try them. Both sites rotate between
# a few CMP vendors depending on region.
CONSENT_SELECTORS = [
    "button#onetrust-accept-btn-handler",
    "button[data-testid='cookie-accept-all']",
    "button[aria-label='Accept all']",
    "button:has-text('Accept all')",
    "button:has-text('Accept All')",
    "button:has-text('Aceptar todo')",
    "[data-testid='consent-accept']",
    "#cookieBannerAcceptButton",
]

# If any of these show up, we are being challenged rather than served.
#
# Match on the distinctive fragment, not the full sentence. Skyscanner's wall
# reads "Are you a person or a robot?", which the older "are you a robot"
# marker missed by two words -- so the run treated a challenge page as a slow
# results page and spent 60s selector timeouts and three retries on it, per
# request. A missed marker is expensive; a slightly loose one is not.
BLOCK_MARKERS = [
    "captcha",
    "px-captcha",
    "or a robot",
    "are you a robot",
    "are you a human",
    "unusual traffic",
    "access denied",
    "verify you are human",
    "verify you are a human",
    "please enable javascript and cookies",
    "checking your browser",
    "request blocked",
]


def shared_session(config) -> "BrowserSession":  # noqa: ANN001
    """Build the one session every scraper in a run should share.

    Playwright's sync API runs its event loop in the calling thread, so a
    second `sync_playwright().start()` in that thread fails outright with
    "Sync API inside the asyncio loop" -- which is what happens when each
    provider builds its own session and they run back to back. One session is
    also one browser process, one cookie jar and one place to pace requests.
    """
    scraping = config.scraping
    return BrowserSession(
        headless=scraping.get("headless", True),
        timeout_seconds=scraping.get("page_timeout_seconds", 60),
        min_delay=scraping.get("min_delay_seconds", 3.0),
        max_delay=scraping.get("max_delay_seconds", 8.0),
        capture_dir=config.cache_dir / "captures",
    )


class BrowserSession:
    """A single Chromium context reused across many searches."""

    def __init__(
        self,
        headless: bool = True,
        timeout_seconds: float = 60.0,
        min_delay: float = 3.0,
        max_delay: float = 8.0,
        capture_dir: Path | None = None,
    ) -> None:
        self.headless = headless
        self.timeout_ms = int(timeout_seconds * 1000)
        self.min_delay = min_delay
        self.max_delay = max_delay
        self.capture_dir = capture_dir
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        if self._context is not None:
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover - environment issue
            raise RuntimeError(
                "Playwright is not installed. Run:\n"
                "  pip install playwright\n"
                "  python -m playwright install chromium"
            ) from exc

        self._playwright = sync_playwright().start()
        try:
            self._browser = self._playwright.chromium.launch(
                headless=self.headless,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--no-sandbox",
                ],
            )
        except Exception as exc:  # pragma: no cover - environment issue
            self._playwright.stop()
            raise RuntimeError(
                "Could not launch Chromium. Run "
                "`python -m playwright install chromium` first.\n"
                f"Original error: {exc}"
            ) from exc

        self._context = self._browser.new_context(
            user_agent=USER_AGENT,
            viewport={"width": 1440, "height": 900},
            locale="en-GB",
            timezone_id="Europe/Madrid",
            extra_http_headers={"Accept-Language": "en-GB,en;q=0.9,es;q=0.8"},
        )
        self._context.set_default_timeout(self.timeout_ms)
        # navigator.webdriver is the single most-checked automation tell.
        self._context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )

    def close(self) -> None:
        for closer in (self._context, self._browser):
            try:
                if closer is not None:
                    closer.close()
            except Exception:  # pragma: no cover - best effort teardown
                pass
        try:
            if self._playwright is not None:
                self._playwright.stop()
        except Exception:  # pragma: no cover
            pass
        self._context = self._browser = self._playwright = None

    def __enter__(self) -> "BrowserSession":
        self.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    # -- page handling ------------------------------------------------------

    @contextmanager
    def page(self, capture_json: bool = True) -> Iterator[tuple[Any, list[dict]]]:
        """Yield a fresh page and a list that accumulates captured JSON bodies.

        The captured payloads are the site's own internal API responses. DOM
        selectors rot every few weeks; those payloads are the raw material for
        repairing a parser when they do.
        """
        self.start()
        page = self._context.new_page()
        captured: list[dict] = []

        if capture_json:

            def _on_response(response) -> None:  # noqa: ANN001
                ctype = (response.headers or {}).get("content-type", "")
                if "application/json" not in ctype:
                    return
                url = response.url
                if not any(
                    hint in url.lower()
                    for hint in ("search", "poll", "flight", "itinerar", "result")
                ):
                    return
                try:
                    captured.append({"url": url, "body": response.json()})
                except Exception:
                    pass  # streaming/aborted bodies are not worth chasing

            page.on("response", _on_response)

        try:
            yield page, captured
        finally:
            try:
                page.close()
            except Exception:  # pragma: no cover
                pass

    def dismiss_consent(self, page: Any) -> None:
        """Click through whichever cookie wall is showing, if any."""
        for selector in CONSENT_SELECTORS:
            try:
                element = page.locator(selector).first
                if element.is_visible(timeout=1200):
                    element.click(timeout=2500)
                    page.wait_for_timeout(600)
                    log.debug("Dismissed consent via %s", selector)
                    return
            except Exception:
                continue

    @staticmethod
    def looks_blocked(page: Any) -> bool:
        """Heuristic bot-wall detection."""
        try:
            title = (page.title() or "").lower()
            body = (page.inner_text("body")[:3000] or "").lower()
        except Exception:
            return False
        haystack = f"{title} {body}"
        return any(marker in haystack for marker in BLOCK_MARKERS)

    def polite_pause(self) -> None:
        """Jittered delay between requests."""
        time.sleep(random.uniform(self.min_delay, self.max_delay))

    #: Cap on a single capture file. Payloads are dropped whole to stay under
    #: it -- truncating the text mid-object would leave a file that no tool
    #: (including this one) can parse, which defeats the point of keeping it.
    CAPTURE_BYTE_LIMIT = 8_000_000

    def dump_capture(self, name: str, captured: list[dict]) -> None:
        """Persist intercepted JSON for offline parsing and parser repair."""
        if not self.capture_dir or not captured:
            return
        import json

        self.capture_dir.mkdir(parents=True, exist_ok=True)
        path = self.capture_dir / f"{name}.json"

        payloads = list(captured)
        while payloads:
            text = json.dumps(payloads, indent=2, default=str)
            if len(text.encode("utf-8")) <= self.CAPTURE_BYTE_LIMIT:
                break
            # Drop the newest first: the early polls carry the leg/segment
            # index that every later payload refers back to.
            payloads.pop()
        else:
            log.debug("Capture %s: every payload exceeds the size cap", name)
            return

        try:
            path.write_text(text, encoding="utf-8")
            log.debug(
                "Wrote %d/%d captured payloads to %s",
                len(payloads), len(captured), path,
            )
        except OSError as exc:
            log.debug("Could not write capture %s: %s", path, exc)


def parse_duration_text(text: str) -> int | None:
    """'13h 45m' / '13 h 45' / '2h' -> minutes."""
    import re

    if not text:
        return None
    hours = re.search(r"(\d+)\s*h", text, re.I)
    minutes = re.search(r"(\d+)\s*m", text, re.I)
    if not hours and not minutes:
        return None
    return (int(hours.group(1)) * 60 if hours else 0) + (
        int(minutes.group(1)) if minutes else 0
    )


#: Symbols and codes a result card might price in. `$` is deliberately mapped
#: to USD: on the sites we scrape a bare dollar sign is a US dollar, and the
#: alternative -- assuming it is whatever the run asked for -- is the failure
#: mode this exists to prevent.
CURRENCY_MARKERS: list[tuple[str, str]] = [
    ("EUR", "EUR"), ("USD", "USD"), ("GBP", "GBP"), ("JPY", "JPY"),
    ("CHF", "CHF"), ("SEK", "SEK"), ("NOK", "NOK"), ("DKK", "DKK"),
    ("PLN", "PLN"), ("CZK", "CZK"), ("AED", "AED"), ("HKD", "HKD"),
    ("SGD", "SGD"), ("CAD", "CAD"), ("AUD", "AUD"), ("KRW", "KRW"),
    ("€", "EUR"), ("£", "GBP"), ("¥", "JPY"), ("₩", "KRW"), ("$", "USD"),
]


def detect_currency(text: str) -> str | None:
    """Currency a price string is quoted in, or None if it says nothing.

    Three-letter codes are checked before symbols so "US$" and "CA$" cannot be
    read as each other.
    """
    if not text:
        return None
    upper = str(text).upper()
    for marker, code in CURRENCY_MARKERS:
        if marker in upper:
            return code
    return None


def parse_price_text(text: str) -> float | None:
    """'€1,234' / '1.234 €' / 'EUR 1234.00' -> 1234.0"""
    import re

    if not text:
        return None
    cleaned = re.sub(r"[^\d.,]", "", text)
    if not cleaned:
        return None

    if "," in cleaned and "." in cleaned:
        # Both present: whichever comes last is the decimal separator.
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned or "." in cleaned:
        # Only one separator kind. A single occurrence followed by exactly
        # three digits is a thousands separator -- "1.234" is 1234 euros, not
        # 1.234 euros, and prices never carry three decimal places.
        sep = "," if "," in cleaned else "."
        if cleaned.count(sep) > 1:
            cleaned = cleaned.replace(sep, "")          # 1.234.567
        elif re.search(rf"\{sep}\d{{3}}$", cleaned):
            cleaned = cleaned.replace(sep, "")          # 1.234 / 1,234
        else:
            cleaned = cleaned.replace(sep, ".")         # 1234,56 / 1234.56

    try:
        return float(cleaned)
    except ValueError:
        return None
