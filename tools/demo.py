"""Run the full pipeline against synthetic data -- no credentials, no network.

Useful for two things: checking the install works, and seeing what the report
looks like before you sign up for anything.

    python tools/demo.py
"""

from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flightsearch import pipeline as pipeline_module  # noqa: E402
from flightsearch.config import load_config  # noqa: E402
from flightsearch.models import Itinerary, Journey, Segment  # noqa: E402
from flightsearch.pipeline import Pipeline  # noqa: E402
from flightsearch.providers.base import SearchProvider  # noqa: E402
from flightsearch.report import emit  # noqa: E402
from flightsearch.cli import _force_utf8_output  # noqa: E402

# Plausible Tokyo -> Spain shapes: (carrier, hub, aircraft, hours, base fare)
ROUTES = [
    ("JL", None, "789", 14.5, 1180),      # NRT-MAD nonstop-ish
    ("IB", None, "35K", 14.8, 1120),
    ("QR", "DOH", "77W", 19.5, 860),
    ("EK", "DXB", "388", 20.5, 830),
    ("AY", "HEL", "359", 17.0, 990),
    ("LH", "FRA", "748", 18.5, 1040),
    ("TK", "IST", "77W", 19.0, 790),
    ("KL", "AMS", "789", 18.0, 1010),
    ("SQ", "SIN", "35K", 22.0, 900),
    ("VY", "BCN", "32N", 21.5, 720),      # weak final leg on purpose
    ("CA", "PEK", "789", 16.0, 640),      # must be filtered out
]


class DemoProvider(SearchProvider):
    name = "amadeus"
    provides_aircraft = True

    def __init__(self, config, label="amadeus"):  # noqa: ANN001
        super().__init__(config)
        self.name = label

    def search(self, request):  # noqa: ANN001
        offset = (request.pair.depart - self.config.depart_from).days
        weekday = request.pair.depart.weekday()
        results = []
        for index, (carrier, hub, aircraft, hours, base) in enumerate(ROUTES):
            # Mid-week departures cheaper; a little spread per source.
            price = base + offset * 18 + (60 if weekday >= 4 else 0)
            if self.name == "skyscanner":
                price -= 25
            elif self.name == "momondo":
                price += 15

            # Route via each destination with a small penalty for the hop.
            dest = request.destination
            extra = {"VLC": 1.6, "MAD": 0.0, "BCN": 0.7}.get(dest, 0.0)
            total_hours = hours + extra
            if total_hours > 24.0:
                continue

            start = datetime.combine(
                request.pair.depart, datetime.min.time()
            ).replace(hour=(9 + index) % 22)

            if hub:
                first = int(total_hours * 60 * 0.62)
                second = int(total_hours * 60 * 0.24)
                segments = [
                    Segment(carrier, f"{100 + index}", "NRT", hub, start,
                            start + timedelta(minutes=first),
                            aircraft_code=aircraft),
                    Segment(carrier, f"{200 + index}", hub, dest,
                            start + timedelta(minutes=first + 110),
                            start + timedelta(
                                minutes=first + 110 + second),
                            aircraft_code="32N"),
                ]
            else:
                segments = [
                    Segment(carrier, f"{100 + index}", "NRT", dest, start,
                            start + timedelta(minutes=int(total_hours * 60)),
                            aircraft_code=aircraft),
                ]

            back = datetime.combine(
                request.pair.ret, datetime.min.time()
            ).replace(hour=11)
            inbound = Journey(segments=[
                Segment(carrier, f"{300 + index}", dest, "NRT", back,
                        back + timedelta(minutes=int(total_hours * 60)),
                        aircraft_code=aircraft)
            ])

            results.append(Itinerary(
                outbound=Journey(segments=segments),
                inbound=inbound,
                price=float(price),
                currency="EUR",
                source=self.name,
                deep_link=f"https://example.invalid/{carrier}/{dest}",
            ))
        return results

    def close(self):
        pass


def main() -> int:
    _force_utf8_output()
    config = load_config(ROOT / "config.yaml")
    config.llm["enabled"] = False
    config.strategy["deep_scan_pairs"] = 6
    config.scraping["cache_ttl_hours"] = 0
    config.output["formats"] = ["terminal", "csv", "html"]
    config.depart_from = date(2026, 9, 10)
    config.depart_to = date(2026, 9, 16)
    config.return_from = date(2026, 10, 5)
    config.return_to = date(2026, 10, 11)
    # The synthetic trips above run 19-31 days; pin the trip-length window so
    # the demo stays self-contained regardless of config.yaml's bounds.
    config.min_trip_days = 19
    config.max_trip_days = 31
    config.warnings = [
        "DEMO MODE -- every figure below is synthetic. Nothing here is a real "
        "fare, schedule or aircraft assignment."
    ]

    # Three sources so cross-checking and price-spread logic are exercised.
    pipeline_module.build_providers = lambda c: (
        [
            DemoProvider(c, "amadeus"),
            DemoProvider(c, "momondo"),
            DemoProvider(c, "skyscanner"),
        ],
        [],
    )

    print("Running demo pipeline with synthetic data...\n")
    with Pipeline(config, progress=lambda m: print(f"  {m}")) as pipe:
        result = pipe.run()

    written = emit(result, config)
    for fmt, path in written.items():
        print(f"Wrote {fmt}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
