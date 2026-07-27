"""Configuration loading: config.yaml plus environment secrets."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from .reference.airlines import build_excluded_set
from .reference.trains import TrainLeg, load_train_legs


def _load_dotenv(path: Path) -> None:
    """Minimal .env reader so the tool works without python-dotenv installed."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        # Real environment variables win over the file.
        if key and key not in os.environ:
            os.environ[key] = value


def _as_date(value: Any, label: str) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(
            f"{label} must be a YYYY-MM-DD date, got {value!r}"
        ) from exc


def _optional_int(value: Any) -> int | None:
    """int(value), treating an explicit null as "disabled" (None).

    Pass `constraints.get(key, default)` so a missing key keeps its old
    default while an explicit `null` disables the limit.
    """
    if value is None:
        return None
    return int(value)


@dataclass
class Config:
    """Parsed configuration. Raw YAML stays available under `.raw`."""

    raw: dict[str, Any]
    root: Path

    # search
    origin: str
    origin_airports: list[str]
    destinations: list[str]
    final_destination: str
    depart_from: date
    depart_to: date
    return_from: date
    return_to: date
    min_trip_days: int
    max_trip_days: int
    adults: int
    cabin: str
    currency: str

    # constraints
    max_total_hours: float
    min_flight_hours: float | None
    flag_total_hours: float
    min_layover_minutes: int | None
    max_layover_minutes: int | None
    allow_self_transfer: bool
    max_stops: int

    # airlines
    excluded_carriers: set[str]
    check_operating_carrier: bool

    # trains
    train_legs: dict[str, TrainLeg]
    last_train_departure: str
    missed_connection_penalty_eur: float

    # scoring
    weights: dict[str, float]
    penalties: dict[str, float]

    # runtime
    providers: dict[str, Any]
    scraping: dict[str, Any]
    strategy: dict[str, Any]
    llm: dict[str, Any]
    output: dict[str, Any]

    # secrets
    ollama_api_key: str | None = None
    ollama_base_url: str = "https://ollama.com"
    ollama_model: str = "glm-5.2:cloud"
    amadeus_client_id: str | None = None
    amadeus_client_secret: str | None = None
    amadeus_env: str = "test"

    warnings: list[str] = field(default_factory=list)

    # -- convenience ---------------------------------------------------------

    @property
    def cache_dir(self) -> Path:
        return self.root / self.scraping.get("cache_dir", ".cache")

    @property
    def output_dir(self) -> Path:
        return self.root / self.output.get("directory", "results")

    def train_leg(self, airport: str) -> TrainLeg:
        """Rail leg for an arrival airport; raises if the airport is unmapped."""
        key = airport.upper()
        if key not in self.train_legs:
            raise KeyError(
                f"No train leg configured for arrival airport {key!r}. "
                f"Add it under `trains:` in config.yaml. "
                f"Configured: {', '.join(sorted(self.train_legs))}"
            )
        return self.train_legs[key]

    def normalised_weights(self) -> dict[str, float]:
        """Weights rescaled to sum to 1.0."""
        total = sum(self.weights.values())
        if total <= 0:
            raise ValueError("scoring.weights must sum to a positive number")
        return {k: v / total for k, v in self.weights.items()}

    def has_amadeus(self) -> bool:
        return bool(self.amadeus_client_id and self.amadeus_client_secret)

    def has_llm(self) -> bool:
        return bool(self.llm.get("enabled") and self.ollama_api_key)


def load_config(path: str | Path = "config.yaml") -> Config:
    """Read config.yaml and .env, validate, and return a Config."""
    cfg_path = Path(path).resolve()
    if not cfg_path.exists():
        raise FileNotFoundError(
            f"Config file not found: {cfg_path}\n"
            "Copy the shipped config.yaml to that location or pass --config."
        )
    root = cfg_path.parent
    _load_dotenv(root / ".env")

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    warnings: list[str] = []

    search = raw.get("search", {})
    constraints = raw.get("constraints", {})
    airlines_cfg = raw.get("airlines", {})
    trains_cfg = raw.get("trains", {})
    scoring = raw.get("scoring", {})

    depart_from = _as_date(search.get("depart_from"), "search.depart_from")
    depart_to = _as_date(search.get("depart_to"), "search.depart_to")
    return_from = _as_date(search.get("return_from"), "search.return_from")
    return_to = _as_date(search.get("return_to"), "search.return_to")

    if depart_to < depart_from:
        raise ValueError("search.depart_to is before search.depart_from")
    if return_to < return_from:
        raise ValueError("search.return_to is before search.return_from")
    if return_to <= depart_from:
        raise ValueError(
            "search.return_to must be after search.depart_from -- "
            "no valid round trip exists in these ranges"
        )

    excluded = build_excluded_set(
        airlines_cfg.get("exclude_groups", []),
        airlines_cfg.get("exclude_codes", []),
        airlines_cfg.get("allow_codes", []),
    )

    train_legs = load_train_legs(trains_cfg)
    destinations = [d.upper() for d in search.get("destinations", [])]
    for dest in destinations:
        if dest not in train_legs:
            warnings.append(
                f"Destination {dest} has no `trains:` entry -- it will be "
                f"skipped during scoring."
            )

    max_total = float(constraints.get("max_total_hours", 25))
    flag_total = float(constraints.get("flag_total_hours", 21))
    raw_min_flight = constraints.get("min_flight_hours")
    min_flight = float(raw_min_flight) if raw_min_flight is not None else None
    if min_flight is not None and min_flight >= max_total:
        warnings.append(
            f"constraints.min_flight_hours ({min_flight}) is not below "
            f"max_total_hours ({max_total}) -- the floor leaves no room for "
            f"any itinerary to pass."
        )
    if flag_total > max_total:
        warnings.append(
            f"constraints.flag_total_hours ({flag_total}) exceeds "
            f"max_total_hours ({max_total}) -- nothing will ever be flagged, "
            f"because anything that high is already excluded."
        )

    llm_cfg = raw.get("llm", {}) or {}

    cfg = Config(
        raw=raw,
        root=root,
        origin=search.get("origin", "TYO").upper(),
        origin_airports=[a.upper() for a in search.get("origin_airports", [])],
        destinations=destinations,
        final_destination=search.get("final_destination", "VLC").upper(),
        depart_from=depart_from,
        depart_to=depart_to,
        return_from=return_from,
        return_to=return_to,
        min_trip_days=int(search.get("min_trip_days", 1)),
        max_trip_days=int(search.get("max_trip_days", 365)),
        adults=int(search.get("adults", 1)),
        cabin=search.get("cabin", "ECONOMY").upper(),
        currency=search.get("currency", "EUR").upper(),
        max_total_hours=max_total,
        min_flight_hours=min_flight,
        flag_total_hours=flag_total,
        min_layover_minutes=_optional_int(constraints.get("min_layover_minutes", 60)),
        max_layover_minutes=_optional_int(constraints.get("max_layover_minutes", 480)),
        allow_self_transfer=bool(constraints.get("allow_self_transfer", False)),
        max_stops=int(constraints.get("max_stops", 2)),
        excluded_carriers=excluded,
        check_operating_carrier=bool(
            airlines_cfg.get("check_operating_carrier", True)
        ),
        train_legs=train_legs,
        last_train_departure=str(trains_cfg.get("last_train_departure", "21:00")),
        missed_connection_penalty_eur=float(
            trains_cfg.get("missed_connection_penalty_eur", 90)
        ),
        weights=dict(scoring.get("weights", {})),
        penalties=dict(scoring.get("penalties", {})),
        providers=raw.get("providers", {}) or {},
        scraping=raw.get("scraping", {}) or {},
        strategy=raw.get("strategy", {}) or {},
        llm=llm_cfg,
        output=raw.get("output", {}) or {},
        ollama_api_key=os.environ.get("OLLAMA_API_KEY") or None,
        ollama_base_url=os.environ.get(
            "OLLAMA_BASE_URL", llm_cfg.get("base_url", "https://ollama.com")
        ).rstrip("/"),
        ollama_model=os.environ.get(
            "OLLAMA_MODEL", llm_cfg.get("model", "glm-5.2:cloud")
        ),
        amadeus_client_id=os.environ.get("AMADEUS_CLIENT_ID") or None,
        amadeus_client_secret=os.environ.get("AMADEUS_CLIENT_SECRET") or None,
        amadeus_env=os.environ.get("AMADEUS_ENV", "test"),
        warnings=warnings,
    )

    if not cfg.weights:
        raise ValueError("scoring.weights is empty -- nothing to rank on")

    if cfg.llm.get("enabled") and not cfg.ollama_api_key:
        cfg.warnings.append(
            "llm.enabled is true but OLLAMA_API_KEY is not set -- "
            "falling back to deterministic scoring only. "
            "Create a key at https://ollama.com/settings/keys"
        )
    if cfg.providers.get("amadeus", {}).get("enabled") and not cfg.has_amadeus():
        cfg.warnings.append(
            "Amadeus provider is enabled but AMADEUS_CLIENT_ID / "
            "AMADEUS_CLIENT_SECRET are not set -- aircraft data will be "
            "sparse and there is no fallback when a scraper is blocked."
        )

    return cfg
