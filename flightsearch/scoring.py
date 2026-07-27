"""Deterministic scoring.

Everything the ranking depends on is computed here, in the open. Six 0..1
sub-scores get combined with the weights from config.yaml, then multiplicative
penalties are applied for the things that make an otherwise-good itinerary a
bad idea (self-transfer, landing after the last train, a price only one source
has seen).

The LLM pass that follows never changes these numbers -- it explains them. That
split is deliberate: you can audit why something ranked where it did.
"""

from __future__ import annotations

import logging
from datetime import datetime

from .config import Config
from .models import Candidate
from .reference import aircraft as ac
from .reference.airlines import reliability_score
from .reference.trains import misses_last_train

log = logging.getLogger(__name__)


def _normalise_lower_is_better(
    values: list[float],
) -> tuple[float, float]:
    """Return (min, max) guarding against a zero-width range."""
    lo, hi = min(values), max(values)
    if hi - lo < 1e-9:
        return lo, lo + 1.0
    return lo, hi


def price_subscore(cost: float, lo: float, hi: float) -> float:
    """1.0 at the cheapest option in the set, 0.0 at the dearest."""
    return max(0.0, min(1.0, (hi - cost) / (hi - lo)))


def duration_subscore(hours: float, lo: float, hi: float) -> float:
    """1.0 at the fastest option in the set, 0.0 at the slowest."""
    return max(0.0, min(1.0, (hi - hours) / (hi - lo)))


def airline_subscore(candidate: Candidate) -> float:
    """Reliability of the WEAKEST carrier on the itinerary.

    A trip is only as dependable as its worst link -- a flawless long-haul
    followed by a chronically delayed feeder is a chronically delayed trip.
    """
    codes = [c for c in candidate.itinerary.carriers if c and c != "??"]
    if not codes:
        return 0.5  # unknown carrier: neutral, neither rewarded nor punished
    return min(reliability_score(code) for code in codes)


def aircraft_subscore(candidate: Candidate) -> float:
    """Duration-weighted aircraft quality across the outbound segments.

    A 13-hour sector on an A350 and a 1-hour hop on an ATR should not average
    out to "mediocre" -- the long sector is what you actually experience.
    """
    segments = candidate.itinerary.outbound.segments
    if not segments:
        return 0.5
    total_minutes = sum(s.duration_minutes or 0 for s in segments)
    if total_minutes <= 0:
        return ac.aircraft_score(candidate.primary_aircraft)
    weighted = 0.0
    for seg in segments:
        share = (seg.duration_minutes or 0) / total_minutes
        weighted += share * ac.aircraft_score(
            seg.aircraft_code, seg.duration_hours
        )
    return max(0.0, min(1.0, weighted))


def layover_subscore(candidate: Candidate, config: Config) -> float:
    """Fewer stops is better; comfortable connections beat frantic ones."""
    journey = candidate.itinerary.outbound
    stops = journey.stops

    base = {0: 1.0, 1: 0.75, 2: 0.45}.get(stops, 0.2)

    layovers = journey.layovers
    if not layovers:
        # Nonstop, or a synthetic journey where connections are unknown.
        return base if stops == 0 else base * 0.9

    penalty = 0.0
    for _airport, minutes in layovers:
        if (
            config.min_layover_minutes is not None
            and minutes < config.min_layover_minutes
        ):
            penalty += 0.30       # genuinely risky
        elif minutes < 90:
            penalty += 0.10       # tight with checked bags
        elif minutes > 300:
            penalty += 0.15       # 5h+ dead time in a terminal
        elif minutes > 180:
            penalty += 0.05
    return max(0.0, base - penalty)


def arrival_subscore(candidate: Candidate) -> float:
    """Reward arriving in Valencia at a civilised hour."""
    hour = candidate.arrival_in_valencia.hour
    if 8 <= hour <= 20:
        return 1.0
    if 6 <= hour < 8 or 20 < hour <= 22:
        return 0.7
    if 22 < hour <= 23:
        return 0.4
    return 0.15  # 00:00-06:00


def score_candidates(
    candidates: list[Candidate], config: Config
) -> list[Candidate]:
    """Score, penalise and sort. Returns the same objects, best first."""
    if not candidates:
        return []

    weights = config.normalised_weights()
    penalties = config.penalties or {}

    costs = [c.total_cost for c in candidates]
    hours = [c.total_hours for c in candidates]
    cost_lo, cost_hi = _normalise_lower_is_better(costs)
    hour_lo, hour_hi = _normalise_lower_is_better(hours)

    for cand in candidates:
        subs = {
            "price": price_subscore(cand.total_cost, cost_lo, cost_hi),
            "duration": duration_subscore(cand.total_hours, hour_lo, hour_hi),
            "airline": airline_subscore(cand),
            "aircraft": aircraft_subscore(cand),
            "layover": layover_subscore(cand, config),
            "arrival": arrival_subscore(cand),
        }
        cand.subscores = subs

        score = sum(weights.get(key, 0.0) * value for key, value in subs.items())
        applied: list[str] = []

        if cand.total_hours > config.flag_total_hours:
            factor = penalties.get("over_flag_hours", 1.0)
            score *= factor
            applied.append(f"over {config.flag_total_hours:.0f}h (x{factor})")

        arrival: datetime = cand.arrival_in_valencia
        if 0 <= arrival.hour < 6:
            factor = penalties.get("red_eye_arrival", 1.0)
            score *= factor
            applied.append(f"red-eye arrival (x{factor})")

        if cand.itinerary.self_transfer:
            factor = penalties.get("self_transfer", 1.0)
            score *= factor
            applied.append(f"self-transfer (x{factor})")

        if misses_last_train(
            cand.itinerary.outbound.arrival, cand.train,
            config.last_train_departure,
        ):
            factor = penalties.get("missed_last_train", 1.0)
            score *= factor
            applied.append(f"misses last train (x{factor})")

        if not cand.cross_checked:
            factor = penalties.get("single_source", 1.0)
            score *= factor
            applied.append(f"single source (x{factor})")

        if cand.price_spread_pct > 15:
            factor = penalties.get("price_disagreement", 1.0)
            score *= factor
            applied.append(f"price disagreement (x{factor})")

        cand.score = round(score, 4)
        cand.penalties_applied = applied

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates


def explain(candidate: Candidate, config: Config) -> str:
    """Multi-line breakdown of one candidate's score, for --explain."""
    weights = config.normalised_weights()
    lines = [f"Score {candidate.score:.4f}", ""]
    lines.append(f"{'component':<12} {'sub':>6} {'weight':>7} {'contrib':>8}")
    lines.append("-" * 36)
    for key, value in candidate.subscores.items():
        weight = weights.get(key, 0.0)
        lines.append(
            f"{key:<12} {value:>6.3f} {weight:>7.3f} {value * weight:>8.4f}"
        )
    if candidate.penalties_applied:
        lines.append("")
        lines.append("penalties: " + ", ".join(candidate.penalties_applied))
    return "\n".join(lines)
