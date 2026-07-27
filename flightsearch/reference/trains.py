"""Onward rail legs from the Spanish arrival airport to Valencia.

Valencia is the actual destination. Madrid and Barcelona are only worth
considering if the fare saving beats the cost and hours of the train, so every
candidate carries a fully-costed rail leg -- including zero for a direct VLC
arrival -- and the ranking compares like with like.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time


@dataclass(frozen=True)
class TrainLeg:
    """A costed, timed onward journey from an arrival airport to Valencia."""

    airport: str
    name: str
    airport_to_station_minutes: int
    station_buffer_minutes: int
    ride_minutes: int
    station_to_city_minutes: int
    typical_cost_eur: float
    cost_range_eur: tuple[float, float]
    services_per_day: int
    notes: str = ""

    @property
    def total_minutes(self) -> int:
        """Door-to-door minutes added on top of the flight arrival."""
        return (
            self.airport_to_station_minutes
            + self.station_buffer_minutes
            + self.ride_minutes
            + self.station_to_city_minutes
        )

    @property
    def total_hours(self) -> float:
        return self.total_minutes / 60.0

    @property
    def is_direct(self) -> bool:
        """True when no rail leg is needed at all (arrival is Valencia)."""
        return self.ride_minutes == 0

    def label(self) -> str:
        if self.is_direct:
            return "Direct - no train"
        return f"+{self.total_hours:.1f}h / EUR {self.typical_cost_eur:.0f}"

    def short_label(self) -> str:
        if self.is_direct:
            return "none"
        hours = int(self.total_minutes // 60)
        mins = int(self.total_minutes % 60)
        return f"{hours}h{mins:02d}m, EUR {self.typical_cost_eur:.0f}"


def load_train_legs(cfg: dict) -> dict[str, TrainLeg]:
    """Build TrainLeg objects from the `trains:` block of config.yaml."""
    legs: dict[str, TrainLeg] = {}
    for airport, spec in cfg.items():
        # Skip the scalar policy keys that live alongside the airport entries.
        if not isinstance(spec, dict):
            continue
        lo, hi = spec.get("cost_range_eur", [0, 0])
        legs[airport.upper()] = TrainLeg(
            airport=airport.upper(),
            name=spec.get("name", airport),
            airport_to_station_minutes=int(spec.get("airport_to_station_minutes", 0)),
            station_buffer_minutes=int(spec.get("station_buffer_minutes", 0)),
            ride_minutes=int(spec.get("ride_minutes", 0)),
            station_to_city_minutes=int(spec.get("station_to_city_minutes", 0)),
            typical_cost_eur=float(spec.get("typical_cost_eur", 0.0)),
            cost_range_eur=(float(lo), float(hi)),
            services_per_day=int(spec.get("services_per_day", 0)),
            notes=(spec.get("notes") or "").strip(),
        )
    return legs


def _parse_hhmm(value: str) -> time:
    hh, mm = value.split(":")
    return time(int(hh), int(mm))


def misses_last_train(
    arrival: datetime,
    leg: TrainLeg,
    last_departure: str = "21:00",
) -> bool:
    """True if you land too late to realistically catch the last train.

    You have to actually get from the aircraft door to the platform, so the
    comparison uses arrival plus the airport-to-station and buffer components,
    not the raw landing time.
    """
    if leg.is_direct:
        return False
    ready_minutes = leg.airport_to_station_minutes + leg.station_buffer_minutes
    at_platform = arrival.hour * 60 + arrival.minute + ready_minutes
    cutoff = _parse_hhmm(last_departure)
    return at_platform > cutoff.hour * 60 + cutoff.minute
