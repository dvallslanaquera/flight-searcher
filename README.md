<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/header-dark.svg">
  <img src="assets/header-light.svg" alt="Flight Searcher — Tokyo to Valencia" width="720">
</picture>

[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/tests-143%20passing-2EA043?style=flat-square&logo=pytest&logoColor=white)](#check-it-works)
[![Lint](https://img.shields.io/badge/lint-flake8%20clean-4B8BBE?style=flat-square)](setup.cfg)
[![Playwright](https://img.shields.io/badge/Playwright-Chromium-2EAD33?style=flat-square&logo=playwright&logoColor=white)](https://playwright.dev/)
[![LLM](https://img.shields.io/badge/LLM-GLM--5.2%20via%20Ollama-0A63AC?style=flat-square&logo=ollama&logoColor=white)](https://ollama.com/library/glm-5.2)
[![Sources](https://img.shields.io/badge/sources-Momondo%20%2B%20Skyscanner-06214E?style=flat-square)](#how-the-ranking-works)

Finds the best Tokyo → Valencia round trip across a range of departure and
return dates, ranked by what actually matters: total cost including the train
from Madrid or Barcelona, total door-to-door time, airline reliability and
aircraft type.

```
  # │ Score │ Depart     │ Return     │ Route       │ Airline │ Aircraft                 │ Stp │ Train         │  Total │     Cost │ Notes
  1 │ 0.740 │ 2026-09-10 │ 2026-10-05 │ NRT-IST-VLC │ TK      │ Boeing 777-300ER (2004+) │   1 │ none          │  19.9h │ ¥142,616 │
  2 │ 0.733 │ 2026-09-10 │ 2026-10-05 │ NRT-HEL-VLC │ AY      │ Airbus A350-900 (2015+)  │   1 │ none          │  18.1h │ ¥179,901 │
 13 │ 0.664 │ 2026-09-10 │ 2026-10-05 │ NRT-HEL-MAD │ AY      │ Airbus A350-900 (2015+)  │   1 │ 3h15m, EUR 38 │  19.7h │ ¥186,993 │ Red-eye arrival at 05:12
```

---

## What it does

- Searches **every valid departure × return date pair** in your ranges.
- Considers **Valencia, Madrid and Barcelona** as arrival airports, and costs
  the onward train (time *and* ticket) so a cheap Madrid fare is compared
  honestly against a direct Valencia one.
- **Excludes mainland Chinese carriers** — including codeshares that are sold
  by someone else but operated by an excluded airline.
- **Hard limit of 25 hours** door-to-door; anything over **21 hours** is kept
  but flagged and penalised.
- Cross-checks **Momondo and Skyscanner** against each other and penalises
  anything only one of them has seen.
- Reports the **aircraft type** on every option, weighted by sector length.
- Ranks with a transparent weighted score, then has **GLM-5.2** review the top
  candidates and explain the trade-offs.

---

## Setup

```bash
pip install -r requirements.txt
python -m playwright install chromium     # needed for the scrapers
cp .env.example .env                      # then fill in the key
```

### Keys

| Key | Needed for | Where |
|---|---|---|
| `OLLAMA_API_KEY` | GLM-5.2 commentary | <https://ollama.com/settings/keys> |
| `AMADEUS_CLIENT_ID` / `AMADEUS_CLIENT_SECRET` | aircraft data + fallback | Requires Amadeus Enterprise access — **see the note below** |

Only the Ollama key is obtainable today. Amadeus is **disabled by default** in
`config.yaml`; see [The aircraft-data gap](#the-aircraft-data-gap).

### Check it works

```bash
python tools/check_setup.py        # verifies packages, Chromium and your keys
                                   # with a real call to each service
python tools/demo.py               # full pipeline on synthetic data, no keys
python -m flightsearch --dry-run   # validate config, print the date matrix
python -m pytest                   # 143 tests
```

`check_setup.py` is the one to run after editing `.env` — it makes a real
request to Ollama, so a typo'd key surfaces immediately instead of halfway
through a long run.

---

## Usage

```bash
python -m flightsearch                       # normal run
python -m flightsearch --exhaustive          # search every date pair
python -m flightsearch --no-llm --top 10     # scores only
python -m flightsearch --explain 1           # why did #1 rank there?
python -m flightsearch --headed              # watch the browser (debug blocks)
python -m flightsearch --depart-from 2026-11-01 --depart-to 2026-11-10
```

Results land in `results/` as CSV and a self-contained HTML page, plus the
terminal table. Everything else is configured in **`config.yaml`**, which is
heavily commented — it is the file you will actually edit.

---

## How the ranking works

Six sub-scores, each 0–1, combined with the weights in `config.yaml`:

| Component | Default weight | What it measures |
|---|---|---|
| `price` | 0.32 | **Airfare + train ticket**, normalised across the result set |
| `duration` | 0.28 | **Flight + train time**, door to door |
| `airline` | 0.15 | Reliability of the *weakest* carrier on the trip |
| `aircraft` | 0.13 | Type modernity, weighted by sector length |
| `layover` | 0.09 | Stop count and connection quality |
| `arrival` | 0.03 | Landing at a civilised hour |

Then multiplicative penalties: over 21 hours, red-eye arrival, self-transfer,
landing too late for the last train, single-source pricing, and sources
disagreeing on price by more than 15%.

`--explain N` prints the full breakdown for any row.

**The LLM never changes the order.** It reads the top candidates with full
context and writes the "why this one" and "what could go wrong" columns. That
split is deliberate: the ranking stays auditable, and a model outage costs you
commentary, not results.

---

## The train legs

Valencia is the destination; Madrid and Barcelona are only worth it if the
saving beats the train. Defaults in `config.yaml`, broken into components so
you can tune them:

| From | Airport → station | Buffer | Ride | → City | **Total** | Typical fare |
|---|---|---|---|---|---|---|
| **MAD** | 30 min | 35 min | 1h55 | 15 min | **3h15** | €38 |
| **BCN** | 35 min | 30 min | 3h10 | 10 min | **4h25** | €35 |
| **VLC** | — | — | — | 20 min | **0h20** | €0 |

Madrid is on a true high-speed line (AVE/Avlo/Iryo, ~15 services a day).
Barcelona is the Mediterranean corridor — slower, fewer trains, so a late
arrival is more likely to cost you a hotel night. Landing after `21:00` local
triggers a "misses last train" penalty that accounts for the transfer time,
not just the landing time.

---

## Airline filtering

`mainland_china` is excluded by default — 33 carriers, listed in
`flightsearch/reference/airlines.py`. Two things worth knowing:

- **China Airlines (CI) is Taiwanese**, not Chinese, despite the name. So is
  EVA Air (BR). Neither is excluded. Add their codes to `exclude_codes` if you
  want them out.
- **Hong Kong and Macau carriers** (Cathay Pacific, HK Express, Air Macau…)
  are a **separate opt-in group**. Add `hong_kong_macau` to `exclude_groups`
  to drop them too.

Codeshares are handled: a flight marketed by ANA but *operated* by China
Eastern is excluded, because `check_operating_carrier` defaults to true.

---

## Two-phase search

Searching every date pair × 3 destinations × every source naively is hundreds
of page loads and several hours. Instead:

1. **Narrow** — price every date pair using the fastest available source.
2. **Deepen** — run the full multi-source search, browsers included, on the
   best `deep_scan_pairs` (default 15).

Phase 1 wants a fast HTTP source. With Amadeus disabled there isn't one, so it
falls back to an evenly spaced sample of the date matrix and says so in the run
warnings. `--exhaustive` skips the narrowing entirely: complete, slow, and far
more likely to get the scrapers blocked.

---

## The aircraft-data gap

Worth understanding before you trust the aircraft column.

**Neither Momondo nor Skyscanner reports the aircraft type.** Their result
cards simply do not carry it. The app was built to fill that gap from the
Amadeus API — matching scraped results on route + dates + carriers + duration
and backfilling the equipment code.

**Amadeus is currently disabled** in `config.yaml`, because the Self-Service
portal that issued free credentials was decommissioned on 2026-07-17. The
provider code is intact and re-enabling it is a one-line config change if you
get Enterprise access. Until then:

- The **Aircraft column mostly reads "Unknown"**, and rows are flagged
  `Aircraft type not reported by any source`.
- The `aircraft` sub-score falls back to a neutral 0.5, so it stops
  differentiating between options rather than guessing.
- There is **no fallback** when a scraper gets blocked.
- Phase 1 narrowing degrades to a sample (above).

Everything else — pricing, durations, the train maths, airline filtering,
cross-checking Momondo against Skyscanner — works unchanged.

**Both sites run commercial bot detection.** The scrapers use a real browser
engine, plausible headers and jittered pacing, which is enough for low-volume
personal use most of the time — but you *will* hit a challenge page eventually.
When that happens the run reports it and continues on the remaining source
rather than failing.

If a scraper stops returning results, its selectors have probably rotated.
Every run dumps the site's own intercepted JSON to `.cache/captures/`; the
selectors live in one clearly-marked `SELECTORS` block at the top of
`flightsearch/providers/momondo.py` and `skyscanner.py`.

---

## Layout

```
config.yaml               everything tunable, heavily commented
flightsearch/
  cli.py                  argument parsing
  pipeline.py             two-phase orchestration, caching
  models.py               Segment / Journey / Itinerary / Candidate
  dates.py                date-pair generation
  reconcile.py            filtering, cross-source merging, aircraft enrichment
  scoring.py              the six sub-scores and penalties
  llm.py                  GLM-5.2 via Ollama Cloud
  report.py               terminal / CSV / HTML
  providers/
    momondo.py            Playwright scraper
    skyscanner.py         Playwright scraper
    amadeus.py            REST API (disabled by default)
    browser.py            shared Playwright session
  reference/
    aircraft.py           IATA equipment codes → model, year, comfort
    airlines.py           names, nationality groups, reliability tiers
    trains.py             onward rail legs
tools/
  check_setup.py          verify install and credentials
  demo.py                 full run on synthetic data, no keys
  make_header.py          regenerate the README banner from logo/
assets/                   generated banner + cut-out mascot
tests/                    143 tests, no network
```

---

## Caveats

- **Prices are indicative.** Scraped fares can drift from what you are actually
  charged at booking. Always confirm on the airline's own site.
- **JPY figures are converted, not quoted.** `output.display_currency` converts
  from EUR at a live rate (pinned via `output.eur_to_jpy` if you want
  reproducible numbers). Your card issuer's rate will differ.
- **Aircraft type is the *type*, not the airframe.** `Boeing 787-9 (2014+)` is
  when the model entered service, not the age of the specific jet you will be
  on — no public search API exposes that. It is a proxy for cabin generation.
- **Reliability tiers are a judgement call**, not a measurement. They live in
  `airlines.py` precisely so you can disagree and edit them.
- **Schedules change.** A ranking computed today can be invalidated by an
  equipment swap or a retimed flight tomorrow.
- **The badges are static.** There is no CI in this repo; they describe the
  state at the last local run, not a live build.

---

<sub>Mascot artwork in `logo/`. Regenerate the banner after changing it with
`python tools/make_header.py`.</sub>
