"""Skyscanner scraper.

Skyscanner runs stricter bot detection than Momondo and its result markup is
heavily test-id driven, which is actually good news: `data-testid` attributes
change less often than obfuscated class names.

As with Momondo, selectors live in one block and every run dumps the site's own
intercepted JSON to `.cache/captures/` for when they do change.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from .. import fx
from ..models import Itinerary, Journey, Segment
from ..reference.airlines import code_for_name
from .base import ProviderBlocked, ProviderError, SearchProvider, SearchRequest
from .browser import (
    BrowserSession,
    detect_currency,
    parse_duration_text,
    parse_price_text,
)

log = logging.getLogger(__name__)

BASE = "https://www.skyscanner.net"

CABIN_SLUGS = {
    "ECONOMY": "economy",
    "PREMIUM_ECONOMY": "premiumeconomy",
    "BUSINESS": "business",
    "FIRST": "first",
}

# ---------------------------------------------------------------------------
# Edit here when the parser breaks.
# ---------------------------------------------------------------------------
SELECTORS = {
    "result_card": [
        "[data-testid='itinerary-card']",
        "div[class*='FlightsResults_result']",
        "[class*='ItineraryCard']",
    ],
    "price": [
        "[data-testid='price']",
        "[class*='Price_mainPriceContainer']",
        "[class*='price']",
    ],
    "leg": [
        "[data-testid='itinerary-leg']",
        "[class*='LegDetails_container']",
        "[class*='Leg_container']",
    ],
    "leg_departure_time": [
        "[data-testid='departure-time']",
        "[class*='LegInfo_routePartialDepart'] [class*='time']",
    ],
    "leg_arrival_time": [
        "[data-testid='arrival-time']",
        "[class*='LegInfo_routePartialArrive'] [class*='time']",
    ],
    "leg_duration": [
        "[data-testid='duration']",
        "[class*='LegInfo_routePartialDuration']",
    ],
    "leg_stops": [
        "[data-testid='stops']",
        "[class*='LegInfo_stopsLabelContainer']",
    ],
    "carrier": [
        "[data-testid='carrier-logo'] img",
        "img[class*='LogoImage']",
        "[class*='AirlineLogo'] img",
    ],
    "self_transfer": [
        "[data-testid='multi-booking-badge']",
        ":has-text('Self transfer')",
    ],
    "results_ready": [
        "[data-testid='itinerary-card']",
        "[class*='FlightsResults_result']",
    ],
}


class SkyscannerProvider(SearchProvider):
    name = "skyscanner"
    provides_aircraft = False
    supports_price_grid = False

    def __init__(  # noqa: ANN001
        self, config, session: BrowserSession | None = None
    ) -> None:
        super().__init__(config)
        scraping = config.scraping
        if session is None:
            from .browser import shared_session

            session = shared_session(config)
        self.session = session
        self.retries = int(scraping.get("retries", 2))

    # -- URLs ---------------------------------------------------------------

    def build_url(self, request: SearchRequest) -> str:
        cabin = CABIN_SLUGS.get(request.cabin, "economy")
        return (
            f"{BASE}/transport/flights/"
            f"{request.origin.lower()}/{request.destination.lower()}/"
            f"{request.pair.depart:%y%m%d}/{request.pair.ret:%y%m%d}/"
            f"?adultsv2={request.adults}"
            f"&cabinclass={cabin}"
            f"&currency={request.currency}"
            f"&preferdirects=false"
        )

    # -- search -------------------------------------------------------------

    def search(self, request: SearchRequest) -> list[Itinerary]:
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 2):
            try:
                return self._search_once(request)
            except ProviderBlocked:
                raise
            except Exception as exc:
                last_error = exc
                log.debug(
                    "Skyscanner attempt %d/%d failed for %s: %s",
                    attempt, self.retries + 1, request, exc,
                )
                if attempt <= self.retries:
                    self.session.polite_pause()
        raise ProviderError(f"Skyscanner failed for {request}: {last_error}")

    def _search_once(self, request: SearchRequest) -> list[Itinerary]:
        url = self.build_url(request)
        with self.session.page() as (page, captured):
            page.goto(url, wait_until="domcontentloaded")
            self.session.dismiss_consent(page)

            if self.session.looks_blocked(page):
                raise ProviderBlocked(
                    "Skyscanner served a bot check. It is the stricter of the "
                    "two sites -- try scraping.headless: false, raise "
                    "min_delay_seconds, or lean on Amadeus for this run."
                )

            self._wait_for_results(page)
            cards = self._locate_cards(page)
            self.session.dump_capture(
                f"skyscanner_{request.cache_key('skyscanner')}", captured
            )

            if not cards:
                raise ProviderError(
                    "Skyscanner returned no parseable result cards. Inspect "
                    f"the dumped JSON in {self.session.capture_dir} and "
                    "update SELECTORS in "
                    "flightsearch/providers/skyscanner.py."
                )

            results: list[Itinerary] = []
            for card in cards[:40]:
                parsed = self._parse_card(card, request)
                if parsed:
                    results.append(parsed)
            return results

    def _wait_for_results(self, page) -> None:  # noqa: ANN001
        for selector in SELECTORS["results_ready"]:
            try:
                page.wait_for_selector(
                    selector, timeout=self.session.timeout_ms
                )
                break
            except Exception:
                continue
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
    def _first_text(node, selectors: list[str]) -> str:  # noqa: ANN001
        for selector in selectors:
            try:
                found = node.locator(selector).first
                if found.count() == 0:
                    continue
                text = (found.inner_text(timeout=1500) or "").strip()
                if text:
                    return text
            except Exception:
                continue
        return ""

    @staticmethod
    def _first_attr(node, selectors: list[str], attr: str) -> str:  # noqa: ANN001
        for selector in selectors:
            try:
                found = node.locator(selector).first
                if found.count() == 0:
                    continue
                value = found.get_attribute(attr, timeout=1500)
                if value:
                    return value.strip()
            except Exception:
                continue
        return ""

    def _parse_card(
        self, card, request: SearchRequest
    ) -> Itinerary | None:  # noqa: ANN001
        price_text = self._first_text(card, SELECTORS["price"])
        price = parse_price_text(price_text)
        if price is None:
            return None

        # The URL asks for `currency`, but honour whatever the card actually
        # says: an ignored parameter must not become a mislabelled fare.
        quoted = detect_currency(price_text) or request.currency
        converted = fx.convert(price, quoted, request.currency)
        if converted is None:
            return None
        price = round(converted, 2)

        legs = []
        for selector in SELECTORS["leg"]:
            found = card.locator(selector)
            if found.count() >= 2:
                legs = [found.nth(i) for i in range(found.count())]
                break
        if len(legs) < 2:
            return None

        carrier = self._carrier_code(
            self._first_attr(card, SELECTORS["carrier"], "alt")
        )
        self_transfer = bool(
            self._first_text(card, SELECTORS["self_transfer"])
        )

        outbound = self._build_journey(
            legs[0], request.origin, request.destination,
            request.pair.depart, carrier,
        )
        inbound = self._build_journey(
            legs[1], request.destination, request.origin,
            request.pair.ret, carrier,
        )
        if outbound is None or inbound is None:
            return None

        return Itinerary(
            outbound=outbound,
            inbound=inbound,
            price=price,
            currency=request.currency,
            source=self.name,
            deep_link=self.build_url(request),
            self_transfer=self_transfer,
        )

    @staticmethod
    def _carrier_code(alt_text: str) -> str:
        """IATA code from a logo's alt text, or "??" if unrecognised."""
        return code_for_name(alt_text) or "??"

    def _build_journey(
        self, leg, origin: str, destination: str, travel_date, carrier: str
    ) -> Journey | None:  # noqa: ANN001
        depart_text = self._first_text(leg, SELECTORS["leg_departure_time"])
        arrive_text = self._first_text(leg, SELECTORS["leg_arrival_time"])
        duration_text = self._first_text(leg, SELECTORS["leg_duration"])
        stops_text = self._first_text(leg, SELECTORS["leg_stops"])

        # Fall back to sweeping the whole leg for two HH:MM values.
        if not depart_text or not arrive_text:
            try:
                blob = leg.inner_text(timeout=2000)
            except Exception:
                return None
            times = re.findall(r"\b(\d{1,2}):(\d{2})\b", blob)
            if len(times) < 2:
                return None
            depart_text = f"{times[0][0]}:{times[0][1]}"
            arrive_text = f"{times[1][0]}:{times[1][1]}"
            if not duration_text:
                duration_text = blob
            if not stops_text:
                stops_text = blob

        departure = self._to_datetime(depart_text, travel_date)
        arrival = self._to_datetime(arrive_text, travel_date)
        if departure is None or arrival is None:
            return None

        duration = parse_duration_text(duration_text)
        if duration:
            arrival = departure + timedelta(minutes=duration)
        elif arrival <= departure:
            arrival += timedelta(days=1)

        stops = 0
        match = re.search(r"(\d+)\s*stop", stops_text, re.I)
        if match:
            stops = int(match.group(1))
        elif re.search(r"direct|non-?stop", stops_text, re.I):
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

    @staticmethod
    def _to_datetime(text: str, travel_date) -> datetime | None:  # noqa: ANN001
        match = re.search(r"(\d{1,2}):(\d{2})\s*(am|pm)?", text, re.I)
        if not match:
            return None
        hour, minute = int(match.group(1)), int(match.group(2))
        meridiem = (match.group(3) or "").lower()
        if meridiem == "pm" and hour != 12:
            hour += 12
        elif meridiem == "am" and hour == 12:
            hour = 0
        return datetime.combine(travel_date, datetime.min.time()).replace(
            hour=hour, minute=minute
        )

    def pause(self) -> None:
        self.session.polite_pause()

    def close(self) -> None:
        self.session.close()
