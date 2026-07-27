"""Momondo scraper.

Momondo is Kayak-owned and renders results client-side after a polling phase,
so this waits for the poll to settle before reading the DOM.

Selectors WILL rot -- Momondo ships obfuscated, rotating class names. They are
isolated in SELECTORS below so repairing the parser is a single edit. Every run
also dumps the site's own intercepted JSON to `.cache/captures/`, which is the
fastest way to work out what the new shape is.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from ..models import Itinerary, Journey, Segment
from .base import ProviderBlocked, ProviderError, SearchProvider, SearchRequest
from .browser import BrowserSession, parse_duration_text, parse_price_text

log = logging.getLogger(__name__)

BASE = "https://www.momondo.com"

# ---------------------------------------------------------------------------
# Edit here when the parser breaks. Each entry is a list of fallbacks, tried
# in order, so an added alternative never breaks the existing one.
# ---------------------------------------------------------------------------
SELECTORS = {
    "result_card": [
        "div[data-resultid]",
        "div[class*='nrc6-inner']",
        "[class*='resultWrapper']",
    ],
    "price": [
        "[class*='price-text']",
        "[class*='f8F1-price']",
        "div[class*='Price'] span",
    ],
    "airline": [
        "[class*='operator-text']",
        "[class*='J0g6']",
        "img[alt][class*='logo']",
    ],
    "times": [
        "[class*='vmXl-mod-variant-large']",
        "div[class*='depart-time'], div[class*='arrival-time']",
    ],
    "duration": [
        "[class*='xdW8'] [class*='vmXl']",
        "[class*='duration']",
    ],
    "stops": [
        "[class*='stops-text']",
        "[class*='JWEO']",
    ],
    "route": [
        "[class*='EFvI'] [class*='c_cgF']",
        "[class*='airport-codes']",
    ],
    "results_ready": [
        "div[data-resultid]",
        "[class*='nrc6']",
    ],
}


class MomondoProvider(SearchProvider):
    name = "momondo"
    provides_aircraft = False       # Momondo does not expose equipment codes
    supports_price_grid = False

    def __init__(self, config) -> None:  # noqa: ANN001
        super().__init__(config)
        scraping = config.scraping
        self.session = BrowserSession(
            headless=scraping.get("headless", True),
            timeout_seconds=scraping.get("page_timeout_seconds", 60),
            min_delay=scraping.get("min_delay_seconds", 3.0),
            max_delay=scraping.get("max_delay_seconds", 8.0),
            capture_dir=config.cache_dir / "captures",
        )
        self.retries = int(scraping.get("retries", 2))

    # -- URLs ---------------------------------------------------------------

    def build_url(self, request: SearchRequest) -> str:
        cabin = {
            "ECONOMY": "",
            "PREMIUM_ECONOMY": "/premium",
            "BUSINESS": "/business",
            "FIRST": "/first",
        }.get(request.cabin, "")
        travellers = f"?sort=bestflight_a&adults={request.adults}"
        return (
            f"{BASE}/flight-search/"
            f"{request.origin}-{request.destination}/"
            f"{request.pair.depart:%Y-%m-%d}/{request.pair.ret:%Y-%m-%d}"
            f"{cabin}{travellers}"
        )

    # -- search -------------------------------------------------------------

    def search(self, request: SearchRequest) -> list[Itinerary]:
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 2):
            try:
                return self._search_once(request)
            except ProviderBlocked:
                raise  # retrying a bot wall just deepens the hole
            except (ProviderError, Exception) as exc:
                last_error = exc
                log.debug(
                    "Momondo attempt %d/%d failed for %s: %s",
                    attempt, self.retries + 1, request, exc,
                )
                if attempt <= self.retries:
                    self.session.polite_pause()
        raise ProviderError(f"Momondo failed for {request}: {last_error}")

    def _search_once(self, request: SearchRequest) -> list[Itinerary]:
        url = self.build_url(request)
        with self.session.page() as (page, captured):
            page.goto(url, wait_until="domcontentloaded")
            self.session.dismiss_consent(page)

            if self.session.looks_blocked(page):
                raise ProviderBlocked(
                    "Momondo served a bot check instead of results. Try "
                    "scraping.headless: false, lower scraping.concurrency, or "
                    "rely on the Amadeus provider for this run."
                )

            self._wait_for_results(page)
            cards = self._locate_cards(page)
            self.session.dump_capture(
                f"momondo_{request.cache_key('momondo')}", captured
            )

            if not cards:
                raise ProviderError(
                    "Momondo returned no parseable result cards. The page "
                    "layout has probably changed -- inspect the dumped JSON "
                    f"in {self.session.capture_dir} and update SELECTORS in "
                    "flightsearch/providers/momondo.py."
                )

            results: list[Itinerary] = []
            for card in cards[:40]:
                parsed = self._parse_card(card, request)
                if parsed:
                    results.append(parsed)
            return results

    def _wait_for_results(self, page) -> None:  # noqa: ANN001
        """Momondo streams results in; wait for the poll to settle."""
        for selector in SELECTORS["results_ready"]:
            try:
                page.wait_for_selector(selector, timeout=self.session.timeout_ms)
                break
            except Exception:
                continue
        # Let late-arriving cheaper results land before reading the DOM.
        page.wait_for_timeout(4000)
        try:
            page.wait_for_load_state("networkidle", timeout=12000)
        except Exception:
            pass

    def _locate_cards(self, page):  # noqa: ANN001, ANN202
        for selector in SELECTORS["result_card"]:
            cards = page.locator(selector)
            if cards.count() > 0:
                return [cards.nth(i) for i in range(cards.count())]
        return []

    # -- parsing ------------------------------------------------------------

    @staticmethod
    def _first_text(card, selectors: list[str]) -> str:  # noqa: ANN001
        for selector in selectors:
            try:
                node = card.locator(selector).first
                if node.count() == 0:
                    continue
                text = (node.inner_text(timeout=1500) or "").strip()
                if text:
                    return text
            except Exception:
                continue
        return ""

    @staticmethod
    def _all_text(card, selectors: list[str]) -> list[str]:  # noqa: ANN001
        for selector in selectors:
            try:
                nodes = card.locator(selector)
                count = nodes.count()
                if count == 0:
                    continue
                out = []
                for i in range(count):
                    text = (nodes.nth(i).inner_text(timeout=1200) or "").strip()
                    if text:
                        out.append(text)
                if out:
                    return out
            except Exception:
                continue
        return []

    def _parse_card(  # noqa: ANN001
        self, card, request: SearchRequest
    ) -> Itinerary | None:
        price = parse_price_text(self._first_text(card, SELECTORS["price"]))
        if price is None:
            return None

        time_blocks = self._all_text(card, SELECTORS["times"])
        duration_blocks = self._all_text(card, SELECTORS["duration"])
        stop_blocks = self._all_text(card, SELECTORS["stops"])
        airline = self._first_text(card, SELECTORS["airline"])

        if len(time_blocks) < 2:
            return None

        out_journey = self._build_journey(
            time_text=time_blocks[0],
            duration_text=duration_blocks[0] if duration_blocks else "",
            stops_text=stop_blocks[0] if stop_blocks else "",
            origin=request.origin,
            destination=request.destination,
            travel_date=request.pair.depart,
            carrier=self._carrier_code(airline),
        )
        in_journey = self._build_journey(
            time_text=time_blocks[1],
            duration_text=duration_blocks[1] if len(duration_blocks) > 1 else "",
            stops_text=stop_blocks[1] if len(stop_blocks) > 1 else "",
            origin=request.destination,
            destination=request.origin,
            travel_date=request.pair.ret,
            carrier=self._carrier_code(airline),
        )
        if out_journey is None or in_journey is None:
            return None

        return Itinerary(
            outbound=out_journey,
            inbound=in_journey,
            price=price,
            currency=request.currency,
            source=self.name,
            deep_link=self.build_url(request),
            self_transfer="hacker" in airline.lower(),
        )

    @staticmethod
    def _carrier_code(airline_text: str) -> str:
        """Best-effort IATA code from a displayed airline name."""
        from ..reference.airlines import AIRLINE_NAMES

        if not airline_text:
            return "??"
        cleaned = airline_text.strip()
        # Exact two-letter code already?
        if re.fullmatch(r"[A-Z0-9]{2}", cleaned):
            return cleaned
        lowered = cleaned.lower()
        for code, name in AIRLINE_NAMES.items():
            if name.lower() in lowered or lowered in name.lower():
                return code
        return "??"

    def _build_journey(
        self,
        time_text: str,
        duration_text: str,
        stops_text: str,
        origin: str,
        destination: str,
        travel_date,
        carrier: str,
    ) -> Journey | None:
        """Reconstruct a Journey from the coarse card summary.

        Momondo's card shows endpoint times, a total duration and a stop count
        -- not per-segment detail. We synthesise a single pseudo-segment that
        carries the right endpoints and elapsed time, and record the real stop
        count so scoring is not misled. Amadeus enrichment fills in the actual
        per-segment breakdown where it can match the itinerary.
        """
        times = re.findall(r"(\d{1,2}):(\d{2})\s*(am|pm)?", time_text, re.I)
        if len(times) < 2:
            return None

        def to_dt(match, base_date):  # noqa: ANN001, ANN202
            hour, minute, meridiem = int(match[0]), int(match[1]), (match[2] or "")
            if meridiem.lower() == "pm" and hour != 12:
                hour += 12
            elif meridiem.lower() == "am" and hour == 12:
                hour = 0
            return datetime.combine(base_date, datetime.min.time()).replace(
                hour=hour, minute=minute
            )

        departure = to_dt(times[0], travel_date)
        arrival = to_dt(times[1], travel_date)
        duration = parse_duration_text(duration_text)
        if duration:
            arrival = departure + timedelta(minutes=duration)
        elif arrival <= departure:
            arrival += timedelta(days=1)

        stops = 0
        match = re.search(r"(\d+)\s*stop", stops_text, re.I)
        if match:
            stops = int(match.group(1))
        elif "nonstop" in stops_text.lower() or "direct" in stops_text.lower():
            stops = 0

        segment = Segment(
            carrier=carrier,
            flight_number="",
            origin=origin,
            destination=destination,
            departure=departure,
            arrival=arrival,
            aircraft_code=None,
        )
        return Journey(segments=[segment], reported_stops=stops)

    def pause(self) -> None:
        self.session.polite_pause()

    def close(self) -> None:
        self.session.close()
