"""Skyscanner's search payload -- the primary parsing path.

Trimmed from a real `web-unified-search` response. Shapes that differ from
Momondo are what these cover: carriers as `alternateId`, an explicit
`stopCount`, and a self-transfer flag that distinguishes protected from not.
"""

from __future__ import annotations

from datetime import date

import pytest

from flightsearch import fx
from flightsearch.dates import DatePair
from flightsearch.providers.base import SearchRequest
from flightsearch.providers.skyscanner import parse_search_payloads

SEARCH_URL = "https://www.skyscanner.net/g/radar/api/v2/web-unified-search/"


@pytest.fixture(autouse=True)
def offline_rates(monkeypatch):
    monkeypatch.setattr(fx, "_rates", {"EUR": 1.0, "USD": 1.08, "GBP": 0.85})
    monkeypatch.setattr(fx, "_live", False)


@pytest.fixture
def request_():
    return SearchRequest(
        origin="TYO",
        destination="VLC",
        pair=DatePair(date(2026, 8, 13), date(2026, 8, 21)),
        currency="EUR",
    )


def place(code):
    return {"flightPlaceId": code, "displayCode": code, "name": code}


def carrier(code, name=None):
    return {"alternateId": code, "displayCode": code, "name": name or code}


def segment(marketing, operating, number, origin, dest, dep, arr, minutes):
    return {
        "id": f"{origin}{dest}{number}",
        "origin": place(origin),
        "destination": place(dest),
        "departure": dep,
        "arrival": arr,
        "durationInMinutes": minutes,
        "flightNumber": number,
        "marketingCarrier": carrier(marketing),
        "operatingCarrier": carrier(operating),
    }


def payload(raw=1410.75, formatted="1,411 €", self_transfer=False,
            protected=False, legs=2, **extra):
    """NRT-ZRH-VLC out on SWISS, VLC-ZRH-NRT back."""
    out = {
        "id": "L1",
        "origin": place("NRT"),
        "destination": place("VLC"),
        "durationInMinutes": 1205,
        "stopCount": 1,
        "departure": "2026-08-13T11:00:00",
        "arrival": "2026-08-14T00:05:00",
        "segments": [
            segment("LX", "LX", "161", "NRT", "ZRH",
                    "2026-08-13T11:00:00", "2026-08-13T18:25:00", 865),
            segment("LX", "2L", "2146", "ZRH", "VLC",
                    "2026-08-13T21:55:00", "2026-08-14T00:05:00", 130),
        ],
    }
    back = {
        "id": "L2",
        "origin": place("VLC"),
        "destination": place("NRT"),
        "durationInMinutes": 900,
        "stopCount": 0,
        "departure": "2026-08-21T09:35:00",
        "arrival": "2026-08-22T09:10:00",
        "segments": [
            segment("LX", "LX", "160", "VLC", "NRT",
                    "2026-08-21T09:35:00", "2026-08-22T09:10:00", 900),
        ],
    }

    result = {
        "id": "r1",
        "price": {"raw": raw, "formatted": formatted},
        "legs": [out, back][:legs],
        "isSelfTransfer": self_transfer,
        "isProtectedSelfTransfer": protected,
        "pricingOptions": [{"price": {"amount": raw}, "agentIds": ["gtuk"]}],
    }
    result.update(extra)

    return [
        {"url": "https://bam.nr-data.net/1/noise", "body": {"err": []}},
        {
            "url": SEARCH_URL,
            "body": {
                "context": {"status": "incomplete"},
                "itineraries": {"results": [result], "buckets": []},
            },
        },
    ]


class TestSegmentDetail:
    def test_carriers_come_from_the_iata_code(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert len(found) == 1
        assert [s.carrier for s in found[0].outbound.segments] == ["LX", "LX"]
        assert "??" not in found[0].carriers

    def test_operating_carrier_is_kept_separately(self, request_):
        """Codeshares matter: the airline filter checks both."""
        found, _ = parse_search_payloads(payload(), request_)
        second = found[0].outbound.segments[1]
        assert second.carrier == "LX"
        assert second.operating_carrier == "2L"   # Helvetic, not SWISS

    @pytest.mark.parametrize(
        "node,expected",
        [
            # Real objects from a capture. alternateId is an internal alias
            # that is the same shape as a code and sometimes disagrees.
            ({"alternateId": "60", "displayCode": "EY",
              "name": "Etihad Airways"}, "EY"),
            ({"alternateId": "AP", "displayCode": "VL",
              "name": "Lufthansa City Airlines"}, "VL"),
            ({"alternateId": "Z0", "displayCode": "OVA",
              "name": "Air Europa Express"}, "UX"),   # 3 chars -> use name
            ({"alternateId": "2L", "displayCode": "2L",
              "name": "Helvetic Airways"}, "2L"),     # digits are legal
            ({"alternateId": "LH", "displayCode": "LH",
              "name": "Lufthansa"}, "LH"),
        ],
    )
    def test_carrier_codes_prefer_display_code(self, node, expected):
        from flightsearch.providers.skyscanner import _carrier_of

        assert _carrier_of(node) == expected

    def test_numeric_alias_never_becomes_the_airline(self, request_):
        """"60 (60)" in the airline column is the bug this prevents."""
        capture = payload()
        seg = capture[1]["body"]["itineraries"]["results"][0]["legs"][0][
            "segments"
        ][0]
        seg["marketingCarrier"] = {
            "alternateId": "60", "displayCode": "EY", "name": "Etihad Airways",
        }
        found, _ = parse_search_payloads(capture, request_)
        assert found[0].outbound.segments[0].carrier == "EY"

    def test_stop_count_comes_from_the_payload(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].outbound.stops == 1
        assert found[0].inbound.stops == 0

    def test_no_aircraft_is_reported(self, request_):
        """Skyscanner does not carry equipment; None, never a guess."""
        found, _ = parse_search_payloads(payload(), request_)
        assert all(s.aircraft_code is None for s in found[0].outbound.segments)

    def test_route_uses_real_airports(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].outbound.route() == "NRT-ZRH-VLC"
        assert found[0].arrival_airport == "VLC"


class TestElapsedTime:
    def test_stated_duration_wins_over_the_clock(self, request_):
        """NRT 11:00 -> VLC 00:05+1 reads 13h05m; it is 20h05m."""
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].outbound.duration_minutes == 1205
        assert found[0].flight_hours == pytest.approx(20.083, abs=0.01)

    def test_falls_back_to_sectors_plus_connections(self, request_):
        capture = payload()
        del capture[1]["body"]["itineraries"]["results"][0]["legs"][0][
            "durationInMinutes"
        ]
        found, _ = parse_search_payloads(capture, request_)
        assert found[0].outbound.duration_minutes == 865 + 210 + 130


class TestPricing:
    def test_euro_fares_pass_through(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].price == pytest.approx(1410.75)
        assert found[0].currency == "EUR"

    def test_a_foreign_currency_is_converted(self, request_):
        """Skyscanner usually honours &currency, but must not be trusted to."""
        found, _ = parse_search_payloads(
            payload(raw=1080.0, formatted="$1,080"), request_
        )
        assert found[0].price == pytest.approx(1000.0)

    def test_falls_back_to_the_cheapest_agent_quote(self, request_):
        capture = payload()
        result = capture[1]["body"]["itineraries"]["results"][0]
        result["price"] = {"formatted": ""}
        result["pricingOptions"] = [
            {"price": {"amount": 1500.0}}, {"price": {"amount": 1200.0}},
        ]
        found, _ = parse_search_payloads(capture, request_)
        assert found[0].price == pytest.approx(1200.0)

    def test_an_unrecognised_marker_assumes_the_requested_currency(
        self, request_
    ):
        """No marker the detector knows means no evidence it differs."""
        capture = payload(raw=1000.0, formatted="XYZ 1,000")
        found, unpriced = parse_search_payloads(capture, request_)
        assert found[0].price == pytest.approx(1000.0)
        assert unpriced == 0

    def test_a_currency_with_no_rate_is_dropped_and_counted(
        self, request_, monkeypatch
    ):
        """Never relabel a fare we cannot convert -- that was the USD bug."""
        monkeypatch.setattr(fx, "_rates", {"EUR": 1.0})  # no USD rate
        found, unpriced = parse_search_payloads(
            payload(raw=1080.0, formatted="$1,080"), request_
        )
        assert found == []
        assert unpriced == 1

    def test_unpriced_results_are_skipped(self, request_):
        capture = payload()
        result = capture[1]["body"]["itineraries"]["results"][0]
        result["price"] = {}
        result["pricingOptions"] = []
        found, _ = parse_search_payloads(capture, request_)
        assert found == []


class TestSelfTransfer:
    def test_unprotected_self_transfer_is_flagged(self, request_):
        found, _ = parse_search_payloads(
            payload(self_transfer=True, protected=False), request_
        )
        assert found[0].self_transfer is True

    def test_protected_self_transfer_is_not_penalised(self, request_):
        """Two tickets, but Skyscanner underwrites the missed connection."""
        found, _ = parse_search_payloads(
            payload(self_transfer=True, protected=True), request_
        )
        assert found[0].self_transfer is False

    def test_single_ticket_is_not_self_transfer(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert found[0].self_transfer is False


class TestPayloadHandling:
    def test_unrelated_traffic_is_ignored(self, request_):
        found, _ = parse_search_payloads(payload(), request_)
        assert len(found) == 1

    def test_results_are_deduplicated_across_polls(self, request_):
        found, _ = parse_search_payloads(payload() + payload(), request_)
        assert len(found) == 1

    def test_later_polls_supersede_earlier_prices(self, request_):
        capture = payload(raw=1400.0) + payload(raw=1100.0)
        found, _ = parse_search_payloads(capture, request_)
        assert found[0].price == pytest.approx(1100.0)

    def test_one_way_results_are_skipped(self, request_):
        found, _ = parse_search_payloads(payload(legs=1), request_)
        assert found == []

    def test_a_segment_without_times_drops_the_itinerary(self, request_):
        capture = payload()
        del capture[1]["body"]["itineraries"]["results"][0]["legs"][0][
            "segments"
        ][0]["departure"]
        found, _ = parse_search_payloads(capture, request_)
        assert found == []

    def test_the_search_link_is_carried_through(self, request_):
        found, _ = parse_search_payloads(payload(), request_, "https://search")
        assert found[0].deep_link == "https://search"

    def test_empty_capture_is_not_an_error(self, request_):
        assert parse_search_payloads([], request_) == ([], 0)
