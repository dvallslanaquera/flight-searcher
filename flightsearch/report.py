"""Output rendering: terminal table, CSV and a self-contained HTML report."""

from __future__ import annotations

import csv
import html
import logging
from datetime import datetime
from pathlib import Path

from .config import Config
from .models import Candidate
from .pipeline import RunResult
from .reference.airlines import airline_name

log = logging.getLogger(__name__)

COLUMNS = [
    "rank", "score", "depart", "return", "route", "arrive_at", "airlines",
    "aircraft", "stops", "flight_h", "train", "total_h", "airfare_eur",
    "train_eur", "total_eur", "arrives_valencia", "sources", "flags",
    "llm_rank", "llm_verdict", "llm_warning", "link",
]

# Hardcoded fallback if a live rate can't be fetched and config pins nothing.
_JPY_FALLBACK = 165.0


def _eur_jpy_rate(config: Config) -> float:
    """EUR -> JPY rate for display, with three layers of fallback.

    1. config.output.eur_to_jpy if pinned to a positive number (deterministic).
    2. A live rate from a free no-key endpoint.
    3. A hardcoded constant so a network failure never breaks the report.
    """
    pinned = config.output.get("eur_to_jpy")
    if isinstance(pinned, (int, float)) and pinned > 0:
        return float(pinned)
    try:
        import httpx

        resp = httpx.get("https://open.er-api.com/v6/latest/EUR", timeout=10.0)
        jpy = resp.json().get("rates", {}).get("JPY")
        if isinstance(jpy, (int, float)) and jpy > 0:
            return float(jpy)
    except Exception as exc:  # network errors must not kill the report
        log.debug("live JPY rate unavailable: %s", exc)
    return _JPY_FALLBACK


def _display_currency(config: Config) -> str:
    return str(config.output.get("display_currency", config.currency)).upper()


def _price_text(eur: float, rate: float, currency: str) -> str:
    """Format a EUR amount for display. JPY primary with EUR in parens;
    otherwise just EUR."""
    if currency == "JPY":
        return f"¥{eur * rate:,.0f} (€{eur:,.0f})"
    return f"€{eur:,.0f}"


def _short_price_text(eur: float, rate: float, currency: str) -> str:
    """Compact form for the terminal table: JPY only when displaying JPY."""
    if currency == "JPY":
        return f"¥{eur * rate:,.0f}"
    return f"{eur:,.0f}"


def _airlines_label(candidate: Candidate) -> str:
    codes = sorted(c for c in candidate.itinerary.carriers if c and c != "??")
    if not codes:
        return "Unknown"
    return ", ".join(f"{airline_name(c)} ({c})" for c in codes)


def _airlines_short(candidate: Candidate) -> str:
    codes = sorted(c for c in candidate.itinerary.carriers if c and c != "??")
    return "/".join(codes) if codes else "??"


def to_row(candidate: Candidate, rank: int) -> dict[str, object]:
    itin = candidate.itinerary
    return {
        "rank": rank,
        "score": round(candidate.score, 4),
        "depart": itin.depart_date.isoformat(),
        "return": itin.return_date.isoformat(),
        "route": itin.outbound.route(),
        "arrive_at": itin.arrival_airport,
        "airlines": _airlines_label(candidate),
        "aircraft": candidate.aircraft_summary(),
        "stops": itin.outbound.stops,
        "flight_h": round(itin.flight_hours, 1),
        "train": candidate.train.short_label(),
        "total_h": round(candidate.total_hours, 1),
        "airfare_eur": round(itin.price, 2),
        "train_eur": round(candidate.train.typical_cost_eur, 2),
        "total_eur": round(candidate.total_cost, 2),
        "arrives_valencia": candidate.arrival_in_valencia.strftime(
            "%Y-%m-%d %H:%M"
        ),
        "sources": ", ".join(candidate.sources),
        "flags": " | ".join(candidate.flags),
        "llm_rank": candidate.llm_rank if candidate.llm_rank else "",
        "llm_verdict": candidate.llm_verdict,
        "llm_warning": candidate.llm_warning,
        "link": itin.deep_link or "",
    }


# ---------------------------------------------------------------------------
# Terminal
# ---------------------------------------------------------------------------


def diversify(
    candidates: list[Candidate], max_per_route: int, limit: int
) -> list[Candidate]:
    """Cap how many rows any single carrier+route may occupy.

    Without this the table fills with one airline on twenty consecutive dates
    -- technically the correct ranking, but it hides the alternatives you are
    trying to compare. Order is preserved; the surplus is simply held back
    until the varied options have had their turn.
    """
    if max_per_route <= 0:
        return candidates[:limit]

    seen: dict[tuple, int] = {}
    primary: list[Candidate] = []
    overflow: list[Candidate] = []

    for cand in candidates:
        key = (
            tuple(sorted(cand.itinerary.carriers)),
            cand.itinerary.outbound.route(),
        )
        count = seen.get(key, 0)
        if count < max_per_route:
            seen[key] = count + 1
            primary.append(cand)
        else:
            overflow.append(cand)

    # Backfill from the overflow if diversifying left us short.
    return (primary + overflow)[:limit]


def render_terminal(result: RunResult, config: Config) -> None:
    try:
        from rich.console import Console
        from rich.panel import Panel
        from rich.table import Table
    except ImportError:
        _render_plain(result, config)
        return

    console = Console()
    # A squeezed table is worse than a scrolling one. 168 is the narrowest
    # width that fits every fixed column plus a readable Notes column; below
    # that rich starts clipping the right-hand edge.
    width = max(console.width, 168)
    console = Console(width=width)

    top_n = int(config.output.get("top_n", 20))
    max_per_route = int(config.output.get("max_per_route", 3))
    candidates = diversify(result.candidates, max_per_route, top_n)

    currency = _display_currency(config)
    rate = _eur_jpy_rate(config) if currency == "JPY" else 1.0
    cost_header = "Cost" if currency == "JPY" else "EUR"

    console.print()
    console.print(
        Panel.fit(
            f"[bold]{config.origin} -> Valencia[/bold]   "
            f"{config.depart_from} to {config.depart_to}  /  "
            f"return {config.return_from} to {config.return_to}\n"
            f"{result.pairs_considered} date pairs considered, "
            f"{result.pairs_deep_searched} deep-searched  |  "
            f"{result.raw_itineraries} raw itineraries  |  "
            f"{len(result.candidates)} ranked  |  "
            f"{result.elapsed_seconds:.0f}s",
            title="flight-searcher",
            border_style="cyan",
        )
    )

    if not candidates:
        console.print("[bold red]No itineraries matched the constraints.[/]")
        _render_diagnostics(console, result, config)
        return

    # The Fly and Src columns need another ~19 columns on top of the 168
    # baseline. Below that, drop them -- the CSV and HTML carry them anyway.
    roomy = width >= 190

    table = Table(
        show_lines=False,
        header_style="bold cyan",
        row_styles=["", "dim"],
        pad_edge=False,
        expand=False,
    )
    table.add_column("#", justify="right", width=3)
    table.add_column("Score", justify="right", width=5)
    table.add_column("Depart", width=10)
    table.add_column("Return", width=10)
    table.add_column("Route", width=15, overflow="fold")
    table.add_column("Airline", width=8)
    table.add_column("Aircraft", width=24, overflow="fold")
    table.add_column("Stp", justify="right", width=3)
    if roomy:
        table.add_column("Fly", justify="right", width=5)
    table.add_column("Train", width=13)
    table.add_column("Total", justify="right", width=6)
    table.add_column(cost_header, justify="right", width=14 if currency == "JPY" else 6)
    if roomy:
        table.add_column("Src", width=8)
    table.add_column("Notes", overflow="fold", min_width=24)

    for rank, cand in enumerate(candidates, start=1):
        flagged = cand.total_hours > config.flag_total_hours
        total_style = "bold yellow" if flagged else "green"

        notes: list[str] = []
        if cand.llm_verdict:
            notes.append(cand.llm_verdict)
        if cand.llm_warning:
            notes.append(f"[yellow]! {cand.llm_warning}[/yellow]")
        for flag in cand.flags:
            colour = "yellow" if flag.startswith("LONG") else "dim"
            notes.append(f"[{colour}]{flag}[/{colour}]")

        row = [
            str(rank),
            f"{cand.score:.3f}",
            cand.itinerary.depart_date.isoformat(),
            cand.itinerary.return_date.isoformat(),
            cand.itinerary.outbound.route(),
            _airlines_short(cand),
            cand.aircraft_summary(),
            str(cand.itinerary.outbound.stops),
        ]
        if roomy:
            row.append(f"{cand.itinerary.flight_hours:.1f}")
        row += [
            cand.train.short_label(),
            f"[{total_style}]{cand.total_hours:.1f}h[/{total_style}]",
            _short_price_text(cand.total_cost, rate, currency),
        ]
        if roomy:
            row.append("/".join(s[:3] for s in cand.sources))
        row.append("\n".join(notes) if notes else "")
        table.add_row(*row)

    console.print(table)
    if len(result.candidates) > len(candidates):
        console.print(
            f"[dim]Showing {len(candidates)} of {len(result.candidates)} "
            f"ranked options (max {max_per_route} per airline+route; "
            f"the CSV and HTML reports contain all of them).[/dim]"
        )

    best = candidates[0]
    console.print()
    console.print(
        Panel(
            f"[bold green]{best.itinerary.depart_date} -> "
            f"{best.itinerary.return_date}[/bold green]  via "
            f"{best.itinerary.outbound.route()}\n"
            f"{_airlines_label(best)}\n"
            f"{best.aircraft_summary()}\n\n"
            f"Total [bold]{_price_text(best.total_cost, rate, currency)}[/bold] "
            f"(flight {_short_price_text(best.itinerary.price, rate, currency)} "
            f"+ train "
            f"{_short_price_text(best.train.typical_cost_eur, rate, currency)})   "
            f"Door to door [bold]{best.total_hours:.1f}h[/bold]   "
            f"Arrive Valencia {best.arrival_in_valencia:%a %d %b %H:%M}"
            + (f"\n\n{best.llm_verdict}" if best.llm_verdict else ""),
            title="Best option",
            border_style="green",
        )
    )

    _render_diagnostics(console, result, config)


def _render_diagnostics(  # noqa: ANN001
    console, result: RunResult, config: Config
) -> None:
    if result.filter_report:
        console.print(f"[dim]Filtering: {result.filter_report.summary()}[/dim]")
        seen = result.filter_report.excluded_carriers_seen
        if seen:
            console.print(
                f"[dim]Excluded carriers actually encountered: "
                f"{', '.join(sorted(seen))}[/dim]"
            )
    if result.aircraft_enriched:
        console.print(
            f"[dim]Aircraft data backfilled onto "
            f"{result.aircraft_enriched} scraped itineraries via Amadeus[/dim]"
        )
    if result.llm_message:
        style = "dim" if result.llm_ok else "yellow"
        console.print(f"[{style}]LLM: {result.llm_message}[/{style}]")

    for warning in config.warnings + result.warnings:
        console.print(f"[yellow]! {warning}[/yellow]")

    for provider, errors in result.provider_errors.items():
        console.print(
            f"[red]{provider}: {len(errors)} request(s) failed[/red]"
        )
        for error in errors[:3]:
            console.print(f"  [dim]{error}[/dim]")
        if len(errors) > 3:
            console.print(f"  [dim]... and {len(errors) - 3} more[/dim]")


def _render_plain(result: RunResult, config: Config) -> None:
    """Fallback when `rich` is not installed."""
    print(f"\n{config.origin} -> Valencia  ({len(result.candidates)} ranked)\n")
    currency = _display_currency(config)
    rate = _eur_jpy_rate(config) if currency == "JPY" else 1.0
    for rank, cand in enumerate(
        result.candidates[: int(config.output.get("top_n", 20))], start=1
    ):
        print(
            f"{rank:>2}. {cand.score:.3f}  "
            f"{cand.itinerary.depart_date} -> {cand.itinerary.return_date}  "
            f"{cand.itinerary.outbound.route():<16} "
            f"{_airlines_short(cand):<10} "
            f"{cand.aircraft_summary():<28} "
            f"{cand.total_hours:>5.1f}h  {_price_text(cand.total_cost, rate, currency)}"
        )
        for flag in cand.flags:
            print(f"      ! {flag}")


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------


def write_csv(result: RunResult, config: Config) -> Path:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = config.output_dir / f"flights-{stamp}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        for rank, cand in enumerate(result.candidates, start=1):
            writer.writerow(to_row(cand, rank))
    return path


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

_HTML_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{
    --bg: #ffffff; --fg: #1a1a1a; --muted: #666; --line: #e2e2e2;
    --head: #f5f7fa; --accent: #0b6b5e; --warn: #a8620a; --bad: #b3261e;
    --chip: #eef2f6;
  }}
  @media (prefers-color-scheme: dark) {{
    :root {{
      --bg: #14161a; --fg: #e8e8e8; --muted: #9aa0a6; --line: #2b2f36;
      --head: #1c1f25; --accent: #4ecdc4; --warn: #e0a458; --bad: #ff6b6b;
      --chip: #232830;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 2rem 1.25rem; background: var(--bg); color: var(--fg);
    font: 15px/1.55 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
          Helvetica, Arial, sans-serif;
  }}
  .wrap {{ max-width: 1600px; margin: 0 auto; }}
  h1 {{ font-size: 1.5rem; margin: 0 0 .35rem; }}
  .sub {{ color: var(--muted); margin-bottom: 1.5rem; font-size: .9rem; }}
  .best {{
    border: 1px solid var(--accent); border-left-width: 4px;
    border-radius: 8px; padding: 1rem 1.15rem; margin-bottom: 1.75rem;
    background: var(--chip);
  }}
  .best h2 {{ margin: 0 0 .4rem; font-size: 1.05rem; color: var(--accent); }}
  .best .big {{ font-size: 1.2rem; font-weight: 600; }}
  .scroll {{ overflow-x: auto; border: 1px solid var(--line); border-radius: 8px; }}
  table {{ border-collapse: collapse; width: 100%; min-width: 1100px; }}
  th, td {{
    padding: .55rem .7rem; text-align: left; border-bottom: 1px solid var(--line);
    vertical-align: top; font-size: .86rem;
  }}
  th {{
    background: var(--head); position: sticky; top: 0; font-weight: 600;
    white-space: nowrap;
  }}
  td.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  tr:hover td {{ background: var(--chip); }}
  .rank {{ font-weight: 700; color: var(--accent); }}
  .flag {{ color: var(--warn); font-size: .8rem; display: block; }}
  .flag.long {{ color: var(--bad); font-weight: 600; }}
  .verdict {{ font-size: .82rem; }}
  .warn {{ color: var(--warn); font-size: .8rem; display: block; }}
  .chip {{
    display: inline-block; background: var(--chip); border-radius: 4px;
    padding: .05rem .4rem; font-size: .75rem; color: var(--muted);
  }}
  footer {{ margin-top: 2rem; color: var(--muted); font-size: .82rem; }}
  footer ul {{ padding-left: 1.1rem; }}
</style>
<style>{extra_css}</style>
</head>
<body>
<div class="wrap">
<h1>{title}</h1>
<div class="sub">{subtitle}</div>
{best_block}
{toolbar}
<div class="scroll">
<table id="results">
<thead><tr>{header}</tr></thead>
<tbody>
{rows}
</tbody>
</table>
</div>
<footer>{footer}</footer>
</div>
<script>{script}</script>
</body>
</html>
"""


_BOOKMARK_CSS = """
  .toolbar { display:flex; align-items:center; gap:.6rem; flex-wrap:wrap;
             margin-bottom:1rem; }
  .toolbar button { font:inherit; cursor:pointer; border:1px solid var(--line);
    background:var(--chip); color:var(--fg); border-radius:6px; padding:.4rem .7rem;
    display:inline-flex; align-items:center; gap:.4rem; }
  .toolbar button:hover { border-color:var(--accent); color:var(--accent); }
  .toolbar button.active { background:var(--accent); color:#fff;
    border-color:var(--accent); }
  .toolbar .bm-count { background:rgba(0,0,0,.12); border-radius:10px;
    padding:.02rem .45rem; font-size:.78rem; min-width:1.4em; text-align:center; }
  .toolbar button.active .bm-count { background:rgba(255,255,255,.25); }
  .toolbar .bm-clear { color:var(--muted); }
  .toolbar .toolbar-hint { color:var(--muted); font-size:.8rem; margin-left:.3rem; }
  td.bm { width:1.5rem; text-align:center; }
  .bm-btn { background:none; border:none; cursor:pointer; padding:.15rem;
    line-height:0; color:var(--muted); border-radius:4px; }
  .bm-btn svg { width:18px; height:18px; fill:none; stroke:currentColor;
    stroke-width:2; stroke-linejoin:round; transition:color .12s, fill .12s; }
  .bm-btn:hover { color:var(--accent); }
  .bm-btn.saved { color:var(--accent); }
  .bm-btn.saved svg { fill:var(--accent); }
  body.bm-only tr:not(.saved) { display:none; }
"""

_BOOKMARK_JS = """
(function () {
  var STORE = "flight_searcher_bookmarks";
  var saved = {};
  try { saved = JSON.parse(localStorage.getItem(STORE) || "{}") || {}; }
  catch (e) { saved = {}; }

  function saveStore() {
    try { localStorage.setItem(STORE, JSON.stringify(saved)); } catch (e) {}
  }

  var rows = document.querySelectorAll("#results tbody tr");
  rows.forEach(function (tr) {
    var key = tr.getAttribute("data-key");
    var btn = tr.querySelector(".bm-btn");
    if (!btn) return;
    function sync() {
      var on = !!saved[key];
      btn.classList.toggle("saved", on);
      tr.classList.toggle("saved", on);
    }
    sync();
    btn.addEventListener("click", function (e) {
      e.stopPropagation();
      if (saved[key]) { delete saved[key]; } else { saved[key] = 1; }
      saveStore();
      sync();
      updateCount();
    });
  });

  var filterBtn = document.getElementById("bm-filter");
  var clearBtn = document.getElementById("bm-clear");
  function count() { return Object.keys(saved).length; }
  function updateCount() {
    var c = document.getElementById("bm-count");
    if (c) c.textContent = String(count());
    var any = count() > 0;
    if (filterBtn) filterBtn.disabled = !any;
  }
  updateCount();

  if (filterBtn) {
    filterBtn.addEventListener("click", function () {
      var on = document.body.classList.toggle("bm-only");
      filterBtn.classList.toggle("active", on);
      filterBtn.querySelector("span").textContent = on
        ? "Showing saved only" : "Show only saved";
    });
  }
  if (clearBtn) {
    clearBtn.addEventListener("click", function () {
      saved = {};
      saveStore();
      document.querySelectorAll("#results tbody tr").forEach(function (tr) {
        tr.classList.remove("saved");
        var b = tr.querySelector(".bm-btn"); if (b) b.classList.remove("saved");
      });
      if (document.body.classList.contains("bm-only")) {
        document.body.classList.remove("bm-only");
        filterBtn.classList.remove("active");
        filterBtn.querySelector("span").textContent = "Show only saved";
      }
      updateCount();
    });
  }
})();
"""


def write_html(result: RunResult, config: Config) -> Path:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = config.output_dir / f"flights-{stamp}.html"

    esc = html.escape
    currency = _display_currency(config)
    rate = _eur_jpy_rate(config) if currency == "JPY" else 1.0
    cost_header = "Cost" if currency == "JPY" else "Cost (EUR)"

    headers = [
        "", "#", "Score", "Depart", "Return", "Route", "Airline", "Aircraft",
        "Stops", "Fly", "Train", "Total", cost_header, "Arrive Valencia",
        "Sources", "Notes",
    ]
    header_html = "".join(f"<th>{esc(h)}</th>" for h in headers)

    rows: list[str] = []
    for rank, cand in enumerate(result.candidates, start=1):
        notes: list[str] = []
        if cand.llm_verdict:
            notes.append(f'<span class="verdict">{esc(cand.llm_verdict)}</span>')
        if cand.llm_warning:
            notes.append(f'<span class="warn">! {esc(cand.llm_warning)}</span>')
        for flag in cand.flags:
            css = "flag long" if flag.startswith("LONG") else "flag"
            notes.append(f'<span class="{css}">{esc(flag)}</span>')

        route = esc(cand.itinerary.outbound.route())
        if cand.itinerary.deep_link:
            route = (
                f'<a href="{esc(cand.itinerary.deep_link)}" '
                f'target="_blank" rel="noopener">{route}</a>'
            )

        # Stable per-row key for bookmark persistence: route + dates +
        # airlines + price. Survives re-runs so a saved flight stays saved.
        key = "|".join([
            cand.itinerary.outbound.route(),
            cand.itinerary.depart_date.isoformat(),
            cand.itinerary.return_date.isoformat(),
            "/".join(sorted(c for c in cand.itinerary.carriers if c)),
            f"{cand.total_cost:.2f}",
        ])

        rows.append(
            f'<tr data-key="{esc(key)}">'
            f'<td class="bm"><button class="bm-btn" title="Save this flight" '
            f'aria-label="Save this flight"><svg viewBox="0 0 24 24" '
            f'aria-hidden="true" focusable="false"><path d="M6 2h12a1 1 0 0 1 '
            f'1 1v18l-7-4-7 4V3a1 1 0 0 1 1-1z"/></svg></button></td>'
            f'<td class="rank">{rank}</td>'
            f'<td class="num">{cand.score:.3f}</td>'
            f"<td>{cand.itinerary.depart_date}</td>"
            f"<td>{cand.itinerary.return_date}</td>"
            f"<td>{route}</td>"
            f"<td>{esc(_airlines_label(cand))}</td>"
            f"<td>{esc(cand.aircraft_summary())}</td>"
            f'<td class="num">{cand.itinerary.outbound.stops}</td>'
            f'<td class="num">{cand.itinerary.flight_hours:.1f}h</td>'
            f"<td>{esc(cand.train.short_label())}</td>"
            f'<td class="num">{cand.total_hours:.1f}h</td>'
            f'<td class="num">{esc(_price_text(cand.total_cost, rate, currency))}</td>'
            f"<td>{cand.arrival_in_valencia:%d %b %H:%M}</td>"
            f'<td><span class="chip">{esc("/".join(cand.sources))}</span></td>'
            f"<td>{''.join(notes)}</td>"
            "</tr>"
        )

    best_block = ""
    if result.candidates:
        best = result.candidates[0]
        best_block = (
            '<div class="best">'
            "<h2>Best option</h2>"
            f'<div class="big">{best.itinerary.depart_date} &rarr; '
            f"{best.itinerary.return_date} &middot; "
            f"{esc(best.itinerary.outbound.route())}</div>"
            f"<div>{esc(_airlines_label(best))} &middot; "
            f"{esc(best.aircraft_summary())}</div>"
            f"<div>Total <strong>"
            f"{esc(_price_text(best.total_cost, rate, currency))}</strong> "
            f"(flight {esc(_short_price_text(best.itinerary.price, rate, currency))} "
            f"+ train "
            f"{esc(_short_price_text(best.train.typical_cost_eur, rate, currency))}) "
            f"&middot; door to door <strong>{best.total_hours:.1f}h</strong> "
            f"&middot; arrive Valencia "
            f"{best.arrival_in_valencia:%a %d %b %H:%M}</div>"
            + (f"<div>{esc(best.llm_verdict)}</div>" if best.llm_verdict else "")
            + "</div>"
        )

    # Toolbar + CSS + JS for the bookmark feature. Built as plain Python
    # strings (normal braces) and injected via placeholders, so the braces
    # are not interpreted by str.format.
    toolbar = (
        '<div class="toolbar">'
        '<button id="bm-filter" class="bm-filter" type="button">'
        '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 2h12a1 1 0 0 1 '
        '1 1v18l-7-4-7 4V3a1 1 0 0 1 1-1z"/></svg>'
        '<span>Show only saved</span>'
        '<span class="bm-count" id="bm-count">0</span>'
        '</button>'
        '<button id="bm-clear" class="bm-clear" type="button">Clear all</button>'
        '<span class="toolbar-hint">Click a row&rsquo;s bookmark icon to save it. '
        'Saved flights persist in this browser.</span>'
        '</div>'
    )
    extra_css = _BOOKMARK_CSS
    script = _BOOKMARK_JS

    notes_list = [
        f"{result.pairs_considered} date pairs considered, "
        f"{result.pairs_deep_searched} deep-searched.",
        f"{result.raw_itineraries} raw itineraries reduced to "
        f"{len(result.candidates)} distinct ranked options.",
        f"Sources used: {', '.join(sorted(result.sources_used)) or 'none'}.",
        f"Run took {result.elapsed_seconds:.0f}s.",
    ]
    if result.filter_report:
        notes_list.append(esc(result.filter_report.summary()))
    if result.llm_message:
        notes_list.append(esc(result.llm_message))
    for warning in config.warnings + result.warnings:
        notes_list.append(f"Warning: {esc(warning)}")

    footer = "<ul>" + "".join(f"<li>{note}</li>" for note in notes_list) + "</ul>"

    path.write_text(
        _HTML_TEMPLATE.format(
            title=f"{esc(config.origin)} to Valencia - ranked flight options",
            subtitle=(
                f"Generated {datetime.now():%Y-%m-%d %H:%M} &middot; "
                f"departures {config.depart_from} to {config.depart_to} "
                f"&middot; returns {config.return_from} to {config.return_to}"
            ),
            best_block=best_block,
            toolbar=toolbar,
            extra_css=extra_css,
            header=header_html,
            rows="\n".join(rows),
            footer=footer,
            script=script,
        ),
        encoding="utf-8",
    )
    return path


def emit(result: RunResult, config: Config) -> dict[str, Path]:
    """Write every configured output format. Returns {format: path}."""
    written: dict[str, Path] = {}
    formats = [f.lower() for f in config.output.get("formats", ["terminal"])]
    if "terminal" in formats:
        render_terminal(result, config)
    if "csv" in formats:
        written["csv"] = write_csv(result, config)
    if "html" in formats:
        written["html"] = write_html(result, config)
    return written
