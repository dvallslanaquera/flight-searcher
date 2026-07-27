"""Verify the install and every credential, with a real call to each service.

    python tools/check_setup.py

Checks packages, the Chromium binary, and then actually exercises the Ollama
and Amadeus credentials rather than just checking the strings are non-empty --
a typo'd key looks fine until the middle of a long run.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

OK = "[ ok ]"
BAD = "[FAIL]"
WARN = "[warn]"

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    marker = OK if ok else BAD
    print(f"{marker} {name}")
    if detail:
        for line in detail.splitlines():
            print(f"       {line}")


def check_packages() -> None:
    import importlib.util

    missing = [
        m for m in ("playwright", "httpx", "yaml", "rich", "jinja2")
        if importlib.util.find_spec(m) is None
    ]
    if missing:
        record(
            "Python packages", False,
            f"missing: {', '.join(missing)}\n"
            "fix: pip install -r requirements.txt",
        )
    else:
        record("Python packages", True)


def check_chromium() -> None:
    try:
        from flightsearch.providers.browser import BrowserSession

        with BrowserSession(headless=True, timeout_seconds=25) as session:
            with session.page(capture_json=False) as (page, _):
                page.goto("https://example.com", wait_until="domcontentloaded")
                page.title()
        record("Playwright / Chromium", True, "launched and rendered a page")
    except Exception as exc:
        record(
            "Playwright / Chromium", False,
            f"{type(exc).__name__}: {str(exc)[:200]}\n"
            "fix: python -m playwright install chromium",
        )


def check_config():  # noqa: ANN201
    try:
        from flightsearch.config import load_config

        config = load_config(ROOT / "config.yaml")
        excluded = len(config.excluded_carriers)
        record("config.yaml", True, f"{excluded} carriers excluded")
        return config
    except Exception as exc:
        record("config.yaml", False, f"{type(exc).__name__}: {exc}")
        return None


def check_ollama(config) -> None:  # noqa: ANN001
    if not config.ollama_api_key:
        record(
            "Ollama Cloud (GLM-5.2)", False,
            "OLLAMA_API_KEY is empty in .env\n"
            "fix: create a key at https://ollama.com/settings/keys",
        )
        return

    import httpx

    try:
        response = httpx.post(
            f"{config.ollama_base_url}/v1/chat/completions",
            json={
                "model": config.ollama_model,
                "messages": [
                    {"role": "user", "content": "Reply with the single word: ready"}
                ],
                "max_tokens": 20,
                "stream": False,
            },
            headers={"Authorization": f"Bearer {config.ollama_api_key}"},
            timeout=90.0,
        )
    except httpx.HTTPError as exc:
        record("Ollama Cloud (GLM-5.2)", False, f"network error: {exc}")
        return

    if response.status_code == 401:
        record(
            "Ollama Cloud (GLM-5.2)", False,
            "401 - the key was rejected. Check for a stray space or a "
            "truncated paste in .env",
        )
    elif response.status_code == 404:
        record(
            "Ollama Cloud (GLM-5.2)", False,
            f"404 - model {config.ollama_model!r} not found.\n"
            "The ':cloud' suffix is required; verify the tag at\n"
            "https://ollama.com/library/glm-5.2/tags",
        )
    elif response.status_code == 429:
        record(
            "Ollama Cloud (GLM-5.2)", False,
            "429 - rate limited. The key works; you are over quota right now.",
        )
    elif response.status_code >= 400:
        record(
            "Ollama Cloud (GLM-5.2)", False,
            f"HTTP {response.status_code}: {response.text[:200]}",
        )
    else:
        try:
            reply = response.json()["choices"][0]["message"]["content"].strip()
        except (ValueError, KeyError, IndexError):
            reply = "(unexpected response shape)"
        record(
            "Ollama Cloud (GLM-5.2)", True,
            f"{config.ollama_model} replied: {reply[:60]!r}",
        )


def check_amadeus(config) -> None:  # noqa: ANN001
    if not config.has_amadeus():
        record(
            "Amadeus API", False,
            "AMADEUS_CLIENT_ID / AMADEUS_CLIENT_SECRET are empty in .env\n"
            "Without this the aircraft column stays mostly 'Unknown' and\n"
            "there is no fallback when a scraper is blocked.\n"
            "fix: free signup at https://developers.amadeus.com",
        )
        return

    import httpx

    base = (
        "https://test.api.amadeus.com"
        if config.amadeus_env == "test"
        else "https://api.amadeus.com"
    )
    try:
        response = httpx.post(
            f"{base}/v1/security/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": config.amadeus_client_id,
                "client_secret": config.amadeus_client_secret,
            },
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        record("Amadeus API", False, f"network error: {exc}")
        return

    if response.status_code == 401:
        record(
            "Amadeus API", False,
            "401 - credentials rejected.\n"
            f"Confirm the key belongs to the '{config.amadeus_env}' "
            "environment (AMADEUS_ENV in .env).",
        )
        return
    if response.status_code >= 400:
        record(
            "Amadeus API", False,
            f"HTTP {response.status_code}: {response.text[:200]}",
        )
        return

    token = response.json().get("access_token")
    detail = f"authenticated against {config.amadeus_env}"

    # A real search proves the app is actually enabled for Flight Offers,
    # which a token alone does not.
    try:
        probe = httpx.get(
            f"{base}/v2/shopping/flight-offers",
            params={
                "originLocationCode": "TYO",
                "destinationLocationCode": "MAD",
                "departureDate": str(config.depart_from),
                "returnDate": str(config.return_from),
                "adults": 1,
                "currencyCode": "EUR",
                "max": 3,
            },
            headers={"Authorization": f"Bearer {token}"},
            timeout=45.0,
        )
        if probe.status_code == 200:
            offers = probe.json().get("data", [])
            aircraft = None
            for offer in offers:
                for itinerary in offer.get("itineraries", []):
                    for seg in itinerary.get("segments", []):
                        aircraft = (seg.get("aircraft") or {}).get("code")
                        if aircraft:
                            break
                    if aircraft:
                        break
                if aircraft:
                    break
            detail += f"; test search returned {len(offers)} offers"
            if aircraft:
                from flightsearch.reference import aircraft as ac

                detail += f", aircraft data present ({ac.describe(aircraft)})"
            elif offers:
                detail += ", but no aircraft codes in the response"
        else:
            detail += (
                f"; test search returned HTTP {probe.status_code} "
                "- the app may not have Flight Offers Search enabled"
            )
    except httpx.HTTPError as exc:
        detail += f"; test search failed: {exc}"

    record("Amadeus API", True, detail)


def main() -> int:
    print("flight-searcher setup check\n")
    check_packages()
    check_chromium()
    config = check_config()
    if config is not None:
        check_ollama(config)
        check_amadeus(config)

    print()
    failed = [name for name, ok, _ in results if not ok]
    if not failed:
        print("Everything is ready. Run:  python -m flightsearch")
        return 0

    print(f"{len(failed)} item(s) need attention: {', '.join(failed)}")
    blocking = {"Python packages", "config.yaml"}
    if blocking & set(failed):
        print("Those are blocking -- the app will not run until they are fixed.")
        return 1
    print(
        "None of these are fatal. The app still runs with whatever is\n"
        "working, and tells you what it had to do without:\n"
        "  no Ollama  -> ranked table, no written commentary\n"
        "  no Amadeus -> aircraft mostly 'Unknown', no fallback if a\n"
        "                scraper is blocked, and the date scan degrades\n"
        "                to a sample instead of pricing every pair"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
