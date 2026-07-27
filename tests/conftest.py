"""Shared fixtures and itinerary builders for the test suite."""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from flightsearch.config import load_config  # noqa: E402
from flightsearch.models import Itinerary, Journey, Segment  # noqa: E402


@pytest.fixture(scope="session")
def config():
    return load_config(ROOT / "config.yaml")


def seg(
    carrier: str,
    origin: str,
    destination: str,
    depart: datetime,
    minutes: int,
    aircraft: str | None = None,
    operating: str | None = None,
    number: str = "100",
) -> Segment:
    return Segment(
        carrier=carrier,
        flight_number=number,
        origin=origin,
        destination=destination,
        departure=depart,
        arrival=depart + timedelta(minutes=minutes),
        operating_carrier=operating,
        aircraft_code=aircraft,
        duration_minutes=minutes,
    )


def make_itinerary(
    *,
    carrier: str = "JL",
    destination: str = "MAD",
    price: float = 900.0,
    outbound_minutes: int = 900,
    aircraft: str | None = "789",
    source: str = "amadeus",
    depart: date | None = None,
    ret: date | None = None,
    stops: int = 0,
    self_transfer: bool = False,
    depart_hour: int = 10,
    operating: str | None = None,
) -> Itinerary:
    """Build a plausible round trip without needing a live provider."""
    depart = depart or date(2026, 9, 12)
    ret = ret or date(2026, 10, 8)
    start = datetime.combine(depart, datetime.min.time()).replace(
        hour=depart_hour
    )

    if stops == 0:
        out_segments = [
            seg(carrier, "NRT", destination, start, outbound_minutes,
                aircraft, operating)
        ]
    else:
        # Split into a long-haul plus a short connection.
        first = int(outbound_minutes * 0.75)
        second = max(60, outbound_minutes - first - 120)
        hub = "DOH"
        out_segments = [
            seg(carrier, "NRT", hub, start, first, aircraft, operating),
            seg(
                carrier, hub, destination,
                start + timedelta(minutes=first + 120), second,
                "32N", operating,
            ),
        ]

    back = datetime.combine(ret, datetime.min.time()).replace(hour=12)
    in_segments = [
        seg(carrier, destination, "NRT", back, outbound_minutes, aircraft,
            operating)
    ]

    return Itinerary(
        outbound=Journey(segments=out_segments),
        inbound=Journey(segments=in_segments),
        price=price,
        currency="EUR",
        source=source,
        self_transfer=self_transfer,
    )
