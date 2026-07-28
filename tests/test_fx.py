"""Currency conversion.

No test here is allowed to touch the network: every one pins the rate table.
"""

from __future__ import annotations

import pytest

from flightsearch import fx
from flightsearch.providers.browser import detect_currency


@pytest.fixture(autouse=True)
def pinned_rates(monkeypatch):
    monkeypatch.setattr(fx, "_rates", {"EUR": 1.0, "USD": 1.08, "JPY": 165.0})
    monkeypatch.setattr(fx, "_live", False)


class TestConversion:
    def test_same_currency_is_identity(self):
        assert fx.rate("EUR", "EUR") == 1.0
        assert fx.convert(1234.0, "JPY", "JPY") == 1234.0

    def test_converts_via_euro(self):
        assert fx.convert(108.0, "USD", "EUR") == pytest.approx(100.0)
        assert fx.convert(100.0, "EUR", "JPY") == pytest.approx(16500.0)

    def test_cross_rate_does_not_go_through_the_caller(self):
        # USD -> JPY without either side being EUR.
        assert fx.convert(1.08, "USD", "JPY") == pytest.approx(165.0)

    def test_case_is_ignored(self):
        assert fx.rate("usd", "eur") == fx.rate("USD", "EUR")

    def test_unknown_currency_returns_none_rather_than_guessing(self):
        assert fx.rate("XYZ", "EUR") is None
        assert fx.convert(100.0, "EUR", "XYZ") is None

    def test_fallback_table_covers_the_currencies_we_scrape(self):
        for code in ("EUR", "USD", "GBP", "JPY", "CHF"):
            assert fx.FALLBACK_PER_EUR[code] > 0


class TestCurrencyDetection:
    @pytest.mark.parametrize(
        "text,code",
        [
            ("$1,446", "USD"),
            ("€1.234", "EUR"),
            ("£980", "GBP"),
            ("¥245,896", "JPY"),
            ("EUR 1234.00", "EUR"),
            ("USD 1446", "USD"),
            ("1 234,56 €", "EUR"),
        ],
    )
    def test_symbols_and_codes(self, text, code):
        assert detect_currency(text) == code

    def test_iso_codes_win_over_bare_symbols(self):
        assert detect_currency("CAD $1,446") == "CAD"

    @pytest.mark.parametrize("text", ["", None, "1234", "Price on request"])
    def test_unmarked_prices_say_nothing(self, text):
        assert detect_currency(text) is None
