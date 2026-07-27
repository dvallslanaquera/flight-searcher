"""Reference data: airline groups, aircraft lookup, train legs."""

from __future__ import annotations

from datetime import datetime

import pytest

from flightsearch.reference import aircraft as ac
from flightsearch.reference.airlines import (
    build_excluded_set,
    reliability_score,
    reliability_tier,
)
from flightsearch.reference.trains import misses_last_train


class TestAirlineGroups:
    def test_mainland_china_group_is_excluded(self):
        excluded = build_excluded_set(["mainland_china"])
        for code in ("CA", "MU", "CZ", "HU", "MF", "3U"):
            assert code in excluded

    def test_taiwanese_carriers_are_not_chinese(self):
        """China Airlines is Taiwan's flag carrier despite the name."""
        excluded = build_excluded_set(["mainland_china"])
        assert "CI" not in excluded
        assert "BR" not in excluded

    def test_hong_kong_is_a_separate_opt_in_group(self):
        assert "CX" not in build_excluded_set(["mainland_china"])
        assert "CX" in build_excluded_set(["mainland_china", "hong_kong_macau"])

    def test_allow_codes_override_group_exclusion(self):
        excluded = build_excluded_set(["mainland_china"], allow_codes=["CA"])
        assert "CA" not in excluded
        assert "MU" in excluded

    def test_extra_codes_are_added(self):
        assert "XX" in build_excluded_set([], exclude_codes=["xx"])

    def test_unknown_group_is_a_clear_error(self):
        with pytest.raises(ValueError, match="Unknown airline group"):
            build_excluded_set(["not_a_real_group"])

    def test_reliability_scale(self):
        assert reliability_tier("JL") == 1
        assert reliability_tier("ZZZ") == 3  # unknown -> neutral
        assert reliability_score("JL") == 1.0
        assert 0.0 <= reliability_score("VY") < 1.0


class TestAircraft:
    def test_known_code_resolves(self):
        assert ac.lookup("789").model == "Boeing 787-9 Dreamliner"
        assert ac.lookup("359").widebody is True

    def test_aliases_resolve(self):
        assert ac.lookup("78X").code == "781"

    def test_unknown_code_is_neutral_not_zero(self):
        assert ac.lookup("ZZZ") is ac.UNKNOWN
        assert ac.modernity_score("ZZZ") == 0.5
        assert ac.modernity_score(None) == 0.5

    def test_newer_types_score_higher(self):
        assert ac.modernity_score("789") > ac.modernity_score("763")
        assert ac.modernity_score("35K") > ac.modernity_score("343")

    def test_widebody_bonus_only_applies_to_long_legs(self):
        assert ac.comfort_bonus("789", leg_hours=1.5) == 0.0
        assert ac.comfort_bonus("789", leg_hours=13) > 0.0
        # A narrowbody gets no comfort bonus however long the leg.
        assert ac.comfort_bonus("32N", leg_hours=13) == 0.0

    def test_scores_stay_in_range(self):
        for code in list(ac.AIRCRAFT) + ["ZZZ", None]:
            assert 0.0 <= ac.aircraft_score(code, 12) <= 1.0

    def test_describe_is_human_readable(self):
        assert "787-9" in ac.describe("789")
        assert ac.describe(None) == "Unknown"


class TestTrainLegs:
    def test_valencia_needs_no_train(self, config):
        leg = config.train_leg("VLC")
        assert leg.is_direct
        assert leg.typical_cost_eur == 0

    def test_madrid_is_roughly_three_hours(self, config):
        """Matches the '+3h from Madrid' expectation in the brief."""
        leg = config.train_leg("MAD")
        assert 2.5 <= leg.total_hours <= 3.9
        assert leg.typical_cost_eur > 0

    def test_barcelona_is_roughly_four_hours(self, config):
        """Matches the '+4h from Barcelona' expectation in the brief."""
        leg = config.train_leg("BCN")
        assert 3.5 <= leg.total_hours <= 5.0

    def test_barcelona_is_slower_than_madrid(self, config):
        assert config.train_leg("BCN").total_hours > config.train_leg(
            "MAD"
        ).total_hours

    def test_unmapped_airport_raises_with_guidance(self, config):
        with pytest.raises(KeyError, match="config.yaml"):
            config.train_leg("CDG")

    def test_late_arrival_misses_the_last_train(self, config):
        leg = config.train_leg("MAD")
        assert misses_last_train(datetime(2026, 9, 12, 23, 30), leg, "21:00")
        assert not misses_last_train(datetime(2026, 9, 12, 9, 0), leg, "21:00")

    def test_direct_arrival_can_never_miss_a_train(self, config):
        leg = config.train_leg("VLC")
        assert not misses_last_train(datetime(2026, 9, 12, 23, 59), leg, "21:00")

    def test_transfer_time_counts_towards_the_cutoff(self, config):
        """Landing at 20:00 still misses a 21:00 train from Madrid.

        Barajas to Atocha plus the station buffer is 65 minutes, so you reach
        the platform at 21:05.
        """
        leg = config.train_leg("MAD")
        assert misses_last_train(datetime(2026, 9, 12, 20, 0), leg, "21:00")
