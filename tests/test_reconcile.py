"""Filtering, cross-source merging and aircraft enrichment."""

from __future__ import annotations

from datetime import date

from conftest import make_itinerary

from flightsearch.reconcile import (
    annotate_flags,
    enrich_aircraft,
    filter_itineraries,
    merge_candidates,
)


class TestFiltering:
    def test_chinese_carrier_is_dropped(self, config):
        itins = [
            make_itinerary(carrier="CA"),
            make_itinerary(carrier="JL"),
        ]
        kept, report = filter_itineraries(itins, config)
        assert len(kept) == 1
        assert kept[0].itinerary.carriers == {"JL"}
        assert report.excluded_airline == 1
        assert "CA" in report.excluded_carriers_seen

    def test_codeshare_operated_by_excluded_carrier_is_dropped(self, config):
        """Sold by ANA, flown by China Eastern -- still excluded."""
        itins = [make_itinerary(carrier="NH", operating="MU")]
        kept, report = filter_itineraries(itins, config)
        assert kept == []
        assert report.excluded_airline == 1

    def test_taiwanese_carrier_survives(self, config):
        kept, _ = filter_itineraries([make_itinerary(carrier="CI")], config)
        assert len(kept) == 1

    def test_over_max_total_hours_is_dropped(self, config, monkeypatch):
        """24h of flying plus the Madrid train breaches the 25h ceiling."""
        monkeypatch.setattr(config, "max_total_hours", 25.0)
        itins = [make_itinerary(destination="MAD", outbound_minutes=24 * 60)]
        kept, report = filter_itineraries(itins, config)
        assert kept == []
        assert report.excluded_duration == 1

    def test_under_min_flight_hours_is_dropped(self, config, monkeypatch):
        """A 15h outbound flight is dropped when the floor is 20h (train excluded)."""
        monkeypatch.setattr(config, "min_flight_hours", 20.0)
        itins = [make_itinerary(destination="MAD", outbound_minutes=15 * 60)]
        kept, report = filter_itineraries(itins, config)
        assert kept == []
        assert report.excluded_under_flight_min == 1

    def test_min_flight_hours_disabled_by_default(self, config):
        """With no floor set, a short flight survives the duration filter."""
        assert config.min_flight_hours is None
        itins = [make_itinerary(destination="MAD", outbound_minutes=120)]
        kept, report = filter_itineraries(itins, config)
        assert len(kept) == 1
        assert report.excluded_under_flight_min == 0

    def test_the_train_leg_counts_towards_the_ceiling(self, config, monkeypatch):
        """22h into Valencia is fine; the same 22h into Madrid is not."""
        # Pin the ceiling so this test is independent of config.yaml tuning.
        monkeypatch.setattr(config, "max_total_hours", 25.0)
        direct = make_itinerary(destination="VLC", outbound_minutes=22 * 60)
        via_madrid = make_itinerary(destination="MAD", outbound_minutes=22 * 60)
        kept_direct, _ = filter_itineraries([direct], config)
        kept_madrid, _ = filter_itineraries([via_madrid], config)
        assert len(kept_direct) == 1
        assert kept_madrid == []

    def test_self_transfer_is_dropped_by_default(self, config):
        itins = [make_itinerary(self_transfer=True)]
        kept, report = filter_itineraries(itins, config)
        assert kept == []
        assert report.excluded_self_transfer == 1

    def test_unmapped_destination_is_dropped_not_crashed(self, config):
        itins = [make_itinerary(destination="CDG")]
        kept, report = filter_itineraries(itins, config)
        assert kept == []
        assert report.excluded_no_train_data == 1

    def test_train_leg_is_attached(self, config):
        kept, _ = filter_itineraries([make_itinerary(destination="BCN")], config)
        assert kept[0].train.airport == "BCN"
        assert kept[0].train.total_hours > 0


class TestMerging:
    def test_identical_itineraries_from_two_sources_merge(self, config):
        common = dict(carrier="JL", destination="MAD", outbound_minutes=900)
        itins = [
            make_itinerary(**common, source="momondo", price=1000),
            make_itinerary(**common, source="skyscanner", price=950),
        ]
        kept, _ = filter_itineraries(itins, config)
        merged = merge_candidates(kept)
        assert len(merged) == 1
        assert set(merged[0].sources) == {"momondo", "skyscanner"}
        assert merged[0].cross_checked

    def test_merged_price_is_the_cheapest_quote(self, config):
        common = dict(carrier="JL", destination="MAD", outbound_minutes=900)
        itins = [
            make_itinerary(**common, source="momondo", price=1000),
            make_itinerary(**common, source="skyscanner", price=800),
        ]
        merged = merge_candidates(filter_itineraries(itins, config)[0])
        assert merged[0].itinerary.price == 800
        assert merged[0].prices_by_source == {
            "momondo": 1000.0, "skyscanner": 800.0
        }

    def test_price_disagreement_is_measured(self, config):
        common = dict(carrier="JL", destination="MAD", outbound_minutes=900)
        itins = [
            make_itinerary(**common, source="momondo", price=1000),
            make_itinerary(**common, source="skyscanner", price=800),
        ]
        merged = merge_candidates(filter_itineraries(itins, config)[0])
        assert merged[0].price_spread_pct == 25.0

    def test_genuinely_different_trips_do_not_merge(self, config):
        itins = [
            make_itinerary(carrier="JL", destination="MAD", source="momondo"),
            make_itinerary(carrier="QR", destination="BCN", source="momondo"),
        ]
        merged = merge_candidates(filter_itineraries(itins, config)[0])
        assert len(merged) == 2

    def test_different_dates_do_not_merge(self, config):
        itins = [
            make_itinerary(depart=date(2026, 9, 12), source="momondo"),
            make_itinerary(depart=date(2026, 9, 13), source="momondo"),
        ]
        merged = merge_candidates(filter_itineraries(itins, config)[0])
        assert len(merged) == 2

    def test_single_source_is_not_cross_checked(self, config):
        merged = merge_candidates(
            filter_itineraries([make_itinerary(source="momondo")], config)[0]
        )
        assert not merged[0].cross_checked
        assert merged[0].price_spread_pct == 0.0


class TestAircraftEnrichment:
    def test_scraped_result_gains_aircraft_from_amadeus(self, config):
        scraped = make_itinerary(
            source="momondo", aircraft=None, carrier="JL",
            destination="MAD", outbound_minutes=900,
        )
        amadeus = make_itinerary(
            source="amadeus", aircraft="359", carrier="JL",
            destination="MAD", outbound_minutes=900,
        )
        kept, _ = filter_itineraries([scraped], config)
        candidates = merge_candidates(kept)
        assert candidates[0].primary_aircraft is None

        enriched = enrich_aircraft(candidates, [amadeus])
        assert enriched == 1
        assert candidates[0].primary_aircraft == "359"
        assert "amadeus" in candidates[0].sources

    def test_existing_aircraft_data_is_not_overwritten(self, config):
        kept, _ = filter_itineraries(
            [make_itinerary(source="momondo", aircraft="789")], config
        )
        candidates = merge_candidates(kept)
        enrich_aircraft(candidates, [make_itinerary(aircraft="359")])
        assert candidates[0].primary_aircraft == "789"

    def test_no_amadeus_pool_is_a_no_op(self, config):
        kept, _ = filter_itineraries(
            [make_itinerary(source="momondo", aircraft=None)], config
        )
        candidates = merge_candidates(kept)
        assert enrich_aircraft(candidates, []) == 0


class TestFlags:
    def test_long_trip_is_flagged_not_removed(self, config, monkeypatch):
        """22h door-to-door: over the 21h flag, under the 25h ceiling."""
        monkeypatch.setattr(config, "flag_total_hours", 21.0)
        monkeypatch.setattr(config, "max_total_hours", 25.0)
        itin = make_itinerary(destination="VLC", outbound_minutes=22 * 60)
        kept, _ = filter_itineraries([itin], config)
        annotate_flags(kept, config)
        assert len(kept) == 1
        assert any(f.startswith("LONG") for f in kept[0].flags)

    def test_short_trip_is_not_flagged_long(self, config):
        itin = make_itinerary(destination="VLC", outbound_minutes=14 * 60)
        kept, _ = filter_itineraries([itin], config)
        annotate_flags(kept, config)
        assert not any(f.startswith("LONG") for f in kept[0].flags)

    def test_late_madrid_arrival_is_flagged(self, config):
        """Departs 10:00, flies 13h -> lands 23:00, last train long gone."""
        itin = make_itinerary(
            destination="MAD", outbound_minutes=13 * 60, depart_hour=10
        )
        kept, _ = filter_itineraries([itin], config)
        annotate_flags(kept, config)
        assert any("last train" in f for f in kept[0].flags)

    def test_single_source_is_flagged(self, config):
        kept, _ = filter_itineraries([make_itinerary(source="momondo")], config)
        merged = merge_candidates(kept)
        annotate_flags(merged, config)
        assert any("only" in f for f in merged[0].flags)

    def test_missing_aircraft_is_flagged(self, config):
        kept, _ = filter_itineraries([make_itinerary(aircraft=None)], config)
        annotate_flags(kept, config)
        assert any("Aircraft type not reported" in f for f in kept[0].flags)
