"""Date-pair generation.

Every departure date is paired with every return date, then filtered by trip
length. The trip-length window is what keeps the matrix tractable: an 11x11
grid is 121 pairs, but "20 to 30 nights" typically cuts that by more than half
before a single network request is made.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta


@dataclass(frozen=True)
class DatePair:
    depart: date
    ret: date

    @property
    def trip_days(self) -> int:
        return (self.ret - self.depart).days

    def __str__(self) -> str:
        return f"{self.depart:%Y-%m-%d} -> {self.ret:%Y-%m-%d} ({self.trip_days}d)"


def date_range(start: date, end: date) -> list[date]:
    """Inclusive list of dates from start to end."""
    if end < start:
        raise ValueError(f"end date {end} is before start date {start}")
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def generate_pairs(
    depart_from: date,
    depart_to: date,
    return_from: date,
    return_to: date,
    min_trip_days: int = 1,
    max_trip_days: int = 365,
) -> list[DatePair]:
    """All valid (departure, return) combinations, ordered by departure date."""
    pairs: list[DatePair] = []
    for dep in date_range(depart_from, depart_to):
        for ret in date_range(return_from, return_to):
            length = (ret - dep).days
            if length < 1:
                continue  # return must be after departure
            if not (min_trip_days <= length <= max_trip_days):
                continue
            pairs.append(DatePair(dep, ret))
    pairs.sort(key=lambda p: (p.depart, p.ret))
    return pairs


def summarise(pairs: list[DatePair]) -> str:
    """One-line description for the run header."""
    if not pairs:
        return "no valid date pairs"
    lengths = sorted({p.trip_days for p in pairs})
    return (
        f"{len(pairs)} date pairs, "
        f"trip length {lengths[0]}-{lengths[-1]} days"
    )
