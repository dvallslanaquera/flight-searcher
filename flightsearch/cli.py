"""Command-line entry point."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime

from . import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flight-searcher",
        description=(
            "Rank Tokyo -> Valencia itineraries across Momondo, Skyscanner "
            "and Amadeus, costing the onward train from Madrid or Barcelona."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python -m flightsearch                     run with config.yaml\n"
            "  python -m flightsearch --dry-run           show the date matrix only\n"
            "  python -m flightsearch --exhaustive        search every date pair\n"
            "  python -m flightsearch --no-llm --top 10   scores only, top 10\n"
            "  python -m flightsearch --explain 1         break down the winner\n"
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--config", default="config.yaml", help="path to config.yaml"
    )

    dates = parser.add_argument_group("date overrides (YYYY-MM-DD)")
    dates.add_argument("--depart-from")
    dates.add_argument("--depart-to")
    dates.add_argument("--return-from")
    dates.add_argument("--return-to")
    dates.add_argument(
        "--min-trip-days", type=int, help="shortest acceptable trip length"
    )
    dates.add_argument(
        "--max-trip-days", type=int, help="longest acceptable trip length"
    )

    search = parser.add_argument_group("search")
    search.add_argument(
        "--destinations",
        help="comma-separated arrival airports, e.g. VLC,MAD,BCN",
    )
    search.add_argument(
        "--exhaustive",
        action="store_true",
        help="deep-search every date pair instead of the two-phase narrowing",
    )
    search.add_argument(
        "--deep-pairs",
        type=int,
        help="how many date pairs get the full multi-source search",
    )
    search.add_argument(
        "--cabin",
        choices=["ECONOMY", "PREMIUM_ECONOMY", "BUSINESS", "FIRST"],
    )

    behaviour = parser.add_argument_group("behaviour")
    behaviour.add_argument(
        "--no-llm", action="store_true", help="skip the GLM-5.2 review pass"
    )
    behaviour.add_argument(
        "--headed",
        action="store_true",
        help="show the browser window (helps when a scraper is being blocked)",
    )
    behaviour.add_argument(
        "--no-cache", action="store_true", help="ignore cached provider results"
    )
    behaviour.add_argument(
        "--clear-cache", action="store_true", help="delete the cache and exit"
    )
    behaviour.add_argument("--top", type=int, help="rows to show in the terminal")
    behaviour.add_argument(
        "--explain",
        type=int,
        metavar="RANK",
        help="print the score breakdown for one result",
    )
    behaviour.add_argument(
        "--dry-run",
        action="store_true",
        help="validate config and print the date matrix without searching",
    )
    behaviour.add_argument("-v", "--verbose", action="store_true")
    return parser


def _parse_date(value: str, label: str):  # noqa: ANN202
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise SystemExit(
            f"error: --{label} must be YYYY-MM-DD, got {value!r}"
        ) from None


def apply_overrides(config, args) -> None:  # noqa: ANN001
    if args.depart_from:
        config.depart_from = _parse_date(args.depart_from, "depart-from")
    if args.depart_to:
        config.depart_to = _parse_date(args.depart_to, "depart-to")
    if args.return_from:
        config.return_from = _parse_date(args.return_from, "return-from")
    if args.return_to:
        config.return_to = _parse_date(args.return_to, "return-to")
    if args.min_trip_days is not None:
        config.min_trip_days = args.min_trip_days
    if args.max_trip_days is not None:
        config.max_trip_days = args.max_trip_days
    if args.destinations:
        config.destinations = [
            d.strip().upper() for d in args.destinations.split(",") if d.strip()
        ]
    if args.cabin:
        config.cabin = args.cabin
    if args.exhaustive:
        config.strategy["mode"] = "exhaustive"
    if args.deep_pairs is not None:
        config.strategy["deep_scan_pairs"] = args.deep_pairs
    if args.no_llm:
        config.llm["enabled"] = False
    if args.headed:
        config.scraping["headless"] = False
    if args.no_cache:
        config.scraping["cache_ttl_hours"] = 0
    if args.top is not None:
        config.output["top_n"] = args.top

    if config.depart_to < config.depart_from:
        raise SystemExit("error: --depart-to is before --depart-from")
    if config.return_to < config.return_from:
        raise SystemExit("error: --return-to is before --return-from")


def _force_utf8_output() -> None:
    """Stop a legacy console codepage from crashing the run.

    Windows consoles default to a regional codepage (cp932 on a Japanese
    system, cp1252 on a Western one). Airline names, aircraft notes and the
    box-drawing characters in the table are all outside those sets, so a
    single unencodable character would otherwise kill the process partway
    through printing results. Replacement characters are a far better outcome
    than a UnicodeEncodeError traceback.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            # Redirected to something that cannot be reconfigured; the
            # errors="replace" fallback below still applies where it can.
            pass


def main(argv: list[str] | None = None) -> int:
    _force_utf8_output()
    args = build_parser().parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)-7s %(name)s: %(message)s",
    )
    # Playwright is extremely chatty at DEBUG.
    logging.getLogger("playwright").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    from .config import load_config

    try:
        config = load_config(args.config)
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    apply_overrides(config, args)

    if args.clear_cache:
        from .providers import ResultCache

        removed = ResultCache(config.cache_dir).clear()
        print(f"Cleared {removed} cached entries from {config.cache_dir}")
        return 0

    from .dates import generate_pairs, summarise

    pairs = generate_pairs(
        config.depart_from, config.depart_to,
        config.return_from, config.return_to,
        config.min_trip_days, config.max_trip_days,
    )

    if args.dry_run:
        return _dry_run(config, pairs, summarise)

    if not pairs:
        print(
            "error: no date pairs satisfy the ranges and trip-length window "
            f"({config.min_trip_days}-{config.max_trip_days} days). "
            "Widen either one.",
            file=sys.stderr,
        )
        return 1

    from .pipeline import Pipeline
    from .report import emit

    def progress(message: str) -> None:
        print(f"  {message}", flush=True)

    print(f"Searching: {summarise(pairs)}")
    for warning in config.warnings:
        print(f"  ! {warning}")

    try:
        with Pipeline(config, progress=progress) as pipeline:
            result = pipeline.run()
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted. Cached partial results are kept.", file=sys.stderr)
        return 130

    if config.has_llm() and result.candidates:
        from .llm import review

        print(f"  Reviewing top candidates with {config.ollama_model}...")
        result.llm_ok, result.llm_message = review(result.candidates, config)
    elif config.llm.get("enabled") and not config.ollama_api_key:
        result.llm_message = "skipped -- OLLAMA_API_KEY not set"

    written = emit(result, config)

    if args.explain is not None:
        _explain(result, config, args.explain)

    for fmt, path in written.items():
        print(f"Wrote {fmt}: {path}")

    return 0 if result.candidates else 1


def _dry_run(config, pairs, summarise) -> int:  # noqa: ANN001
    from .reference.airlines import describe_exclusions

    print("Configuration OK.\n")
    print(f"  Origin           {config.origin} {config.origin_airports}")
    print(f"  Destinations     {', '.join(config.destinations)}")
    print(f"  Final stop       {config.final_destination}")
    print(f"  Cabin            {config.cabin}  x{config.adults} adult(s)")
    print(f"  Depart window    {config.depart_from} to {config.depart_to}")
    print(f"  Return window    {config.return_from} to {config.return_to}")
    print(f"  Trip length      {config.min_trip_days}-{config.max_trip_days} days")
    print(f"  Max total time   {config.max_total_hours}h "
          f"(flag over {config.flag_total_hours}h)")
    if config.min_flight_hours is not None:
        print(f"  Min flight time  {config.min_flight_hours}h")
    print(f"  Excluded         {describe_exclusions(config.excluded_carriers)}")
    print(f"                   ({len(config.excluded_carriers)} carriers total)")
    print()
    for airport, leg in sorted(config.train_legs.items()):
        if airport not in config.destinations:
            continue
        print(f"  Train from {airport}: {leg.short_label():<20} {leg.name}")
    print()
    print(f"  {summarise(pairs)}")
    mode = config.strategy.get("mode", "two_phase")
    if mode == "exhaustive":
        print(f"  Strategy: exhaustive -- all {len(pairs)} pairs deep-searched")
    else:
        deep = int(config.strategy.get("deep_scan_pairs", 15))
        print(
            f"  Strategy: two-phase -- price all {len(pairs)}, "
            f"deep-search the best {min(deep, len(pairs))}"
        )
    print()
    for pair in pairs[:10]:
        print(f"    {pair}")
    if len(pairs) > 10:
        print(f"    ... and {len(pairs) - 10} more")
    print()
    for warning in config.warnings:
        print(f"  ! {warning}")
    return 0


def _explain(result, config, rank: int) -> None:  # noqa: ANN001
    from .scoring import explain

    if not 1 <= rank <= len(result.candidates):
        print(
            f"\n--explain {rank}: out of range "
            f"(1-{len(result.candidates)} available)",
            file=sys.stderr,
        )
        return
    cand = result.candidates[rank - 1]
    print(f"\n--- score breakdown, rank {rank} ---")
    print(f"{cand.itinerary}")
    print(f"train: {cand.train.name}")
    print()
    print(explain(cand, config))
    if cand.flags:
        print("\nflags:")
        for flag in cand.flags:
            print(f"  - {flag}")


if __name__ == "__main__":
    raise SystemExit(main())
