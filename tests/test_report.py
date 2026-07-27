"""Report helpers: row shaping and route diversification."""

from __future__ import annotations

from datetime import date

from conftest import make_itinerary

from flightsearch.reconcile import annotate_flags, filter_itineraries
from flightsearch.report import COLUMNS, diversify, to_row
from flightsearch.scoring import score_candidates


def build(config, itineraries):
    kept, _ = filter_itineraries(itineraries, config)
    annotate_flags(kept, config)
    return score_candidates(kept, config)


class TestDiversify:
    def _same_route_many_dates(self, config, count=8):
        itins = [
            make_itinerary(
                carrier="JL", destination="VLC", price=900 + i,
                depart=date(2026, 9, 10 + i), ret=date(2026, 10, 8 + i),
            )
            for i in range(count)
        ]
        return build(config, itins)

    def test_caps_repeats_of_one_route(self, config):
        cands = self._same_route_many_dates(config, 8)
        shown = diversify(cands, max_per_route=3, limit=5)
        # Only 3 can come from the capped route; the rest backfill from
        # overflow because there is nothing else to show.
        assert len(shown) == 5
        assert shown[:3] == cands[:3]

    def test_variety_is_promoted_over_repeats(self, config):
        itins = [
            make_itinerary(carrier="JL", destination="VLC", price=900,
                           depart=date(2026, 9, 10 + i),
                           ret=date(2026, 10, 8 + i))
            for i in range(5)
        ]
        itins.append(
            make_itinerary(carrier="QR", destination="VLC", price=1400,
                           depart=date(2026, 9, 12), ret=date(2026, 10, 10))
        )
        cands = build(config, itins)
        shown = diversify(cands, max_per_route=2, limit=3)
        carriers = [tuple(c.itinerary.carriers) for c in shown]
        # The pricier QR option is surfaced despite scoring below all the JLs.
        assert ("QR",) in carriers

    def test_zero_disables_the_cap(self, config):
        cands = self._same_route_many_dates(config, 8)
        shown = diversify(cands, max_per_route=0, limit=6)
        assert shown == cands[:6]

    def test_never_exceeds_the_limit(self, config):
        cands = self._same_route_many_dates(config, 8)
        assert len(diversify(cands, max_per_route=2, limit=4)) == 4

    def test_empty_input(self, config):
        assert diversify([], max_per_route=3, limit=10) == []


class TestRows:
    def test_row_has_every_column(self, config):
        cands = build(config, [make_itinerary(destination="MAD")])
        row = to_row(cands[0], 1)
        assert set(row) == set(COLUMNS)

    def test_costs_add_up(self, config):
        cands = build(config, [make_itinerary(destination="MAD", price=900)])
        row = to_row(cands[0], 1)
        assert row["total_eur"] == row["airfare_eur"] + row["train_eur"]
        assert row["train_eur"] > 0

    def test_direct_arrival_has_no_train_cost(self, config):
        cands = build(config, [make_itinerary(destination="VLC", price=900)])
        row = to_row(cands[0], 1)
        assert row["train_eur"] == 0
        assert row["train"] == "none"
        assert row["total_eur"] == row["airfare_eur"]

    def test_aircraft_column_is_human_readable(self, config):
        cands = build(config, [make_itinerary(aircraft="789")])
        assert "787-9" in to_row(cands[0], 1)["aircraft"]
