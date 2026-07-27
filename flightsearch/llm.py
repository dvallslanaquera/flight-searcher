"""LLM review pass -- GLM-5.2 via the Ollama Cloud API.

The deterministic scorer decides the ORDER. The model's job is narrower and
more useful: read the top candidates with full context (train legs, aircraft,
airline reliability, flags) and say, in a sentence each, why one is the pick
and what could go wrong with it. It may also propose a re-ordering, which is
recorded alongside the deterministic rank rather than replacing it -- so you
can see where the two disagree.

Endpoint: POST {base_url}/v1/chat/completions  (OpenAI-compatible)
Auth:     Authorization: Bearer $OLLAMA_API_KEY
Keys:     https://ollama.com/settings/keys
"""

from __future__ import annotations

import json
import logging
import re

import httpx

from .config import Config
from .models import Candidate
from .reference import aircraft as ac
from .reference.airlines import airline_name, reliability_tier

log = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are a meticulous travel analyst. You are given pre-scored flight \
itineraries from Tokyo to Spain for a traveller whose final destination is \
Valencia.

Key context you must reason with:
- Arriving at MAD or BCN means an onward train to Valencia. Its time and cost \
are ALREADY included in every total_cost_eur and total_hours_door_to_door \
figure you see. Do not add them again.
- A cheaper flight into Madrid or Barcelona is only better if the saving \
survives the train. Say so explicitly when it does not.
- Trips over 21 hours door-to-door are flagged as tiring. Over 25 hours they \
were already removed.
- The traveller prefers newer, safer aircraft and reliable airlines.
- Chinese mainland carriers were already filtered out. Do not suggest them.
- Itineraries confirmed by only one source have less certain pricing.

Return ONLY a JSON array. No prose, no markdown fences, no explanation \
outside the JSON. Each element:
{"id": <int, the candidate id given to you>,
 "rank": <int, 1 = your top pick>,
 "verdict": "<max 25 words: why this ranks here>",
 "warning": "<max 20 words: the main risk, or empty string if none>"}

Rank every candidate you are given, exactly once each."""


class LLMUnavailable(RuntimeError):
    """The model could not be reached or returned nothing usable."""


def _strip_reasoning(text: str) -> str:
    """Remove <think>...</think> blocks some reasoning models emit."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()


def extract_json_array(text: str) -> list[dict]:
    """Pull a JSON array out of a model response, tolerating chatter.

    Handles bare JSON, ```json fences, and prose wrapped around the array.
    """
    cleaned = _strip_reasoning(text)

    fenced = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.S)
    if fenced:
        cleaned = fenced.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, list):
            return parsed
        if isinstance(parsed, dict):
            for value in parsed.values():
                if isinstance(value, list):
                    return value
    except json.JSONDecodeError:
        pass

    # Last resort: slice from the first '[' to its matching ']'.
    start = cleaned.find("[")
    if start == -1:
        raise LLMUnavailable("No JSON array found in the model response")
    depth = 0
    for index in range(start, len(cleaned)):
        if cleaned[index] == "[":
            depth += 1
        elif cleaned[index] == "]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(cleaned[start : index + 1])
                except json.JSONDecodeError as exc:
                    raise LLMUnavailable(
                        f"Model returned malformed JSON: {exc}"
                    ) from exc
    raise LLMUnavailable("Unterminated JSON array in the model response")


def candidate_payload(candidate: Candidate, index: int) -> dict:
    """Flatten a candidate into the compact dict handed to the model."""
    itin = candidate.itinerary
    out = itin.outbound
    carriers = sorted(c for c in itin.carriers if c and c != "??")

    return {
        "id": index,
        "deterministic_rank": index + 1,
        "deterministic_score": round(candidate.score, 4),
        "depart_date": str(itin.depart_date),
        "return_date": str(itin.return_date),
        "route": out.route(),
        "arrival_airport": itin.arrival_airport,
        "stops": out.stops,
        "airfare_eur": round(itin.price, 2),
        "train_cost_eur": round(candidate.train.typical_cost_eur, 2),
        "total_cost_eur": round(candidate.total_cost, 2),
        "flight_hours": round(itin.flight_hours, 2),
        "train_hours": round(candidate.train.total_hours, 2),
        "total_hours_door_to_door": round(candidate.total_hours, 2),
        "train_leg": candidate.train.short_label(),
        "airlines": [
            {
                "code": code,
                "name": airline_name(code),
                "reliability_tier": reliability_tier(code),
            }
            for code in carriers
        ],
        "aircraft": [
            {
                "code": seg.aircraft_code,
                "model": ac.lookup(seg.aircraft_code).model,
                "type_introduced": ac.lookup(seg.aircraft_code).intro_year,
                "sector_hours": round(seg.duration_hours, 1),
            }
            for seg in out.segments
        ],
        "arrives_valencia": candidate.arrival_in_valencia.strftime(
            "%Y-%m-%d %H:%M"
        ),
        "confirmed_by": candidate.sources,
        "price_spread_pct": round(candidate.price_spread_pct, 1),
        "flags": candidate.flags,
    }


def build_user_prompt(candidates: list[Candidate]) -> str:
    payload = [candidate_payload(c, i) for i, c in enumerate(candidates)]
    return (
        f"Rank these {len(payload)} candidate itineraries.\n\n"
        f"{json.dumps(payload, indent=1, ensure_ascii=False)}"
    )


def call_ollama(config: Config, user_prompt: str) -> str:
    """POST to the Ollama Cloud chat-completions endpoint; return the text."""
    if not config.ollama_api_key:
        raise LLMUnavailable(
            "OLLAMA_API_KEY is not set. Create a key at "
            "https://ollama.com/settings/keys and add it to .env"
        )

    url = f"{config.ollama_base_url}/v1/chat/completions"
    body = {
        "model": config.ollama_model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": float(config.llm.get("temperature", 0.2)),
        "max_tokens": int(config.llm.get("max_tokens", 6000)),
        "stream": False,
    }
    timeout = float(config.llm.get("timeout_seconds", 240))

    try:
        response = httpx.post(
            url,
            json=body,
            headers={
                "Authorization": f"Bearer {config.ollama_api_key}",
                "Content-Type": "application/json",
            },
            timeout=timeout,
        )
    except httpx.TimeoutException as exc:
        raise LLMUnavailable(
            f"{config.ollama_model} did not respond within {timeout:.0f}s. "
            "Raise llm.timeout_seconds or lower llm.review_top_n."
        ) from exc
    except httpx.HTTPError as exc:
        raise LLMUnavailable(f"Could not reach Ollama Cloud: {exc}") from exc

    if response.status_code == 401:
        raise LLMUnavailable(
            "Ollama Cloud rejected the API key (401). Check OLLAMA_API_KEY."
        )
    if response.status_code == 404:
        raise LLMUnavailable(
            f"Model {config.ollama_model!r} not found (404). Confirm the tag "
            "at https://ollama.com/library/glm-5.2/tags -- cloud models need "
            "the ':cloud' suffix."
        )
    if response.status_code == 429:
        raise LLMUnavailable(
            "Ollama Cloud rate limit reached (429). Wait, or lower "
            "llm.review_top_n."
        )
    if response.status_code >= 400:
        raise LLMUnavailable(
            f"Ollama Cloud returned {response.status_code}: "
            f"{response.text[:300]}"
        )

    try:
        payload = response.json()
        return payload["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError) as exc:
        raise LLMUnavailable(
            f"Unexpected response shape from Ollama Cloud: {exc}"
        ) from exc


def review(candidates: list[Candidate], config: Config) -> tuple[bool, str]:
    """Annotate candidates in place with the model's rank and commentary.

    Returns (succeeded, message). When `llm.fail_open` is true a failure is
    reported but never raised -- you still get the deterministic table.
    """
    if not candidates:
        return False, "No candidates to review"

    top_n = int(config.llm.get("review_top_n", 12))
    subset = candidates[:top_n]

    try:
        raw = call_ollama(config, build_user_prompt(subset))
        entries = extract_json_array(raw)
    except LLMUnavailable as exc:
        if config.llm.get("fail_open", True):
            log.warning("LLM review skipped: %s", exc)
            return False, str(exc)
        raise

    applied = 0
    for entry in entries:
        try:
            index = int(entry["id"])
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= index < len(subset):
            continue
        cand = subset[index]
        rank = entry.get("rank")
        cand.llm_rank = int(rank) if isinstance(rank, (int, float)) else None
        cand.llm_verdict = str(entry.get("verdict", "")).strip()
        cand.llm_warning = str(entry.get("warning", "")).strip()
        applied += 1

    if applied == 0:
        message = "Model responded but no entries matched the candidate ids"
        if config.llm.get("fail_open", True):
            log.warning(message)
            return False, message
        raise LLMUnavailable(message)

    return True, f"{config.ollama_model} reviewed {applied} candidates"


def disagreements(candidates: list[Candidate]) -> list[tuple[Candidate, int]]:
    """Candidates where the model's rank differs from the score's by 3+.

    Worth surfacing: it usually means the model weighted a qualitative factor
    (a brutal layover, a marginal aircraft) that the numeric score flattens.
    """
    out: list[tuple[Candidate, int]] = []
    for position, cand in enumerate(candidates, start=1):
        if cand.llm_rank is None:
            continue
        delta = cand.llm_rank - position
        if abs(delta) >= 3:
            out.append((cand, delta))
    return out
