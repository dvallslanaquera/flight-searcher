"""Search orchestration.

Two-phase strategy, which is what makes "check every date pair" tractable:

  Phase 1 -- narrow. Price every date pair using the fastest available source
             (Amadeus: a plain HTTP call, ~0.4s each). 60 pairs takes well
             under a minute and yields a real price surface across the whole
             matrix, not a guess.
  Phase 2 -- deepen. Run the full multi-source search, browsers and all, only
             on the best N pairs from phase 1.

Set strategy.mode to "exhaustive" to skip phase 1 and deep-search everything.
That is complete but slow, and far more likely to get the scrapers blocked.

Threading note: Playwright's sync API is single-threaded by contract, so the
scrapers run sequentially. Only the HTTP provider is parallelised.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from .config import Config
from .dates import DatePair, generate_pairs
from .models import Candidate, Itinerary
from .providers import (
    ProviderBlocked,
    ProviderError,
    ResultCache,
    SearchProvider,
    SearchRequest,
    build_providers,
)
from .reconcile import (
    FilterReport,
    annotate_flags,
    enrich_aircraft,
    filter_itineraries,
    merge_candidates,
)
from .scoring import score_candidates

log = logging.getLogger(__name__)


@dataclass
class RunResult:
    candidates: list[Candidate] = field(default_factory=list)
    pairs_considered: int = 0
    pairs_deep_searched: int = 0
    raw_itineraries: int = 0
    filter_report: FilterReport | None = None
    provider_errors: dict[str, list[str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    aircraft_enriched: int = 0
    elapsed_seconds: float = 0.0
    llm_ok: bool = False
    llm_message: str = ""

    @property
    def sources_used(self) -> set[str]:
        used: set[str] = set()
        for cand in self.candidates:
            used |= set(cand.sources)
        return used


class Pipeline:
    def __init__(self, config: Config, progress=None) -> None:  # noqa: ANN001
        self.config = config
        self.cache = ResultCache(
            config.cache_dir,
            ttl_hours=float(config.scraping.get("cache_ttl_hours", 6)),
        )
        self.providers: list[SearchProvider] = []
        self.warnings: list[str] = []
        self._progress = progress or (lambda msg: None)
        #: Sources that served a bot check. Once a site has challenged us,
        #: the remaining requests will be challenged too -- continuing wastes
        #: the run's time and gives the site more reason to keep blocking.
        self._blocked: set[str] = set()

    # -- lifecycle ----------------------------------------------------------

    def __enter__(self) -> "Pipeline":
        self.providers, warnings = build_providers(self.config)
        self.warnings.extend(warnings)
        return self

    def __exit__(self, *exc_info) -> None:
        for provider in self.providers:
            try:
                provider.close()
            except Exception:  # pragma: no cover - teardown is best effort
                pass

    # -- helpers ------------------------------------------------------------

    @property
    def fast_providers(self) -> list[SearchProvider]:
        """HTTP-backed sources: safe to parallelise, cheap to call."""
        return [p for p in self.providers if p.name == "amadeus"]

    @property
    def browser_providers(self) -> list[SearchProvider]:
        """Playwright-backed sources: sequential only."""
        return [p for p in self.providers if p.name != "amadeus"]

    def _requests_for(self, pair: DatePair) -> list[SearchRequest]:
        return [
            SearchRequest(
                origin=self.config.origin,
                destination=dest,
                pair=pair,
                adults=self.config.adults,
                cabin=self.config.cabin,
                currency=self.config.currency,
            )
            for dest in self.config.destinations
        ]

    def _search(
        self, provider: SearchProvider, request: SearchRequest
    ) -> list[Itinerary]:
        """One provider, one request, with caching and error capture."""
        key = request.cache_key(provider.name)
        cached = self.cache.get(key)
        if cached is not None:
            log.debug("Cache hit: %s %s", provider.name, request)
            return _deserialise(cached)

        if provider.name in self._blocked:
            return []

        try:
            results = provider.search(request)
        except ProviderBlocked as exc:
            provider.record_error(f"{request}: BLOCKED - {exc}")
            self._blocked.add(provider.name)
            self.warnings.append(
                f"{provider.name} served a bot check and the rest of its "
                f"requests were skipped. Cached results for it are still "
                f"used. Try again later, raise scraping.min_delay_seconds, "
                f"or run with --headed to complete the challenge by hand."
            )
            return []
        except (ProviderError, Exception) as exc:
            provider.record_error(f"{request}: {exc}")
            return []

        self.cache.put(key, _serialise(results))
        return results

    # -- phase 1: narrow ----------------------------------------------------

    def narrow_pairs(self, pairs: list[DatePair]) -> tuple[list[DatePair], int]:
        """Score every date pair cheaply, return the best N.

        Falls back to an evenly-spaced sample if no fast provider is
        configured -- deep-searching a browser-scraped sample of every pair
        would defeat the point of the phase.
        """
        deep_n = int(self.config.strategy.get("deep_scan_pairs", 15))
        if len(pairs) <= deep_n:
            return pairs, 0

        fast = self.fast_providers
        if not fast:
            stride = max(1, len(pairs) // deep_n)
            sampled = pairs[::stride][:deep_n]
            self.warnings.append(
                "Phase 1 needs a fast HTTP source (Amadeus) to price the whole "
                "date matrix. Without it, the run falls back to an evenly "
                f"spaced sample of {len(sampled)} pairs and may miss the "
                "cheapest dates. Set AMADEUS_CLIENT_ID / AMADEUS_CLIENT_SECRET, "
                "or use --exhaustive."
            )
            return sampled, 0

        provider = fast[0]
        self._progress(
            f"Phase 1: pricing {len(pairs)} date pairs via {provider.name}"
        )

        best: dict[DatePair, float] = {}
        scanned = 0
        max_workers = max(1, int(self.config.scraping.get("concurrency", 2)))

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {}
            for pair in pairs:
                for request in self._requests_for(pair):
                    futures[pool.submit(self._search, provider, request)] = pair

            for future in as_completed(futures):
                pair = futures[future]
                scanned += 1
                try:
                    results = future.result()
                except Exception as exc:  # pragma: no cover - defensive
                    log.debug("Phase 1 task failed for %s: %s", pair, exc)
                    continue
                if not results:
                    continue
                cheapest = min(r.price for r in results)
                if pair not in best or cheapest < best[pair]:
                    best[pair] = cheapest

        if not best:
            self.warnings.append(
                "Phase 1 found no prices at all -- the fast provider returned "
                "nothing for every date pair. Falling back to an evenly spaced "
                "sample. Check the Amadeus credentials and route coverage."
            )
            stride = max(1, len(pairs) // deep_n)
            return pairs[::stride][:deep_n], scanned

        ranked = sorted(best.items(), key=lambda kv: kv[1])
        chosen = [pair for pair, _price in ranked[:deep_n]]
        chosen.sort(key=lambda p: (p.depart, p.ret))
        self._progress(
            f"Phase 1 priced {len(best)} pairs; "
            f"cheapest EUR {ranked[0][1]:.0f} on {ranked[0][0]}"
        )
        return chosen, scanned

    # -- phase 2: deepen ----------------------------------------------------

    def deep_search(self, pairs: list[DatePair]) -> list[Itinerary]:
        """Full multi-source search across the chosen date pairs."""
        collected: list[Itinerary] = []
        total = len(pairs) * len(self.config.destinations)
        done = 0

        # Fast providers first and in parallel -- they also seed the aircraft
        # data that enrichment later copies onto scraped results.
        for provider in self.fast_providers:
            max_workers = max(1, int(self.config.scraping.get("concurrency", 2)))
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = [
                    pool.submit(self._search, provider, request)
                    for pair in pairs
                    for request in self._requests_for(pair)
                ]
                for future in as_completed(futures):
                    done += 1
                    try:
                        collected.extend(future.result())
                    except Exception as exc:  # pragma: no cover
                        log.debug("Deep search task failed: %s", exc)
            self._progress(
                f"{provider.name}: {len(collected)} itineraries so far"
            )

        # Browser providers, strictly sequential.
        for provider in self.browser_providers:
            before = len(collected)
            for index, pair in enumerate(pairs, start=1):
                for request in self._requests_for(pair):
                    collected.extend(self._search(provider, request))
                    done += 1
                self._progress(
                    f"{provider.name}: pair {index}/{len(pairs)} "
                    f"({len(collected)} itineraries)"
                )
                # Keep looping once blocked -- the remaining pairs may still
                # have cached results worth collecting -- but stop pacing
                # ourselves politely against a wall we are no longer touching.
                if index < len(pairs) and provider.name not in self._blocked:
                    provider.pause()
            gained = len(collected) - before
            if gained == 0 and provider.errors and provider.name not in self._blocked:
                self.warnings.append(
                    f"{provider.name} returned nothing across all "
                    f"{len(pairs)} date pairs -- see the errors section."
                )

        log.debug("Deep search completed %d/%d requests", done, total)
        return collected

    # -- run ----------------------------------------------------------------

    def run(self) -> RunResult:
        started = time.monotonic()
        result = RunResult()

        pairs = generate_pairs(
            self.config.depart_from,
            self.config.depart_to,
            self.config.return_from,
            self.config.return_to,
            self.config.min_trip_days,
            self.config.max_trip_days,
        )
        result.pairs_considered = len(pairs)
        if not pairs:
            result.warnings.append(
                "No date pairs satisfy the configured ranges and trip-length "
                f"window ({self.config.min_trip_days}-"
                f"{self.config.max_trip_days} days). Widen either one."
            )
            result.elapsed_seconds = time.monotonic() - started
            return result

        mode = str(self.config.strategy.get("mode", "two_phase")).lower()
        if mode == "exhaustive":
            chosen = pairs
            self._progress(f"Exhaustive mode: deep-searching all {len(pairs)} pairs")
        else:
            chosen, _scanned = self.narrow_pairs(pairs)
        result.pairs_deep_searched = len(chosen)

        raw = self.deep_search(chosen)
        result.raw_itineraries = len(raw)

        if not raw:
            result.warnings.extend(self.warnings)
            result.provider_errors = {
                p.name: p.errors for p in self.providers if p.errors
            }
            result.warnings.append(
                "No itineraries were returned by any source. If the scrapers "
                "were blocked, configure Amadeus as a fallback; if Amadeus is "
                "configured, check that the route and dates are actually "
                "bookable."
            )
            result.elapsed_seconds = time.monotonic() - started
            return result

        candidates, report = filter_itineraries(raw, self.config)
        result.filter_report = report

        candidates = merge_candidates(candidates)

        amadeus_pool = [i for i in raw if i.source == "amadeus"]
        result.aircraft_enriched = enrich_aircraft(candidates, amadeus_pool)

        annotate_flags(candidates, self.config)
        result.candidates = score_candidates(candidates, self.config)

        result.provider_errors = {
            p.name: p.errors for p in self.providers if p.errors
        }
        result.warnings.extend(self.warnings)
        result.elapsed_seconds = time.monotonic() - started
        return result


# ---------------------------------------------------------------------------
# Cache (de)serialisation
# ---------------------------------------------------------------------------


def _serialise(itineraries: list[Itinerary]) -> list[dict]:
    def journey(j) -> dict:  # noqa: ANN001
        return {
            "reported_stops": j.reported_stops,
            "reported_duration_minutes": j.reported_duration_minutes,
            "segments": [
                {
                    "carrier": s.carrier,
                    "flight_number": s.flight_number,
                    "origin": s.origin,
                    "destination": s.destination,
                    "departure": s.departure.isoformat(),
                    "arrival": s.arrival.isoformat(),
                    "operating_carrier": s.operating_carrier,
                    "aircraft_code": s.aircraft_code,
                    "duration_minutes": s.duration_minutes,
                }
                for s in j.segments
            ],
        }

    return [
        {
            "outbound": journey(i.outbound),
            "inbound": journey(i.inbound),
            "price": i.price,
            "currency": i.currency,
            "source": i.source,
            "deep_link": i.deep_link,
            "self_transfer": i.self_transfer,
            "fare_brand": i.fare_brand,
        }
        for i in itineraries
    ]


def _deserialise(payload: list[dict]) -> list[Itinerary]:
    from datetime import datetime

    from .models import Journey, Segment

    def journey(raw: dict) -> Journey:
        return Journey(
            segments=[
                Segment(
                    carrier=s["carrier"],
                    flight_number=s["flight_number"],
                    origin=s["origin"],
                    destination=s["destination"],
                    departure=datetime.fromisoformat(s["departure"]),
                    arrival=datetime.fromisoformat(s["arrival"]),
                    operating_carrier=s.get("operating_carrier"),
                    aircraft_code=s.get("aircraft_code"),
                    duration_minutes=s.get("duration_minutes"),
                )
                for s in raw["segments"]
            ],
            reported_stops=raw.get("reported_stops"),
            reported_duration_minutes=raw.get("reported_duration_minutes"),
        )

    out: list[Itinerary] = []
    for raw in payload:
        try:
            out.append(
                Itinerary(
                    outbound=journey(raw["outbound"]),
                    inbound=journey(raw["inbound"]),
                    price=float(raw["price"]),
                    currency=raw.get("currency", "EUR"),
                    source=raw.get("source", "cache"),
                    deep_link=raw.get("deep_link"),
                    self_transfer=bool(raw.get("self_transfer", False)),
                    fare_brand=raw.get("fare_brand"),
                )
            )
        except (KeyError, ValueError, TypeError) as exc:
            log.debug("Dropping unreadable cached itinerary: %s", exc)
    return out
