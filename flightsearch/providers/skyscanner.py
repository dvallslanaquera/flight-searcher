"""Skyscanner scraper.

Like Momondo, this reads the site's own search API rather than the rendered
cards -- see the module docstring in `momondo.py` for why. Skyscanner's
`web-unified-search` response carries per-segment marketing *and* operating
carriers, real elapsed durations, stop counts and an explicit self-transfer
flag, none of which the cards expose reliably.

Two differences from Momondo worth knowing:

- Skyscanner honours the `currency` URL parameter, so fares usually arrive in
  the currency that was asked for. They are still checked and converted, on
  the principle that an ignored parameter must not become a mislabelled fare.
- It does **not** report equipment types. Aircraft data comes from Momondo;
  where both sources see the same trip, the reconciler keeps the record that
  carries it.

The DOM parser is kept as a fallback. Its `data-testid` selectors were the
primary path until they stopped matching, which is the failure this replaced.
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

# URL fragment of the internal endpoint worth parsing.
SEARCH_URL_HINT = "web-unified-search"

# Results stream in over several responses; the first one reports
# `status: incomplete`. Same bounded settle as Momondo.
POLL_SETTLE_INTERVAL_MS = 1500
POLL_SETTLE_MAX_CHECKS = 8

# DOM fallback only -- reading a card costs a round trip per field.
MAX_DOM_CARDS = 40


# ---------------------------------------------------------------------------
# Search payload parsing -- the primary path
# ---------------------------------------------------------------------------


def _index_payloads(captured: list[dict]) -> list[dict]:
    """Every itinerary the search returned, de-duplicated by id.

    Skyscanner re-sends results as the poll firms prices up, so the last copy
    of an id wins.
    """
    results: dict[str, dict] = {}
    for entry in captured:
        if SEARCH_URL_HINT not in str(entry.get("url", "")):
            continue
        body = entry.get("body")
        if not isinstance(body, dict):
            continue
        itineraries = body.get("itineraries")
        if not isinstance(itineraries, dict):
            continue
        for result in itineraries.get("results") or []:
            if isinstance(result, dict) and result.get("id"):
                results[result["id"]] = result
    return list(results.values())


def _place_code(node: dict | None) -> str:
    """IATA code out of one of Skyscanner's nested place objects."""
    if not isinstance(node, dict):
        return ""
    for key in ("flightPlaceId", "displayCode", "id"):
        value = node.get(key)
        if isinstance(value, str) and value:
            return value.upper()
    return ""


def _looks_like_iata(value: object) -> bool:
    """Two characters, alphanumeric, at least one letter.

    Rules out Skyscanner's internal numeric aliases, which are the same
    length as a real code -- Etihad arrives as `alternateId: "60"`.
    """
    return (
        isinstance(value, str)
        and len(value) == 2
        and value.isalnum()
        and any(ch.isalpha() for ch in value)
    )


def _carrier_of(node: dict | None) -> str:
    """IATA code from a marketing/operating carrier object.

    `displayCode` is the real code. `alternateId` is a Skyscanner-internal
    alias that usually matches it and sometimes does not -- Etihad is
    `alternateId: "60", displayCode: "EY"`, Lufthansa City Airlines is
    `"AP"` against `"VL"` -- so it is consulted last, and only if it looks
    like a code at all.
    """
    if not isinstance(node, dict):
        return ""
    if _looks_like_iata(node.get("displayCode")):
        return str(node["displayCode"]).upper()
    named = code_for_name(node.get("name"))
    if named:
        return named
    if _looks_like_iata(node.get("alternateId")):
        return str(node["alternateId"]).upper()
    return ""


def _segment_from_payload(raw: dict) -> Segment | None:
    """One flown sector. Skyscanner reports no equipment type."""
    try:
        departure = datetime.fromisoformat(raw["departure"])
        arrival = datetime.fromisoformat(raw["arrival"])
    except (KeyError, TypeError, ValueError):
        return None

    carrier = _carrier_of(raw.get("marketingCarrier"))
    if not carrier:
        return None

    duration = raw.get("durationInMinutes")
    return Segment(
        carrier=carrier,
        flight_number=str(raw.get("flightNumber") or ""),
        origin=_place_code(raw.get("origin")),
        destination=_place_code(raw.get("destination")),
        departure=departure,
        arrival=arrival,
        operating_carrier=_carrier_of(raw.get("operatingCarrier")) or carrier,
        aircraft_code=None,
        duration_minutes=int(duration) if isinstance(duration, int) else None,
    )


def _journey_from_payload(leg: dict) -> Journey | None:
    """One direction of travel, with its stated elapsed time."""
    if not isinstance(leg, dict):
        return None

    built: list[Segment] = []
    for raw in leg.get("segments") or []:
        segment = _segment_from_payload(raw)
        if segment is None:
            return None  # a partial journey is worse than no journey
        built.append(segment)
    if not built:
        return None

    stops = leg.get("stopCount")
    journey = Journey(
        segments=built,
        reported_stops=int(stops) if isinstance(stops, int) else len(built) - 1,
    )

    # As with Momondo: timestamps are local to each airport, so the journey's
    # own arrival-minus-departure is off by the timezone difference.
    stated = leg.get("durationInMinutes")
    if isinstance(stated, (int, float)) and stated > 0:
        journey.reported_duration_minutes = int(stated)
    else:
        journey.reported_duration_minutes = sum(
            s.duration_minutes or 0 for s in built
        ) + sum(minutes for _airport, minutes in journey.layovers)

    return journey


def _price_from_payload(
    result: dict, currency: str
) -> tuple[float | None, bool]:
    """Fare converted to `currency`. Returns (price, currency_known)."""
    price = result.get("price") or {}
    amount = price.get("raw")
    if not isinstance(amount, (int, float)) or amount <= 0:
        # Fall back to the cheapest agent quote.
        quotes = [
            option.get("price", {}).get("amount")
            for option in result.get("pricingOptions") or []
        ]
        quotes = [q for q in quotes if isinstance(q, (int, float)) and q > 0]
        if not quotes:
            return None, True
        amount = min(quotes)

    quoted = detect_currency(price.get("formatted", "")) or currency
    converted = fx.convert(float(amount), quoted, currency)
    if converted is None:
        return None, False
    return round(converted, 2), True


def parse_search_payloads(
    captured: list[dict],
    request: SearchRequest,
    fallback_link: str | None = None,
) -> tuple[list[Itinerary], int]:
    """Turn intercepted search responses into itineraries.

    Returns (itineraries, dropped_for_unknown_currency). Module-level and
    dependency-free so a saved capture can be replayed through it offline.
    """
    itineraries: list[Itinerary] = []
    unpriced = 0

    for result in _index_payloads(captured):
        legs = result.get("legs") or []
        if len(legs) != 2:
            continue  # not a round trip as we asked for it

        outbound = _journey_from_payload(legs[0])
        inbound = _journey_from_payload(legs[1])
        if outbound is None or inbound is None:
            continue

        price, currency_known = _price_from_payload(result, request.currency)
        if price is None:
            if not currency_known:
                unpriced += 1
            continue

        # A "protected" self-transfer is still two tickets, but Skyscanner
        # underwrites the missed connection -- which is exactly what the
        # penalty is for, so only unprotected ones count.
        self_transfer = bool(result.get("isSelfTransfer")) and not bool(
            result.get("isProtectedSelfTransfer")
        )

        itineraries.append(
            Itinerary(
                outbound=outbound,
                inbound=inbound,
                price=price,
                currency=request.currency,
                source="skyscanner",
                deep_link=fallback_link,
                self_transfer=self_transfer,
            )
        )

    return itineraries, unpriced


# ---------------------------------------------------------------------------
# DOM fallback. Only reached when the payload above yields nothing.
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
            self._wait_for_payloads(page, captured)
            # Dump before parsing: if the parse throws, the evidence survives.
            self.session.dump_capture(
                f"skyscanner_{request.cache_key('skyscanner')}", captured
            )

            results, unpriced = parse_search_payloads(captured, request, url)
            if unpriced:
                self.record_error(
                    f"{request}: {unpriced} itineraries dropped -- their fares "
                    f"were quoted in a currency with no known "
                    f"{request.currency} rate."
                )
            if results:
                log.debug(
                    "Skyscanner %s: %d itineraries from payload",
                    request, len(results),
                )
                return results

            # No usable payload: the API shape has moved. Fall back to the DOM.
            log.debug(
                "Skyscanner %s: no parseable payload, falling back to DOM",
                request,
            )
            cards = self._locate_cards(page)
            if not cards:
                raise ProviderError(
                    "Skyscanner returned neither a parseable search payload "
                    "nor result cards. Inspect the dumped JSON in "
                    f"{self.session.capture_dir}; update "
                    "parse_search_payloads or SELECTORS in "
                    "flightsearch/providers/skyscanner.py."
                )

            parsed: list[Itinerary] = []
            for card in cards[:MAX_DOM_CARDS]:
                itinerary = self._parse_card(card, request)
                if itinerary:
                    parsed.append(itinerary)
            return parsed

    def _wait_for_payloads(self, page, captured: list[dict]) -> None:  # noqa: ANN001
        """Wait until the search responses stop arriving.

        The first response comes back `status: incomplete` with a handful of
        results; the cheaper options land in later ones. Bounded so a site
        that never settles cannot hang the run.
        """
        stable = 0
        seen = len(captured)
        for _ in range(POLL_SETTLE_MAX_CHECKS):
            page.wait_for_timeout(POLL_SETTLE_INTERVAL_MS)
            if len(captured) == seen:
                stable += 1
                if stable >= 2:
                    return
            else:
                stable = 0
                seen = len(captured)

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
