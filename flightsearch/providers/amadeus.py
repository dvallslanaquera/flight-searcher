"""Amadeus Self-Service API provider.

This is the only source that reliably reports the aircraft equipment code, so
it doubles as the enrichment source for scraped results. It is also the
fallback when Momondo or Skyscanner get blocked.

Free tier: register a "Self-Service" app at https://developers.amadeus.com.
The `test` environment returns cached rather than live fares -- fine for
ranking and shape-checking, but confirm the actual price before booking.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timedelta

import httpx

from ..models import Itinerary, Journey, Segment
from .base import ProviderError, SearchProvider, SearchRequest

log = logging.getLogger(__name__)

BASE_URLS = {
    "test": "https://test.api.amadeus.com",
    "production": "https://api.amadeus.com",
}

_ISO_DURATION = re.compile(
    r"^P(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)


def parse_iso_duration(value: str | None) -> int | None:
    """ISO-8601 duration ("PT13H45M") to whole minutes."""
    if not value:
        return None
    match = _ISO_DURATION.match(value.strip())
    if not match:
        return None
    parts = {k: int(v) for k, v in match.groupdict(default="0").items()}
    return parts["days"] * 1440 + parts["hours"] * 60 + parts["minutes"]


class AmadeusProvider(SearchProvider):
    name = "amadeus"
    provides_aircraft = True
    supports_price_grid = False

    def __init__(self, config) -> None:  # noqa: ANN001
        super().__init__(config)
        if not config.has_amadeus():
            raise ProviderError(
                "Amadeus credentials missing. Set AMADEUS_CLIENT_ID and "
                "AMADEUS_CLIENT_SECRET in .env, or disable the provider in "
                "config.yaml."
            )
        env = (config.amadeus_env or "test").lower()
        if env not in BASE_URLS:
            raise ProviderError(
                f"AMADEUS_ENV must be 'test' or 'production', got {env!r}"
            )
        self.base_url = BASE_URLS[env]
        self.environment = env
        self._token: str | None = None
        self._token_expires = datetime.min
        self._lock = threading.Lock()
        self._client = httpx.Client(timeout=45.0)
        # Free tier is rate limited; keep a floor between calls.
        self._min_interval = 0.35
        self._last_call = 0.0

    # -- auth ---------------------------------------------------------------

    def _access_token(self) -> str:
        with self._lock:
            if self._token and datetime.now() < self._token_expires:
                return self._token
            resp = self._client.post(
                f"{self.base_url}/v1/security/oauth2/token",
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.config.amadeus_client_id,
                    "client_secret": self.config.amadeus_client_secret,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if resp.status_code == 401:
                raise ProviderError(
                    "Amadeus rejected the credentials (401). Check "
                    "AMADEUS_CLIENT_ID / AMADEUS_CLIENT_SECRET, and that the "
                    f"key belongs to the '{self.environment}' environment."
                )
            resp.raise_for_status()
            payload = resp.json()
            self._token = payload["access_token"]
            # Refresh a minute early rather than racing the expiry.
            self._token_expires = datetime.now() + timedelta(
                seconds=max(60, int(payload.get("expires_in", 1799)) - 60)
            )
            return self._token

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_call
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_call = time.monotonic()

    # -- search -------------------------------------------------------------

    def search(self, request: SearchRequest) -> list[Itinerary]:
        params = {
            "originLocationCode": request.origin,
            "destinationLocationCode": request.destination,
            "departureDate": request.pair.depart.isoformat(),
            "returnDate": request.pair.ret.isoformat(),
            "adults": request.adults,
            "currencyCode": request.currency,
            "travelClass": request.cabin,
            "max": 50,
        }
        max_stops = getattr(self.config, "max_stops", 2)
        if max_stops == 0:
            params["nonStop"] = "true"

        self._throttle()
        try:
            resp = self._client.get(
                f"{self.base_url}/v2/shopping/flight-offers",
                params=params,
                headers={"Authorization": f"Bearer {self._access_token()}"},
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"Amadeus request failed: {exc}") from exc

        if resp.status_code == 429:
            raise ProviderError(
                "Amadeus rate limit hit (429). The free tier allows a limited "
                "number of calls per second and per month -- reduce "
                "strategy.deep_scan_pairs or wait before retrying."
            )
        if resp.status_code >= 400:
            detail = self._error_detail(resp)
            raise ProviderError(f"Amadeus returned {resp.status_code}: {detail}")

        payload = resp.json()
        dictionaries = payload.get("dictionaries", {})
        offers = payload.get("data", [])
        results: list[Itinerary] = []
        for offer in offers:
            try:
                results.append(self._parse_offer(offer, dictionaries, request))
            except (KeyError, ValueError, IndexError) as exc:
                log.debug("Skipping unparseable Amadeus offer: %s", exc)
        return results

    @staticmethod
    def _error_detail(resp: httpx.Response) -> str:
        try:
            errors = resp.json().get("errors", [])
            if errors:
                first = errors[0]
                title = first.get("title", "")
                detail = first.get("detail", "")
                return f"{title} - {detail}".strip(" -")
        except (ValueError, AttributeError):
            pass
        return resp.text[:200]

    def _parse_offer(
        self, offer: dict, dictionaries: dict, request: SearchRequest
    ) -> Itinerary:
        itineraries = offer["itineraries"]
        if len(itineraries) < 2:
            raise ValueError("offer is not a round trip")

        journeys = [self._parse_journey(it) for it in itineraries[:2]]
        price = float(offer["price"]["grandTotal"])

        # Amadeus flags a "one-way combinable" offer, which behaves like a
        # self-transfer for connection-protection purposes.
        self_transfer = bool(offer.get("oneWay")) and len(itineraries) > 1

        return Itinerary(
            outbound=journeys[0],
            inbound=journeys[1],
            price=price,
            currency=offer["price"].get("currency", request.currency),
            source=self.name,
            deep_link=None,
            self_transfer=self_transfer,
            fare_brand=self._fare_brand(offer),
        )

    @staticmethod
    def _fare_brand(offer: dict) -> str | None:
        try:
            pricing = offer["travelerPricings"][0]["fareDetailsBySegment"][0]
            return pricing.get("brandedFareLabel") or pricing.get("cabin")
        except (KeyError, IndexError):
            return None

    def _parse_journey(self, raw: dict) -> Journey:
        segments = [self._parse_segment(s) for s in raw["segments"]]
        if not segments:
            raise ValueError("itinerary has no segments")
        return Journey(segments=segments)

    @staticmethod
    def _parse_segment(raw: dict) -> Segment:
        operating = (raw.get("operating") or {}).get("carrierCode")
        return Segment(
            carrier=raw["carrierCode"],
            flight_number=str(raw.get("number", "")),
            origin=raw["departure"]["iataCode"],
            destination=raw["arrival"]["iataCode"],
            departure=datetime.fromisoformat(raw["departure"]["at"]),
            arrival=datetime.fromisoformat(raw["arrival"]["at"]),
            operating_carrier=operating,
            aircraft_code=(raw.get("aircraft") or {}).get("code"),
            duration_minutes=parse_iso_duration(raw.get("duration")),
        )

    def close(self) -> None:
        self._client.close()
