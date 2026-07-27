"""Provider interface plus the on-disk result cache.

Every source -- scraped or API -- implements `SearchProvider` so the pipeline
can treat them uniformly and so a failure in one never takes down the run.
"""

from __future__ import annotations

import hashlib
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from ..dates import DatePair
from ..models import Itinerary

log = logging.getLogger(__name__)


class ProviderError(RuntimeError):
    """A provider failed in a way the pipeline should record but survive."""


class ProviderBlocked(ProviderError):
    """The source served a bot-check / captcha instead of results."""


@dataclass
class SearchRequest:
    origin: str
    destination: str
    pair: DatePair
    adults: int = 1
    cabin: str = "ECONOMY"
    currency: str = "EUR"

    def cache_key(self, provider: str) -> str:
        raw = (
            f"{provider}|{self.origin}|{self.destination}|"
            f"{self.pair.depart}|{self.pair.ret}|"
            f"{self.adults}|{self.cabin}|{self.currency}"
        )
        return hashlib.sha1(raw.encode()).hexdigest()[:20]

    def __str__(self) -> str:
        return (
            f"{self.origin}->{self.destination} "
            f"{self.pair.depart:%Y-%m-%d}/{self.pair.ret:%Y-%m-%d}"
        )


@dataclass
class PriceGridEntry:
    """One cell of a flexible-date price calendar: cheap, coarse signal."""

    pair: DatePair
    price: float
    currency: str = "EUR"
    source: str = ""


class ResultCache:
    """Disk cache so re-runs and crash recovery don't re-hit the sources."""

    def __init__(self, directory: Path, ttl_hours: float = 6.0) -> None:
        self.directory = Path(directory)
        self.ttl = timedelta(hours=ttl_hours)
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.directory / f"{key}.json"

    def get(self, key: str) -> list[dict] | None:
        path = self._path(key)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            stamped = datetime.fromisoformat(payload["cached_at"])
        except (json.JSONDecodeError, KeyError, ValueError):
            log.debug("Discarding unreadable cache entry %s", path.name)
            path.unlink(missing_ok=True)
            return None
        if datetime.now() - stamped > self.ttl:
            return None
        return payload.get("results", [])

    def put(self, key: str, results: list[dict]) -> None:
        payload = {"cached_at": datetime.now().isoformat(), "results": results}
        try:
            self._path(key).write_text(
                json.dumps(payload, default=str), encoding="utf-8"
            )
        except OSError as exc:
            log.warning("Could not write cache entry %s: %s", key, exc)

    def clear(self) -> int:
        count = 0
        for path in self.directory.glob("*.json"):
            path.unlink(missing_ok=True)
            count += 1
        return count


class SearchProvider(ABC):
    """One flight data source."""

    name: str = "base"
    #: True when this source reports aircraft equipment codes.
    provides_aircraft: bool = False
    #: True when this source can return a cheap flexible-date price grid.
    supports_price_grid: bool = False

    def __init__(self, config) -> None:  # noqa: ANN001 - avoids a circular import
        self.config = config
        self.errors: list[str] = []

    @abstractmethod
    def search(self, request: SearchRequest) -> list[Itinerary]:
        """Full result list for one origin/destination/date pair."""

    def price_grid(
        self, origin: str, destination: str, pairs: list[DatePair]
    ) -> list[PriceGridEntry]:
        """Cheap approximate prices across many date pairs.

        Providers that cannot do this return an empty list and the pipeline
        falls back to sampling.
        """
        return []

    def close(self) -> None:
        """Release any browser or HTTP resources."""

    def pause(self) -> None:
        """Wait between requests. No-op unless the source needs pacing.

        Scrapers override this to apply a jittered delay; API-backed providers
        do their own throttling and leave it alone.
        """

    def record_error(self, message: str) -> None:
        log.warning("[%s] %s", self.name, message)
        self.errors.append(message)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
