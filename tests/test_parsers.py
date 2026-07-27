"""Text and duration parsing helpers used by the providers."""

from __future__ import annotations

import pytest

from flightsearch.providers.amadeus import parse_iso_duration
from flightsearch.providers.browser import parse_duration_text, parse_price_text


class TestPriceText:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("€1,234", 1234.0),
            ("1.234 €", 1234.0),
            ("EUR 1234.00", 1234.0),
            ("$987", 987.0),
            ("1 234,56 €", 1234.56),   # European decimal comma
            ("1,234.56", 1234.56),     # US thousands comma
            ("899", 899.0),
        ],
    )
    def test_formats(self, text, expected):
        assert parse_price_text(text) == pytest.approx(expected)

    @pytest.mark.parametrize("text", ["", "Price on request", None])
    def test_unparseable_returns_none(self, text):
        assert parse_price_text(text) is None


class TestDurationText:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("13h 45m", 825),
            ("13 h 45 m", 825),
            ("2h", 120),
            ("45m", 45),
            ("total: 18h 05m", 1085),
        ],
    )
    def test_formats(self, text, expected):
        assert parse_duration_text(text) == expected

    @pytest.mark.parametrize("text", ["", "nonstop", None])
    def test_unparseable_returns_none(self, text):
        assert parse_duration_text(text) is None


class TestISODuration:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("PT13H45M", 825),
            ("PT2H", 120),
            ("PT45M", 45),
            ("P1DT3H", 1620),
            ("PT0S", 0),
        ],
    )
    def test_formats(self, text, expected):
        assert parse_iso_duration(text) == expected

    @pytest.mark.parametrize("text", ["", None, "13 hours", "garbage"])
    def test_unparseable_returns_none(self, text):
        assert parse_iso_duration(text) is None
