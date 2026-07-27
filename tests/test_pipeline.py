"""End-to-end pipeline run against a synthetic provider.

Exercises the whole path -- narrowing, deep search, filtering, merging,
enrichment, scoring, reporting -- without touching the network.
"""

from __future__ import annotations

import copy

import pytest
from conftest import make_itinerary

from flightsearch import pipeline as pipeline_module
from flightsearch.pipeline import Pipeline
from flightsearch.providers.base import ProviderError, SearchProvider
from flightsearch.report import write_csv, write_html


class FakeProvider(SearchProvider):
    """Deterministic stand-in. Prices vary by date so narrowing has work."""

    name = "amadeus"          # so the pipeline treats it as a fast provider
    provides_aircraft = True

    def __init__(self, config, fail=False):  # noqa: ANN001
        super().__init__(config)
        self.fail = fail
        self.calls = 0

    def search(self, request):  # noqa: ANN001
        self.calls += 1
        if self.fail:
            raise ProviderError("synthetic failure")
        # Later departures get cheaper, so narrowing has a real signal.
        offset = (request.pair.depart - self.config.depart_from).days
        base = 1300 - offset * 25
        return [
            make_itinerary(
                carrier="JL", destination=request.destination,
                price=base, outbound_minutes=880, aircraft="789",
                source=self.name, depart=request.pair.depart,
                ret=request.pair.ret,
            ),
            make_itinerary(
                carrier="QR", destination=request.destination,
                price=base - 120, outbound_minutes=1150, aircraft="35K",
                source=self.name, depart=request.pair.depart,
                ret=request.pair.ret, stops=1, depart_hour=8,
            ),
            # Should always be filtered out.
            make_itinerary(
                carrier="CA", destination=request.destination,
                price=base - 400, outbound_minutes=1000, aircraft="789",
                source=self.name, depart=request.pair.depart,
                ret=request.pair.ret,
            ),
        ]

    def close(self):
        pass


@pytest.fixture
def fast_config(config, tmp_path):
    """A small, cache-isolated config so tests stay quick and hermetic."""
    cfg = copy.deepcopy(config)
    cfg.root = tmp_path
    cfg.scraping = dict(cfg.scraping)
    cfg.scraping["cache_dir"] = ".cache"
    cfg.scraping["cache_ttl_hours"] = 0  # never reuse between tests
    cfg.output = dict(cfg.output)
    cfg.output["directory"] = "results"
    cfg.output["formats"] = []
    cfg.strategy = dict(cfg.strategy)
    cfg.strategy["deep_scan_pairs"] = 3
    cfg.llm = dict(cfg.llm)
    cfg.llm["enabled"] = False
    return cfg


def run_with(monkeypatch, cfg, provider_factory):
    monkeypatch.setattr(
        pipeline_module, "build_providers",
        lambda c: ([provider_factory(c)], []),
    )
    with Pipeline(cfg) as pipe:
        return pipe.run()


class TestPipeline:
    def test_produces_ranked_candidates(self, monkeypatch, fast_config):
        result = run_with(monkeypatch, fast_config, FakeProvider)
        assert result.candidates
        scores = [c.score for c in result.candidates]
        assert scores == sorted(scores, reverse=True)

    def test_excluded_carrier_never_reaches_the_output(
        self, monkeypatch, fast_config
    ):
        result = run_with(monkeypatch, fast_config, FakeProvider)
        for cand in result.candidates:
            assert "CA" not in cand.itinerary.carriers
        assert result.filter_report.excluded_airline > 0

    def test_narrowing_limits_the_deep_search(self, monkeypatch, fast_config):
        result = run_with(monkeypatch, fast_config, FakeProvider)
        assert result.pairs_considered > result.pairs_deep_searched
        assert result.pairs_deep_searched == 3

    def test_exhaustive_mode_searches_every_pair(
        self, monkeypatch, fast_config
    ):
        fast_config.strategy["mode"] = "exhaustive"
        result = run_with(monkeypatch, fast_config, FakeProvider)
        assert result.pairs_deep_searched == result.pairs_considered

    def test_every_candidate_carries_a_train_leg(
        self, monkeypatch, fast_config
    ):
        result = run_with(monkeypatch, fast_config, FakeProvider)
        for cand in result.candidates:
            assert cand.train.airport == cand.itinerary.arrival_airport
            assert cand.total_cost >= cand.itinerary.price
            assert cand.total_hours >= cand.itinerary.flight_hours

    def test_time_ceiling_is_respected(self, monkeypatch, fast_config):
        result = run_with(monkeypatch, fast_config, FakeProvider)
        for cand in result.candidates:
            assert cand.total_hours <= fast_config.max_total_hours

    def test_provider_failure_degrades_without_crashing(
        self, monkeypatch, fast_config
    ):
        result = run_with(
            monkeypatch, fast_config,
            lambda c: FakeProvider(c, fail=True),
        )
        assert result.candidates == []
        assert result.warnings
        assert "amadeus" in result.provider_errors

    def test_no_valid_date_pairs_is_reported_not_raised(
        self, monkeypatch, fast_config
    ):
        fast_config.min_trip_days = 900
        fast_config.max_trip_days = 1000
        result = run_with(monkeypatch, fast_config, FakeProvider)
        assert result.candidates == []
        assert any("date pair" in w for w in result.warnings)

    def test_cache_prevents_repeat_calls(self, monkeypatch, fast_config):
        fast_config.scraping["cache_ttl_hours"] = 6
        holder = {}

        def factory(c):  # noqa: ANN001
            holder["provider"] = FakeProvider(c)
            return holder["provider"]

        run_with(monkeypatch, fast_config, factory)
        first_calls = holder["provider"].calls

        run_with(monkeypatch, fast_config, factory)
        second_calls = holder["provider"].calls

        assert first_calls > 0
        assert second_calls < first_calls


class TestReportWriters:
    def test_csv_and_html_are_written(self, monkeypatch, fast_config):
        result = run_with(monkeypatch, fast_config, FakeProvider)
        assert result.candidates

        csv_path = write_csv(result, fast_config)
        assert csv_path.exists()
        text = csv_path.read_text(encoding="utf-8-sig")
        assert "aircraft" in text.splitlines()[0]
        assert "787-9" in text or "A350" in text

        html_path = write_html(result, fast_config)
        assert html_path.exists()
        markup = html_path.read_text(encoding="utf-8")
        assert "<table" in markup
        assert "Aircraft" in markup
        # Self-contained: no external requests.
        assert "http://" not in markup.replace("http://www.w3.org", "")

    def test_html_escapes_content(self, monkeypatch, fast_config):
        result = run_with(monkeypatch, fast_config, FakeProvider)
        result.candidates[0].llm_verdict = "<script>alert(1)</script>"
        markup = write_html(result, fast_config).read_text(encoding="utf-8")
        assert "<script>alert(1)</script>" not in markup
        assert "&lt;script&gt;" in markup
