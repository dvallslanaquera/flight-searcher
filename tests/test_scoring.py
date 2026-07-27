"""Scoring behaviour: the trade-offs the ranking is supposed to make."""

from __future__ import annotations

from conftest import make_itinerary

from flightsearch.reconcile import annotate_flags, filter_itineraries
from flightsearch.scoring import (
    aircraft_subscore,
    airline_subscore,
    arrival_subscore,
    score_candidates,
)


def rank(itineraries, config):
    """Filter, flag and score in one step; returns candidates best-first."""
    kept, _ = filter_itineraries(itineraries, config)
    annotate_flags(kept, config)
    return score_candidates(kept, config)


class TestSubscores:
    def test_weakest_carrier_sets_the_airline_score(self, config):
        """A JAL long-haul plus a budget feeder scores as the budget feeder."""
        good = make_itinerary(carrier="JL")
        kept, _ = filter_itineraries([good], config)
        solo = airline_subscore(kept[0])

        mixed = make_itinerary(carrier="JL", stops=1)
        mixed.outbound.segments[1].carrier = "VY"
        mixed.outbound.segments[1].operating_carrier = "VY"
        kept_mixed, _ = filter_itineraries([mixed], config)
        assert airline_subscore(kept_mixed[0]) < solo

    def test_aircraft_score_is_weighted_by_sector_length(self, config):
        modern = make_itinerary(aircraft="359")
        dated = make_itinerary(aircraft="763")
        kept_modern, _ = filter_itineraries([modern], config)
        kept_dated, _ = filter_itineraries([dated], config)
        assert aircraft_subscore(kept_modern[0]) > aircraft_subscore(
            kept_dated[0]
        )

    def test_unknown_aircraft_is_neutral(self, config):
        kept, _ = filter_itineraries([make_itinerary(aircraft=None)], config)
        assert 0.4 <= aircraft_subscore(kept[0]) <= 0.6

    def test_daytime_arrival_beats_the_small_hours(self, config):
        day = make_itinerary(destination="VLC", depart_hour=1,
                             outbound_minutes=13 * 60)
        night = make_itinerary(destination="VLC", depart_hour=10,
                               outbound_minutes=15 * 60)
        kept_day, _ = filter_itineraries([day], config)
        kept_night, _ = filter_itineraries([night], config)
        assert arrival_subscore(kept_day[0]) >= arrival_subscore(kept_night[0])


class TestRanking:
    def test_cheaper_and_faster_wins_all_else_equal(self, config):
        better = make_itinerary(price=800, outbound_minutes=800)
        worse = make_itinerary(price=1600, outbound_minutes=1300)
        ranked = rank([better, worse], config)
        assert ranked[0].itinerary.price == 800

    def test_train_cost_is_included_in_the_comparison(self, config):
        """A 20 EUR saving into Madrid loses to a direct Valencia arrival.

        The Madrid train costs 38 EUR and adds three hours, so the nominally
        cheaper fare is the worse deal -- which is the whole point of the
        exercise.
        """
        madrid = make_itinerary(destination="MAD", price=880)
        valencia = make_itinerary(destination="VLC", price=900)
        ranked = rank([madrid, valencia], config)
        assert ranked[0].itinerary.arrival_airport == "VLC"

    def test_a_big_enough_saving_still_justifies_the_train(self, config):
        """300 EUR cheaper into Madrid beats a direct Valencia arrival."""
        madrid = make_itinerary(destination="MAD", price=600)
        valencia = make_itinerary(destination="VLC", price=900)
        ranked = rank([madrid, valencia], config)
        assert ranked[0].itinerary.arrival_airport == "MAD"

    def test_total_cost_reflects_the_train_ticket(self, config):
        ranked = rank([make_itinerary(destination="MAD", price=900)], config)
        cand = ranked[0]
        assert cand.total_cost == 900 + cand.train.typical_cost_eur

    def test_total_hours_reflects_the_train_ride(self, config):
        ranked = rank([make_itinerary(destination="BCN",
                                      outbound_minutes=900)], config)
        cand = ranked[0]
        assert cand.total_hours > cand.itinerary.flight_hours
        assert abs(
            cand.total_hours
            - (cand.itinerary.flight_hours + cand.train.total_hours)
        ) < 1e-6

    def test_modern_aircraft_breaks_a_tie(self, config):
        modern = make_itinerary(aircraft="359", price=900)
        dated = make_itinerary(aircraft="763", price=900, depart_hour=11)
        ranked = rank([modern, dated], config)
        assert ranked[0].primary_aircraft == "359"

    def test_reliable_airline_breaks_a_tie(self, config):
        reliable = make_itinerary(carrier="JL", price=900)
        budget = make_itinerary(carrier="VY", price=900, depart_hour=11)
        ranked = rank([reliable, budget], config)
        assert "JL" in ranked[0].itinerary.carriers

    def test_nonstop_beats_a_connection(self, config):
        direct = make_itinerary(stops=0, price=900, outbound_minutes=900)
        connecting = make_itinerary(stops=1, price=900, outbound_minutes=900)
        ranked = rank([direct, connecting], config)
        assert ranked[0].itinerary.outbound.stops == 0

    def test_long_trips_are_penalised_but_kept(self, config, monkeypatch):
        monkeypatch.setattr(config, "flag_total_hours", 21.0)
        monkeypatch.setattr(config, "max_total_hours", 25.0)
        short = make_itinerary(destination="VLC", outbound_minutes=12 * 60,
                               price=900)
        long = make_itinerary(destination="VLC", outbound_minutes=22 * 60,
                              price=900)
        ranked = rank([short, long], config)
        assert len(ranked) == 2
        assert ranked[0].itinerary.flight_hours == 12
        penalised = next(c for c in ranked if c.itinerary.flight_hours == 22)
        assert any("over" in p for p in penalised.penalties_applied)

    def test_scores_are_bounded(self, config):
        ranked = rank(
            [
                make_itinerary(price=500, outbound_minutes=700),
                make_itinerary(price=2500, outbound_minutes=1400,
                               destination="BCN"),
            ],
            config,
        )
        assert all(0.0 <= c.score <= 1.0 for c in ranked)

    def test_results_are_sorted_descending(self, config):
        ranked = rank(
            [
                make_itinerary(price=p, outbound_minutes=800 + p // 10)
                for p in (700, 1500, 1100, 900)
            ],
            config,
        )
        scores = [c.score for c in ranked]
        assert scores == sorted(scores, reverse=True)

    def test_empty_input_is_handled(self, config):
        assert score_candidates([], config) == []

    def test_single_candidate_does_not_divide_by_zero(self, config):
        ranked = rank([make_itinerary()], config)
        assert len(ranked) == 1
        assert 0.0 <= ranked[0].score <= 1.0

    def test_subscores_are_all_populated(self, config):
        ranked = rank([make_itinerary(), make_itinerary(price=1200)], config)
        expected = {
            "price", "duration", "airline", "aircraft", "layover", "arrival"
        }
        assert set(ranked[0].subscores) == expected
        assert all(0.0 <= v <= 1.0 for v in ranked[0].subscores.values())
