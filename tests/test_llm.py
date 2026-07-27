"""LLM response parsing and payload construction.

No network calls -- these cover the parts that break when a model returns
something slightly off-spec, which is the common failure mode.
"""

from __future__ import annotations

import json

import pytest
from conftest import make_itinerary

from flightsearch.llm import (
    LLMUnavailable,
    build_user_prompt,
    candidate_payload,
    disagreements,
    extract_json_array,
)
from flightsearch.reconcile import annotate_flags, filter_itineraries
from flightsearch.scoring import score_candidates

VALID = '[{"id": 0, "rank": 1, "verdict": "Fast and cheap", "warning": ""}]'


class TestJSONExtraction:
    def test_bare_array(self):
        assert extract_json_array(VALID)[0]["rank"] == 1

    def test_markdown_fenced(self):
        assert extract_json_array(f"```json\n{VALID}\n```")[0]["id"] == 0

    def test_unlabelled_fence(self):
        assert extract_json_array(f"```\n{VALID}\n```")[0]["id"] == 0

    def test_prose_wrapped(self):
        text = f"Here is my ranking:\n\n{VALID}\n\nHope that helps."
        assert len(extract_json_array(text)) == 1

    def test_reasoning_block_is_stripped(self):
        text = f"<think>Let me weigh these up...</think>\n{VALID}"
        assert extract_json_array(text)[0]["verdict"] == "Fast and cheap"

    def test_object_wrapping_an_array(self):
        text = json.dumps({"rankings": json.loads(VALID)})
        assert extract_json_array(text)[0]["id"] == 0

    def test_nested_arrays_survive(self):
        text = '[{"id": 0, "rank": 1, "tags": ["a", "b"], "verdict": "x"}]'
        assert extract_json_array(text)[0]["tags"] == ["a", "b"]

    def test_no_array_raises(self):
        with pytest.raises(LLMUnavailable, match="No JSON array"):
            extract_json_array("I cannot help with that.")

    def test_malformed_json_raises(self):
        with pytest.raises(LLMUnavailable):
            extract_json_array('[{"id": 0, "rank":]')

    def test_unterminated_array_raises(self):
        with pytest.raises(LLMUnavailable, match="Unterminated"):
            extract_json_array('[{"id": 0, "rank": 1}')


class TestPayload:
    def _candidates(self, config):
        itins = [
            make_itinerary(destination="MAD", price=850),
            make_itinerary(destination="VLC", price=950, depart_hour=11),
        ]
        kept, _ = filter_itineraries(itins, config)
        annotate_flags(kept, config)
        return score_candidates(kept, config)

    def test_totals_already_include_the_train(self, config):
        cands = self._candidates(config)
        madrid = next(
            c for c in cands if c.itinerary.arrival_airport == "MAD"
        )
        payload = candidate_payload(madrid, 0)
        assert payload["total_cost_eur"] == pytest.approx(
            payload["airfare_eur"] + payload["train_cost_eur"]
        )
        assert payload["total_hours_door_to_door"] == pytest.approx(
            payload["flight_hours"] + payload["train_hours"], abs=0.02
        )

    def test_payload_is_json_serialisable(self, config):
        cands = self._candidates(config)
        payload = [candidate_payload(c, i) for i, c in enumerate(cands)]
        json.dumps(payload)  # must not raise

    def test_aircraft_detail_reaches_the_model(self, config):
        payload = candidate_payload(self._candidates(config)[0], 0)
        assert payload["aircraft"]
        assert "model" in payload["aircraft"][0]
        assert "type_introduced" in payload["aircraft"][0]

    def test_airline_reliability_reaches_the_model(self, config):
        payload = candidate_payload(self._candidates(config)[0], 0)
        assert payload["airlines"]
        assert "reliability_tier" in payload["airlines"][0]

    def test_prompt_mentions_the_candidate_count(self, config):
        prompt = build_user_prompt(self._candidates(config))
        assert "Rank these 2 candidate itineraries" in prompt


class TestOllamaRequest:
    """Lock the wire format for Ollama Cloud without making a network call."""

    def _config(self, config):
        import copy

        cfg = copy.deepcopy(config)
        cfg.ollama_api_key = "test-key-123"
        cfg.ollama_base_url = "https://ollama.com"
        cfg.ollama_model = "glm-5.2:cloud"
        cfg.llm = dict(cfg.llm)
        return cfg

    def _capture(self, monkeypatch, status=200, payload=None):
        import httpx

        captured = {}

        class FakeResponse:
            status_code = status
            text = "error body"

            def json(self):
                return payload or {
                    "choices": [{"message": {"content": VALID}}]
                }

        def fake_post(url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return FakeResponse()

        monkeypatch.setattr(httpx, "post", fake_post)
        return captured

    def test_endpoint_and_auth_header(self, config, monkeypatch):
        from flightsearch.llm import call_ollama

        captured = self._capture(monkeypatch)
        call_ollama(self._config(config), "rank these")

        assert captured["url"] == "https://ollama.com/v1/chat/completions"
        assert captured["headers"]["Authorization"] == "Bearer test-key-123"
        assert captured["headers"]["Content-Type"] == "application/json"

    def test_request_body(self, config, monkeypatch):
        from flightsearch.llm import SYSTEM_PROMPT, call_ollama

        captured = self._capture(monkeypatch)
        call_ollama(self._config(config), "rank these")

        body = captured["json"]
        assert body["model"] == "glm-5.2:cloud"
        assert body["stream"] is False
        assert body["messages"][0]["role"] == "system"
        assert body["messages"][0]["content"] == SYSTEM_PROMPT
        assert body["messages"][1]["content"] == "rank these"

    def test_missing_key_is_a_clear_error(self, config, monkeypatch):
        from flightsearch.llm import LLMUnavailable, call_ollama

        cfg = self._config(config)
        cfg.ollama_api_key = None
        with pytest.raises(LLMUnavailable, match="OLLAMA_API_KEY"):
            call_ollama(cfg, "rank these")

    @pytest.mark.parametrize(
        "status,fragment",
        [(401, "rejected the API key"), (404, ":cloud"), (429, "rate limit")],
    )
    def test_http_errors_are_actionable(
        self, config, monkeypatch, status, fragment
    ):
        from flightsearch.llm import LLMUnavailable, call_ollama

        self._capture(monkeypatch, status=status)
        with pytest.raises(LLMUnavailable, match=fragment):
            call_ollama(self._config(config), "rank these")

    def test_review_fails_open(self, config, monkeypatch):
        """A model outage must not lose the deterministic results."""
        from flightsearch.llm import review

        cfg = self._config(config)
        cfg.llm["fail_open"] = True
        self._capture(monkeypatch, status=500)

        kept, _ = filter_itineraries([make_itinerary()], cfg)
        cands = score_candidates(kept, cfg)
        ok, message = review(cands, cfg)

        assert ok is False
        assert message
        assert cands  # candidates survive untouched

    def test_review_applies_verdicts(self, config, monkeypatch):
        from flightsearch.llm import review

        cfg = self._config(config)
        self._capture(monkeypatch)

        kept, _ = filter_itineraries([make_itinerary()], cfg)
        cands = score_candidates(kept, cfg)
        ok, _message = review(cands, cfg)

        assert ok is True
        assert cands[0].llm_rank == 1
        assert cands[0].llm_verdict == "Fast and cheap"


class TestDisagreements:
    def test_large_gap_is_reported(self, config):
        itins = [make_itinerary(price=p, depart_hour=8 + i)
                 for i, p in enumerate((800, 900, 1000, 1100, 1200))]
        kept, _ = filter_itineraries(itins, config)
        cands = score_candidates(kept, config)
        cands[0].llm_rank = 5   # model demoted the top-scored option
        cands[4].llm_rank = 1
        # Candidate is a mutable dataclass and so unhashable -- compare by
        # identity rather than building a dict keyed on it.
        flagged = disagreements(cands)
        flagged_ids = {id(cand) for cand, _delta in flagged}
        assert id(cands[0]) in flagged_ids
        assert id(cands[4]) in flagged_ids
        deltas = {id(cand): delta for cand, delta in flagged}
        assert deltas[id(cands[0])] == 4    # scored 1st, model ranked 5th
        assert deltas[id(cands[4])] == -4   # scored 5th, model ranked 1st

    def test_agreement_reports_nothing(self, config):
        itins = [make_itinerary(price=p, depart_hour=8 + i)
                 for i, p in enumerate((800, 900, 1000))]
        kept, _ = filter_itineraries(itins, config)
        cands = score_candidates(kept, config)
        for position, cand in enumerate(cands, start=1):
            cand.llm_rank = position
        assert disagreements(cands) == []

    def test_unreviewed_candidates_are_skipped(self, config):
        kept, _ = filter_itineraries([make_itinerary()], config)
        cands = score_candidates(kept, config)
        assert disagreements(cands) == []
