"""Filtering, cross-source reconciliation and aircraft enrichment.

Two sources exist to catch each other's errors. An itinerary confirmed by both
Momondo and Skyscanner at a similar price is trustworthy; one that appears on
a single site, or at prices 40% apart, is not, and the scorer penalises it.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass

from .config import Config
from .models import Candidate, Itinerary
from .reference.trains import misses_last_train

log = logging.getLogger(__name__)


@dataclass
class FilterReport:
    """Why itineraries were dropped, so the run can explain itself."""

    total_in: int = 0
    kept: int = 0
    excluded_airline: int = 0
    excluded_duration: int = 0
    excluded_under_flight_min: int = 0
    excluded_stops: int = 0
    excluded_self_transfer: int = 0
    excluded_no_train_data: int = 0
    excluded_layover: int = 0
    excluded_carriers_seen: set[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.excluded_carriers_seen is None:
            self.excluded_carriers_seen = set()

    def summary(self) -> str:
        bits = [f"{self.kept}/{self.total_in} itineraries kept"]
        drops = [
            ("excluded airline", self.excluded_airline),
            ("over time limit", self.excluded_duration),
            ("under flight minimum", self.excluded_under_flight_min),
            ("too many stops", self.excluded_stops),
            ("self-transfer", self.excluded_self_transfer),
            ("bad layover", self.excluded_layover),
            ("no train data", self.excluded_no_train_data),
        ]
        detail = [f"{label}: {count}" for label, count in drops if count]
        if detail:
            bits.append("dropped -- " + ", ".join(detail))
        return "; ".join(bits)


def carriers_of(itinerary: Itinerary, include_operating: bool) -> set[str]:
    """Every carrier code the airline filter should consider."""
    codes: set[str] = set()
    for journey in (itinerary.outbound, itinerary.inbound):
        for seg in journey.segments:
            codes.add(seg.carrier)
            if include_operating and seg.operating_carrier:
                codes.add(seg.operating_carrier)
    return {c for c in codes if c and c != "??"}


def filter_itineraries(
    itineraries: list[Itinerary], config: Config
) -> tuple[list[Candidate], FilterReport]:
    """Apply hard constraints and attach the onward train leg."""
    report = FilterReport(total_in=len(itineraries))
    kept: list[Candidate] = []

    for itin in itineraries:
        # -- airline exclusions ---------------------------------------------
        codes = carriers_of(itin, config.check_operating_carrier)
        blocked = codes & config.excluded_carriers
        if blocked:
            report.excluded_airline += 1
            report.excluded_carriers_seen |= blocked
            continue

        # -- stops ----------------------------------------------------------
        if max(itin.outbound.stops, itin.inbound.stops) > config.max_stops:
            report.excluded_stops += 1
            continue

        # -- self transfer ----------------------------------------------------
        if itin.self_transfer and not config.allow_self_transfer:
            report.excluded_self_transfer += 1
            continue

        # -- layover sanity (only meaningful with real segment data) ---------
        if not _layovers_acceptable(itin, config):
            report.excluded_layover += 1
            continue

        # -- train leg --------------------------------------------------------
        try:
            train = config.train_leg(itin.arrival_airport)
        except KeyError:
            report.excluded_no_train_data += 1
            continue

        candidate = Candidate(itinerary=itin, train=train, sources=[itin.source])
        candidate.prices_by_source = {itin.source: itin.price}

        # -- total time ceiling (flight + train) ------------------------------
        if candidate.total_hours > config.max_total_hours:
            report.excluded_duration += 1
            continue

        # -- flight time floor (outbound flight only, train excluded) ----------
        if (
            config.min_flight_hours is not None
            and itin.flight_hours < config.min_flight_hours
        ):
            report.excluded_under_flight_min += 1
            continue

        kept.append(candidate)

    report.kept = len(kept)
    return kept, report


def _layovers_acceptable(itin: Itinerary, config: Config) -> bool:
    """Check connection times where we actually know them.

    Scraped journeys are synthetic (one summary segment), so they report no
    layovers and pass by default -- we cannot judge what we cannot see.
    """
    for journey in (itin.outbound, itin.inbound):
        for _airport, minutes in journey.layovers:
            if (
                config.min_layover_minutes is not None
                and minutes < config.min_layover_minutes
            ):
                return False
            if (
                config.max_layover_minutes is not None
                and minutes > config.max_layover_minutes
            ):
                return False
    return True


# ---------------------------------------------------------------------------
# Cross-source matching
# ---------------------------------------------------------------------------


def _fuzzy_key(candidate: Candidate) -> tuple:
    """Coarse identity for matching the same trip across sources.

    Exact signatures only match when both sources gave full segment detail.
    Scraped cards do not, so we fall back to: same dates, same route endpoints,
    same carrier set, same stop count, and outbound duration bucketed to the
    nearest 30 minutes.
    """
    itin = candidate.itinerary
    duration_bucket = round(itin.outbound.duration_minutes / 30)
    carriers = tuple(sorted(c for c in itin.carriers if c and c != "??"))
    return (
        itin.depart_date,
        itin.return_date,
        itin.outbound.origin,
        itin.outbound.destination,
        carriers,
        itin.outbound.stops,
        duration_bucket,
    )


def merge_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """Collapse the same physical trip seen by multiple sources into one."""
    exact: dict[str, list[Candidate]] = defaultdict(list)
    for cand in candidates:
        exact[cand.itinerary.signature()].append(cand)

    # First pass: exact signature matches (full segment data on both sides).
    stage: list[Candidate] = [_combine(group) for group in exact.values()]

    # Second pass: fuzzy match what is left.
    fuzzy: dict[tuple, list[Candidate]] = defaultdict(list)
    for cand in stage:
        fuzzy[_fuzzy_key(cand)].append(cand)

    merged = [_combine(group) for group in fuzzy.values()]
    log.debug(
        "Reconciled %d raw itineraries into %d distinct candidates",
        len(candidates), len(merged),
    )
    return merged


def _apply_price_stats(candidate: Candidate) -> None:
    """Set the quoted price to the cheapest seen and record the spread.

    Called on every candidate, including groups of one, so that a candidate
    merged on the first pass keeps its spread through the second. Recomputing
    from `prices_by_source` is idempotent; resetting it here is not.
    """
    values = list(candidate.prices_by_source.values())
    if not values:
        candidate.price_spread_pct = 0.0
        return
    cheapest, dearest = min(values), max(values)
    candidate.itinerary.price = cheapest
    candidate.price_spread_pct = (
        (dearest - cheapest) / cheapest * 100 if cheapest > 0 else 0.0
    )


def _has_aircraft(itinerary: Itinerary) -> bool:
    """True when any sector names an equipment type."""
    return any(
        seg.aircraft_code
        for journey in (itinerary.outbound, itinerary.inbound)
        for seg in journey.segments
    )


def _combine(group: list[Candidate]) -> Candidate:
    """Merge a group of duplicate candidates into a single richer one."""
    if len(group) == 1:
        cand = group[0]
        cand.sources = sorted(set(cand.sources))
        _apply_price_stats(cand)
        return cand

    # Prefer the representative carrying the most information. Equipment is
    # ranked above segment count because only some sources report it at all:
    # Skyscanner never does, so a tie broken the other way would silently
    # blank the aircraft column for exactly the trips both sources confirmed.
    best = max(
        group,
        key=lambda c: (
            1 if _has_aircraft(c.itinerary) else 0,
            len(c.itinerary.outbound.segments) + len(c.itinerary.inbound.segments),
            1 if c.itinerary.source == "amadeus" else 0,
        ),
    )

    prices: dict[str, float] = {}
    sources: set[str] = set()
    for cand in group:
        sources |= set(cand.sources)
        for source, price in cand.prices_by_source.items():
            # Keep the lowest price each source offered.
            prices[source] = min(price, prices.get(source, price))

    merged = Candidate(
        itinerary=best.itinerary,
        train=best.train,
        sources=sorted(sources),
        prices_by_source=prices,
    )
    # Quote the price you could actually pay, not an average of quotes.
    _apply_price_stats(merged)
    return merged


# ---------------------------------------------------------------------------
# Aircraft enrichment
# ---------------------------------------------------------------------------


def enrich_aircraft(
    candidates: list[Candidate], amadeus_pool: list[Itinerary]
) -> int:
    """Copy aircraft codes from Amadeus onto matching scraped candidates.

    Momondo and Skyscanner do not report equipment codes, so without this the
    aircraft column would be empty for scraped-only results. Matching is on
    date + route + carriers + duration bucket. Returns the number enriched.
    """
    if not amadeus_pool:
        return 0

    index: dict[tuple, Itinerary] = {}
    for itin in amadeus_pool:
        duration_bucket = round(itin.outbound.duration_minutes / 30)
        carriers = tuple(sorted(c for c in itin.carriers if c and c != "??"))
        key = (
            itin.depart_date,
            itin.return_date,
            itin.outbound.origin,
            itin.outbound.destination,
            carriers,
            itin.outbound.stops,
            duration_bucket,
        )
        index.setdefault(key, itin)

    enriched = 0
    for cand in candidates:
        if cand.primary_aircraft:
            continue  # already has real equipment data
        match = index.get(_fuzzy_key(cand))
        if match is None:
            continue
        # Replace the synthetic journeys wholesale: the Amadeus version has
        # true per-segment detail, which is strictly better information.
        cand.itinerary.outbound = match.outbound
        cand.itinerary.inbound = match.inbound
        if "amadeus" not in cand.sources:
            cand.sources = sorted({*cand.sources, "amadeus"})
        cand.prices_by_source.setdefault("amadeus", match.price)
        enriched += 1

    log.debug("Enriched %d candidates with Amadeus aircraft data", enriched)
    return enriched


# ---------------------------------------------------------------------------
# Flags
# ---------------------------------------------------------------------------


def annotate_flags(candidates: list[Candidate], config: Config) -> None:
    """Attach human-readable warnings. Does not remove anything."""
    for cand in candidates:
        flags: list[str] = []

        if cand.total_hours > config.flag_total_hours:
            flags.append(
                f"LONG: {cand.total_hours:.1f}h door-to-door "
                f"(over the {config.flag_total_hours:.0f}h comfort limit)"
            )

        arrival = cand.itinerary.outbound.arrival
        if misses_last_train(arrival, cand.train, config.last_train_departure):
            flags.append(
                f"Lands {arrival:%H:%M} -- too late for the last train to "
                f"Valencia; budget a hotel night"
            )

        if 0 <= arrival.hour < 6:
            flags.append(f"Red-eye arrival at {arrival:%H:%M}")

        if cand.itinerary.self_transfer:
            flags.append("Self-transfer: a missed connection is not protected")

        if not cand.cross_checked:
            flags.append(
                f"Seen on {cand.sources[0]} only -- price not cross-checked"
            )

        if cand.price_spread_pct > 15:
            flags.append(
                f"Sources disagree on price by {cand.price_spread_pct:.0f}%"
            )

        if not cand.primary_aircraft:
            flags.append("Aircraft type not reported by any source")

        if cand.itinerary.outbound.stops >= 2:
            flags.append(f"{cand.itinerary.outbound.stops} stops outbound")

        cand.flags = flags
