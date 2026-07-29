"""Momondo's search payload -- the primary parsing path.

These fixtures are trimmed copies of real `/flights/poll` responses. The shape
matters more than the values: results reference legs, legs reference segments,
and the fare is quoted in whatever currency the site felt like serving.
"""

from __future__ import annotations

from datetime import date

import pytest

from flightsearch import fx
from flightsearch.dates import DatePair
from flightsearch.providers.base import SearchRequest
from flightsearch.providers.momondo import parse_search_payloads

POLL_URL = "https://www.momondo.com/i/api/search/dynamic/flights/poll"


@pytest.fixture(autouse=True)
def offline_rates(monkeypatch):
    """Pin FX so the tests never touch the network or drift with the market."""
    monkeypatch.setattr(fx, "_rates", {"EUR": 1.0, "USD": 1.08, "JPY": 165.0})
    monkeypatch.setattr(fx, "_live", False)


@pytest.fixture
def request_():
    return SearchRequest(
        origin="TYO",
        destination="MAD",
        pair=DatePair(date(2026, 8, 13), date(2026, 8, 21)),
        currency="EUR",
    )


def segment(sid, airline, number, origin, dest, dep, arr, equipment, minutes):
    return sid, {
        "airline": airline,
        "flightNumber": number,
        "origin": origin,
        "destination": dest,
        "departure": dep,
        "arrival": arr,
        "equipmentTypeName": equipment,
        "duration": minutes,
    }


def payload(price=1029, currency="USD", split=False, legs=2, **result_extra):
    """One two-leg result: NRT-HKG-MAD out on Cathay, MAD-NRT back."""
    # Durations are true elapsed time; the timestamps are local to each
    # airport. NRT-HKG reads 3h50m on the clock and takes 4h50m.
    s1 = segment("s1", "CX", "505", "NRT", "HKG",
                 "2026-08-13T18:30:00", "2026-08-13T22:20:00",
                 "Boeing 777-300", 290)
    s2 = segment("s2", "CX", "315", "HKG", "MAD",
                 "2026-08-14T00:45:00", "2026-08-14T09:15:00",
                 "Airbus A350-900", 870)
    s3 = segment("s3", "IB", "281", "MAD", "NRT",
                 "2026-08-21T12:30:00", "2026-08-22T09:30:00",
                 "Airbus A350-900", 840)

    leg_refs = [
        {"id": "L1", "segments": [{"id": "s1"}, {"id": "s2"}]},
        {"id": "L2", "segments": [{"id": "s3"}]},
    ][:legs]

    result = {
        "resultId": "r1",
        "type": "core",
        "legs": leg_refs,
        "shareableUrl": "/flight-search/TYO-MAD/2026-08-13/2026-08-21/abc",
        "bookingOptions": [
            {
                "providerCode": "CX",
                "displayPrice": {"price": price, "currency": currency},
                "splitBookingOptions": [{"x": 1}] if split else [],
            }
        ],
    }
    result.update(result_extra)

    return [
        {"url": "https://www.momondo.com/s/run/fpc/context", "body": {"noise": 1}},
        {
            "url": POLL_URL,
            "body": {
                "results": [{"resultId": "ad", "type": "inlineAd"}, result],
                "legs": {
                    "L1": {"duration": 1305, "segments": [{"id": "s1"}, {"id": "s2"}]},
                    "L2": {"duration": 840, "segments": [{"id": "s3"}]},
                },
                "segments": dict([s1, s2, s3]),
            },
        },
    ]


class TestSegmentDetail:
    def test_every_sector_keeps_its_own_carrier_and_aircraft(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert len(found) == 1
        out = found[0].outbound
        assert [s.carrier for s in out.segments] == ["CX", "CX"]
        assert [s.flight_number for s in out.segments] == ["505", "315"]
        assert [s.aircraft_code for s in out.segments] == ["773", "359"]

    def test_carriers_are_never_unknown(self, request_):
        """The bug this path replaced: every carrier came back as "??"."""
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].carriers == {"CX", "IB"}
        assert "??" not in found[0].carriers

    def test_real_stops_and_layovers(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].outbound.stops == 1
        assert found[0].outbound.layovers == [("HKG", 145)]
        assert found[0].inbound.stops == 0

    def test_route_reflects_the_real_airports(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].outbound.route() == "NRT-HKG-MAD"
        assert found[0].arrival_airport == "MAD"

    def test_operating_carrier_comes_from_the_codeshare_label(self, request_):
        capture = payload()
        capture[1]["body"]["segments"]["s3"]["operationalDisplay"] = "Air Nostrum"
        found, _ = parse_search_payloads(capture, request_)
        assert found[0].inbound.segments[0].carrier == "IB"
        assert found[0].inbound.segments[0].operating_carrier == "YW"

    def test_unresolvable_operator_falls_back_to_the_marketing_carrier(
        self, request_
    ):
        capture = payload()
        capture[1]["body"]["segments"]["s3"]["operationalDisplay"] = (
            "Regional Charter Partners"          # not in the reference table
        )
        found, _ = parse_search_payloads(capture, request_)
        # Never "??" -- that would make the airline filter skip the itinerary.
        assert found[0].inbound.segments[0].operating_carrier == "IB"


class TestElapsedTime:
    """Local timestamps across timezones cannot be subtracted."""

    def test_uses_the_stated_leg_duration(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        # NRT 18:30 -> MAD 09:15 next day reads 14h45m on the clock; the real
        # journey is the 21h45m the site states.
        assert found[0].outbound.duration_minutes == 1305
        assert found[0].flight_hours == pytest.approx(21.75)

    def test_eastbound_is_not_overstated_either(self, request_):
        """MAD 12:30 -> NRT 09:30 next day reads 21h; it is 14h."""
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].inbound.duration_minutes == 840

    def test_falls_back_to_sectors_plus_connections(self, request_):
        """Paged results arrive without the legs index that states duration."""
        capture = payload()
        del capture[1]["body"]["legs"]
        found, _ = parse_search_payloads(capture, request_)
        # 290 + 145 layover + 870, which is the stated 1305 -- the two routes
        # to the answer agree, as they do in the real payloads.
        assert found[0].outbound.duration_minutes == 1305

    def test_a_journey_without_a_stated_duration_still_works(self):
        """The model's own fallback, for single-timezone or synthetic data."""
        from flightsearch.models import Journey, Segment
        from datetime import datetime

        seg = Segment("IB", "1", "MAD", "BCN",
                      datetime(2026, 8, 13, 10, 0),
                      datetime(2026, 8, 13, 11, 30))
        assert Journey(segments=[seg]).duration_minutes == 90


class TestPricing:
    def test_usd_fares_are_converted_not_relabelled(self, request_):
        """A $1029 fare is EUR 953, not "EUR 1029"."""
        found, _ = parse_search_payloads(payload(price=1029, currency="USD"), request_)
        assert found[0].currency == "EUR"
        assert found[0].price == pytest.approx(1029 / 1.08, abs=0.01)

    def test_matching_currency_passes_through_untouched(self, request_):
        found, _ = parse_search_payloads(payload(price=900, currency="EUR"), request_)
        assert found[0].price == pytest.approx(900)

    def test_cheapest_booking_option_wins(self, request_):
        capture = payload(price=1400, currency="EUR")
        capture[1]["body"]["results"][1]["bookingOptions"].append(
            {"displayPrice": {"price": 1200, "currency": "EUR"},
             "splitBookingOptions": []}
        )
        found, _ = parse_search_payloads(capture, request_)
        assert found[0].price == pytest.approx(1200)

    def test_unconvertible_currency_is_dropped_and_counted(self, request_):
        found, unpriced = parse_search_payloads(
            payload(currency="XYZ"), request_
        )
        assert found == []
        assert unpriced == 1

    def test_split_booking_is_flagged_as_self_transfer(self, request_):
        found, _ = parse_search_payloads(payload(split=True), request_)
        assert found[0].self_transfer is True

    def test_single_ticket_is_not_self_transfer(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].self_transfer is False


class TestPayloadHandling:
    def test_ads_and_non_poll_traffic_are_ignored(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert len(found) == 1

    def test_results_are_deduplicated_across_polls(self, request_):
        capture = payload() + payload()
        found, _ = parse_search_payloads(capture, request_)
        assert len(found) == 1

    def test_later_polls_reuse_the_first_poll_indexes(self, request_):
        """Paged responses carry results but no leg/segment dictionaries."""
        capture = payload()
        second = {
            "resultId": "r2",
            "type": "core",
            "legs": capture[1]["body"]["results"][1]["legs"],
            "bookingOptions": [
                {"displayPrice": {"price": 800, "currency": "EUR"},
                 "splitBookingOptions": []}
            ],
        }
        capture.append({"url": POLL_URL, "body": {"results": [second]}})
        found, _ = parse_search_payloads(capture, request_)
        assert len(found) == 2

    def test_one_way_results_are_skipped(self, request_):
        found, _ = parse_search_payloads(payload(legs=1), request_)
        assert found == []

    def test_a_missing_segment_drops_the_itinerary(self, request_):
        capture = payload()
        del capture[1]["body"]["segments"]["s2"]
        found, _ = parse_search_payloads(capture, request_)
        assert found == []

    def test_per_itinerary_deep_link_is_preferred(self, request_):
        found, _ = parse_search_payloads(payload(), request_, "https://search")
        assert found[0].deep_link.endswith(
            "/flight-search/TYO-MAD/2026-08-13/2026-08-21/abc"
        )

    def test_falls_back_to_the_search_link(self, request_):
        capture = payload()
        del capture[1]["body"]["results"][1]["shareableUrl"]
        found, _ = parse_search_payloads(capture, request_, "https://search")
        assert found[0].deep_link == "https://search"

    def test_empty_capture_is_not_an_error(self, request_):
        assert parse_search_payloads([], request_) == ([], 0)
