"""Momondo scraper.

Momondo is Kayak-owned and renders results client-side by polling its own
search API. We read that API's responses rather than the rendered cards.

That is a deliberate choice. The cards are obfuscated, rotating class names
that show a summary -- endpoint times, a stop count, one airline label -- while
the JSON behind them carries every segment with its carrier, flight number,
airports, times and equipment type, plus the currency the fare is actually
quoted in. Parsing the payload gets better data and stops the parser breaking
every time a class name changes.

The DOM parser is kept as a fallback for the day the API shape moves; its
selectors are isolated in SELECTORS below. Every run dumps the intercepted
payloads to `.cache/captures/`, which is where to look when either breaks.

Prices are converted from whatever currency the site served -- Momondo quotes
by geolocation, and will hand a EUR-configured run a USD number without saying
so.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from .. import fx
from ..models import Itinerary, Journey, Segment
from ..reference.aircraft import code_for_type_name
from ..reference.airlines import code_for_name
from .base import ProviderBlocked, ProviderError, SearchProvider, SearchRequest
from .browser import (
    BrowserSession,
    detect_currency,
    parse_duration_text,
    parse_price_text,
)

log = logging.getLogger(__name__)

BASE = "https://www.momondo.com"

# URL fragments of the internal endpoints worth parsing.
POLL_URL_HINT = "/flights/poll"

# How long to keep waiting for further poll responses once the page has
# otherwise settled: 8 checks x 1.5s worst case, and it exits after two quiet
# intervals in the normal case.
POLL_SETTLE_INTERVAL_MS = 1500
POLL_SETTLE_MAX_CHECKS = 8

# Only applies to the DOM fallback. Reading a card costs a round trip per
# field, so that path stays capped; the payload path has no such cost and
# keeps everything the site returned.
MAX_DOM_CARDS = 40


# ---------------------------------------------------------------------------
# Search payload parsing -- the primary path
# ---------------------------------------------------------------------------


def _index_payloads(captured: list[dict]) -> tuple[dict, dict, list[dict]]:
    """Merge every poll response into (legs, segments, results).

    Momondo pages its results: the first response carries the leg and segment
    dictionaries that later pages keep referring to, so all of them have to be
    merged before anything can be resolved. Results are de-duplicated by id,
    last write winning, because prices firm up as the poll progresses.
    """
    legs: dict[str, dict] = {}
    segments: dict[str, dict] = {}
    results: dict[str, dict] = {}

    for entry in captured:
        if POLL_URL_HINT not in str(entry.get("url", "")):
            continue
        body = entry.get("body")
        if not isinstance(body, dict):
            continue
        if isinstance(body.get("legs"), dict):
            legs.update(body["legs"])
        if isinstance(body.get("segments"), dict):
            segments.update(body["segments"])
        for result in body.get("results") or []:
            if isinstance(result, dict) and result.get("type") == "core":
                result_id = result.get("resultId")
                if result_id:
                    results[result_id] = result

    return legs, segments, list(results.values())


def _segment_from_payload(raw: dict) -> Segment | None:
    """One flown sector, with its real carrier, times and equipment type."""
    try:
        departure = datetime.fromisoformat(raw["departure"])
        arrival = datetime.fromisoformat(raw["arrival"])
    except (KeyError, TypeError, ValueError):
        return None

    carrier = str(raw.get("airline") or "").upper()
    if not carrier:
        return None

    # `operationalDisplay` names the airline actually flying a codeshare.
    # Unresolvable names (regional subsidiaries, mostly) fall back to the
    # marketing carrier rather than poisoning the airline filter with "??".
    operating = code_for_name(raw.get("operationalDisplay")) or carrier

    duration = raw.get("duration")
    return Segment(
        carrier=carrier,
        flight_number=str(raw.get("flightNumber") or ""),
        origin=str(raw.get("origin") or "").upper(),
        destination=str(raw.get("destination") or "").upper(),
        departure=departure,
        arrival=arrival,
        operating_carrier=operating,
        aircraft_code=code_for_type_name(raw.get("equipmentTypeName")),
        duration_minutes=int(duration) if isinstance(duration, int) else None,
    )


def _journey_from_payload(
    leg_ref: dict | str, legs: dict, segments: dict
) -> Journey | None:
    """Resolve one direction of travel into real per-sector detail."""
    leg_id = leg_ref if isinstance(leg_ref, str) else leg_ref.get("id")
    leg = legs.get(leg_id) if leg_id else None

    # The result embeds its own segment ids; the legs index is the fallback.
    refs = None
    if isinstance(leg_ref, dict) and leg_ref.get("segments"):
        refs = leg_ref["segments"]
    elif leg and leg.get("segments"):
        refs = leg["segments"]
    if not refs:
        return None

    built: list[Segment] = []
    for ref in refs:
        seg_id = ref if isinstance(ref, str) else ref.get("id")
        raw = segments.get(seg_id)
        if raw is None:
            return None  # a partial journey is worse than no journey
        segment = _segment_from_payload(raw)
        if segment is None:
            return None
        built.append(segment)

    if not built:
        return None
    journey = Journey(segments=built, reported_stops=len(built) - 1)

    # Elapsed time as the site states it. Segment times are local to their own
    # airport, so arrival-minus-departure across a journey is off by the
    # timezone difference -- 7 hours on a Tokyo-Madrid leg, in either
    # direction. Layovers are immune (same airport on both sides), so summing
    # sectors and connections is a sound fallback when the leg index is gone.
    stated = leg.get("duration") if leg else None
    if isinstance(stated, (int, float)) and stated > 0:
        journey.reported_duration_minutes = int(stated)
    else:
        journey.reported_duration_minutes = sum(
            s.duration_minutes or 0 for s in built
        ) + sum(minutes for _airport, minutes in journey.layovers)

    return journey


def _price_from_payload(
    result: dict, currency: str
) -> tuple[float | None, bool, bool]:
    """Cheapest bookable fare, converted to `currency`.

    Returns (price, self_transfer, currency_known). A False `currency_known`
    means the site quoted in something with no known rate -- the caller drops
    the itinerary rather than pretending the number is already right, which is
    exactly the bug this replaced.
    """
    best: tuple[float, bool] | None = None
    saw_unconvertible = False

    for option in result.get("bookingOptions") or []:
        display = option.get("displayPrice") or {}
        amount = display.get("price")
        quoted = str(display.get("currency") or option.get("currency") or "")
        if not isinstance(amount, (int, float)) or amount <= 0 or not quoted:
            continue
        converted = fx.convert(float(amount), quoted, currency)
        if converted is None:
            saw_unconvertible = True
            continue
        # A split booking is two separate tickets: a missed connection is the
        # traveller's problem, which the scorer penalises heavily.
        split = bool(option.get("splitBookingOptions"))
        if best is None or converted < best[0]:
            best = (converted, split)

    if best is None:
        return None, False, not saw_unconvertible
    return round(best[0], 2), best[1], True


def parse_search_payloads(
    captured: list[dict],
    request: SearchRequest,
    fallback_link: str | None = None,
) -> tuple[list[Itinerary], int]:
    """Turn intercepted poll responses into itineraries.

    Returns (itineraries, dropped_for_unknown_currency). Module-level and
    dependency-free on purpose: a saved capture file can be replayed through
    it offline, which is how the parser gets tested and repaired.
    """
    legs, segments, results = _index_payloads(captured)
    if not results:
        return [], 0

    itineraries: list[Itinerary] = []
    unpriced = 0

    for result in results:
        leg_refs = result.get("legs") or []
        if len(leg_refs) != 2:
            continue  # not a round trip as we asked for it

        outbound = _journey_from_payload(leg_refs[0], legs, segments)
        inbound = _journey_from_payload(leg_refs[1], legs, segments)
        if outbound is None or inbound is None:
            continue

        price, split_booking, currency_known = _price_from_payload(
            result, request.currency
        )
        if price is None:
            if not currency_known:
                unpriced += 1
            continue

        share = result.get("shareableUrl")
        itineraries.append(
            Itinerary(
                outbound=outbound,
                inbound=inbound,
                price=price,
                currency=request.currency,
                source="momondo",
                deep_link=f"{BASE}{share}" if share else fallback_link,
                self_transfer=split_booking,
            )
        )

    return itineraries, unpriced


# ---------------------------------------------------------------------------
# DOM fallback. Only reached when the payload above yields nothing.
# Each entry is a list of selectors tried in order, so adding an alternative
# never breaks the existing one.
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
    # Text-bearing airline elements. Logos are read separately, by attribute.
    "airline": [
        "[class*='operator-text']",
        "[class*='J0g6']",
    ],
    "airline_logo": [
        "img[alt][class*='logo']",
        "img[alt][class*='Logo']",
        "[class*='airline'] img[alt]",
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
    #: The search payload carries an equipment type on every segment.
    provides_aircraft = True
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
        cabin = {
            "ECONOMY": "",
            "PREMIUM_ECONOMY": "/premium",
            "BUSINESS": "/business",
            "FIRST": "/first",
        }.get(request.cabin, "")
        # `currency` is a hint, not a guarantee -- Momondo prices by
        # geolocation and often ignores it. Whatever comes back is converted
        # against the currency named in the payload, so this only saves a
        # conversion when it happens to be honoured.
        travellers = (
            f"?sort=bestflight_a&adults={request.adults}"
            f"&currency={request.currency}"
        )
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
            self._wait_for_payloads(page, captured)
            # Dump before parsing: if the parse throws, the evidence survives.
            self.session.dump_capture(
                f"momondo_{request.cache_key('momondo')}", captured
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
                    "Momondo %s: %d itineraries from payload",
                    request, len(results),
                )
                return results

            # No usable payload: the API shape has moved. Fall back to the DOM.
            log.debug("Momondo %s: no parseable payload, falling back to DOM", request)
            cards = self._locate_cards(page)
            if not cards:
                raise ProviderError(
                    "Momondo returned neither a parseable search payload nor "
                    "result cards. Inspect the dumped JSON in "
                    f"{self.session.capture_dir}; update parse_search_payloads "
                    "or SELECTORS in flightsearch/providers/momondo.py."
                )
            parsed: list[Itinerary] = []
            for card in cards[:MAX_DOM_CARDS]:
                itinerary = self._parse_card(card, request)
                if itinerary:
                    parsed.append(itinerary)
            return parsed

    def _wait_for_results(self, page) -> None:  # noqa: ANN001
        """Momondo streams results in; wait for the poll to settle."""
        for selector in SELECTORS["results_ready"]:
            try:
                page.wait_for_selector(selector, timeout=self.session.timeout_ms)
                break
            except Exception:
                continue
        # Let late-arriving cheaper results land before reading the page.
        page.wait_for_timeout(4000)
        try:
            page.wait_for_load_state("networkidle", timeout=12000)
        except Exception:
            pass

    def _wait_for_payloads(self, page, captured: list[dict]) -> None:  # noqa: ANN001
        """Wait until the poll responses stop arriving.

        Results stream in over several polls and the later ones carry the
        cheaper options, so reading too early quietly loses the bottom of the
        price range. Bounded so a site that never settles cannot hang the run.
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
    def _first_attr(card, selectors: list[str], attr: str) -> str:  # noqa: ANN001
        """First non-empty attribute value across a list of selectors.

        The airline on a card is often only in an `<img alt="Iberia">`, which
        has no inner text at all -- reading it as text silently yields "".
        """
        for selector in selectors:
            try:
                node = card.locator(selector).first
                if node.count() == 0:
                    continue
                value = node.get_attribute(attr, timeout=1500)
                if value and value.strip():
                    return value.strip()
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
        price_text = self._first_text(card, SELECTORS["price"])
        price = parse_price_text(price_text)
        if price is None:
            return None

        # A card prices in whatever currency the site chose. Unmarked prices
        # are assumed to be the requested currency; a marked one is converted.
        quoted = detect_currency(price_text) or request.currency
        converted = fx.convert(price, quoted, request.currency)
        if converted is None:
            return None
        price = round(converted, 2)

        time_blocks = self._all_text(card, SELECTORS["times"])
        duration_blocks = self._all_text(card, SELECTORS["duration"])
        stop_blocks = self._all_text(card, SELECTORS["stops"])
        airline = self._first_text(card, SELECTORS["airline"]) or self._first_attr(
            card, SELECTORS["airline_logo"], "alt"
        )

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
        """IATA code from a displayed airline name, or "??" if unrecognised."""
        return code_for_name(airline_text) or "??"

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
