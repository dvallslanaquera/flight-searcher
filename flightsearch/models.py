"""Core domain types shared by every provider, the scorer and the report."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date, datetime

from .reference.trains import TrainLeg


@dataclass
class Segment:
    """A single flight sector (one takeoff, one landing)."""

    carrier: str                    # marketing carrier IATA code
    flight_number: str
    origin: str
    destination: str
    departure: datetime
    arrival: datetime
    operating_carrier: str | None = None
    aircraft_code: str | None = None
    duration_minutes: int | None = None

    def __post_init__(self) -> None:
        self.carrier = (self.carrier or "").upper()
        if self.operating_carrier:
            self.operating_carrier = self.operating_carrier.upper()
        else:
            self.operating_carrier = self.carrier
        self.origin = (self.origin or "").upper()
        self.destination = (self.destination or "").upper()
        if self.duration_minutes is None:
            delta = self.arrival - self.departure
            self.duration_minutes = max(0, int(delta.total_seconds() // 60))

    @property
    def duration_hours(self) -> float:
        return (self.duration_minutes or 0) / 60.0

    @property
    def carriers(self) -> set[str]:
        """Every carrier code that touches this sector."""
        return {self.carrier, self.operating_carrier or self.carrier}

    def __str__(self) -> str:
        return f"{self.carrier}{self.flight_number} {self.origin}-{self.destination}"


@dataclass
class Journey:
    """One direction of travel: outbound or inbound, one or more segments.

    Two fields exist to let a source overrule what the segments imply:

    `reported_stops` -- a scraped card shows endpoint times and a stop count
    but no per-segment detail, so the provider builds a single synthetic
    segment and records the real number here.

    `reported_duration_minutes` -- segment timestamps are local to their own
    airport, so subtracting them measures the clock, not the journey. Tokyo to
    Madrid reads 14h45m that way and actually takes 21h45m; eastbound it reads
    long instead of short. Where a source states the elapsed time, it wins.
    """

    segments: list[Segment]
    reported_stops: int | None = None
    reported_duration_minutes: int | None = None

    @property
    def is_synthetic(self) -> bool:
        """True when segments are a summary stand-in, not real sector data."""
        return self.reported_stops is not None and self.reported_stops > 0 and len(
            self.segments
        ) == 1

    @property
    def origin(self) -> str:
        return self.segments[0].origin

    @property
    def destination(self) -> str:
        return self.segments[-1].destination

    @property
    def departure(self) -> datetime:
        return self.segments[0].departure

    @property
    def arrival(self) -> datetime:
        return self.segments[-1].arrival

    @property
    def duration_minutes(self) -> int:
        """Elapsed gate-to-gate time including layovers.

        Prefers the source's own figure. Falling back to arrival minus
        departure is only correct when both are in the same timezone, which
        for a Tokyo-Europe leg they emphatically are not.
        """
        if self.reported_duration_minutes is not None:
            return max(0, int(self.reported_duration_minutes))
        return max(0, int((self.arrival - self.departure).total_seconds() // 60))

    @property
    def duration_hours(self) -> float:
        return self.duration_minutes / 60.0

    @property
    def stops(self) -> int:
        if self.reported_stops is not None:
            return self.reported_stops
        return max(0, len(self.segments) - 1)

    @property
    def layovers(self) -> list[tuple[str, int]]:
        """[(airport, minutes)] for each connection.

        Empty for synthetic journeys -- a scraped card does not tell us where
        or how long the connections are.
        """
        out: list[tuple[str, int]] = []
        for prev, nxt in zip(self.segments, self.segments[1:]):
            gap = int((nxt.departure - prev.arrival).total_seconds() // 60)
            out.append((prev.destination, gap))
        return out

    @property
    def carriers(self) -> set[str]:
        codes: set[str] = set()
        for seg in self.segments:
            codes |= seg.carriers
        return codes

    @property
    def longest_leg_hours(self) -> float:
        return max((s.duration_hours for s in self.segments), default=0.0)

    def route(self) -> str:
        points = [self.segments[0].origin] + [s.destination for s in self.segments]
        return "-".join(points)


@dataclass
class Itinerary:
    """A complete priced round trip as offered by one source."""

    outbound: Journey
    inbound: Journey
    price: float
    currency: str = "EUR"
    source: str = "unknown"
    deep_link: str | None = None
    self_transfer: bool = False
    fare_brand: str | None = None
    fetched_at: datetime = field(default_factory=datetime.now)

    @property
    def depart_date(self) -> date:
        return self.outbound.departure.date()

    @property
    def return_date(self) -> date:
        return self.inbound.departure.date()

    @property
    def arrival_airport(self) -> str:
        """Where in Spain you actually land on the outbound."""
        return self.outbound.destination

    @property
    def flight_hours(self) -> float:
        """Outbound elapsed time -- the number the 21h/25h limits apply to."""
        return self.outbound.duration_hours

    @property
    def carriers(self) -> set[str]:
        return self.outbound.carriers | self.inbound.carriers

    @property
    def stops(self) -> int:
        return self.outbound.stops

    def signature(self) -> str:
        """Stable identity for cross-source matching.

        Deliberately excludes price and source: the whole point is to spot the
        same physical itinerary offered by Momondo and Skyscanner at different
        prices.
        """
        parts: list[str] = []
        for journey in (self.outbound, self.inbound):
            for seg in journey.segments:
                parts.append(
                    f"{seg.carrier}{seg.flight_number}"
                    f"@{seg.departure:%Y%m%d%H%M}"
                    f"/{seg.origin}{seg.destination}"
                )
        raw = "|".join(parts)
        return hashlib.sha1(raw.encode()).hexdigest()[:16]

    def __str__(self) -> str:
        return (
            f"{self.outbound.route()} {self.depart_date} / "
            f"{self.return_date} {self.currency} {self.price:.0f} ({self.source})"
        )


@dataclass
class Candidate:
    """An itinerary plus its onward train leg, scores and annotations.

    This is what the report renders and what the LLM reviews.
    """

    itinerary: Itinerary
    train: TrainLeg

    # Cross-source reconciliation
    sources: list[str] = field(default_factory=list)
    prices_by_source: dict[str, float] = field(default_factory=dict)
    price_spread_pct: float = 0.0

    # Deterministic scoring
    score: float = 0.0
    subscores: dict[str, float] = field(default_factory=dict)
    penalties_applied: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    # LLM pass
    llm_rank: int | None = None
    llm_verdict: str = ""
    llm_warning: str = ""

    @property
    def total_cost(self) -> float:
        """Airfare plus the onward train ticket."""
        return self.itinerary.price + self.train.typical_cost_eur

    @property
    def total_hours(self) -> float:
        """Door-to-door: outbound flight time plus the rail leg."""
        return self.itinerary.flight_hours + self.train.total_hours

    @property
    def arrival_in_valencia(self) -> datetime:
        from datetime import timedelta

        return self.itinerary.outbound.arrival + timedelta(
            minutes=self.train.total_minutes
        )

    @property
    def cross_checked(self) -> bool:
        """Confirmed by at least two independent sources."""
        return len(self.sources) >= 2

    @property
    def primary_aircraft(self) -> str | None:
        """Equipment code for the longest outbound sector.

        That is the one that determines whether the trip is comfortable; a
        modern jet on the 90-minute feeder hardly matters.
        """
        segs = self.itinerary.outbound.segments
        if not segs:
            return None
        longest = max(segs, key=lambda s: s.duration_minutes or 0)
        return longest.aircraft_code

    def aircraft_summary(self) -> str:
        """All distinct outbound types, longest sector first."""
        from .reference import aircraft as ac

        segs = sorted(
            self.itinerary.outbound.segments,
            key=lambda s: s.duration_minutes or 0,
            reverse=True,
        )
        seen: list[str] = []
        for seg in segs:
            label = ac.describe(seg.aircraft_code)
            if label not in seen:
                seen.append(label)
        return " + ".join(seen) if seen else "Unknown"
