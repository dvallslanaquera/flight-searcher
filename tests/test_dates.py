"""Date-pair generation."""

from __future__ import annotations

from datetime import date

import pytest

from flightsearch.dates import date_range, generate_pairs


def test_date_range_is_inclusive():
    days = date_range(date(2026, 9, 1), date(2026, 9, 3))
    assert days == [date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3)]


def test_reversed_range_is_an_error():
    with pytest.raises(ValueError):
        date_range(date(2026, 9, 3), date(2026, 9, 1))


def test_full_cross_product_when_unconstrained():
    pairs = generate_pairs(
        date(2026, 9, 1), date(2026, 9, 3),
        date(2026, 10, 1), date(2026, 10, 2),
    )
    assert len(pairs) == 3 * 2


def test_trip_length_window_prunes_the_matrix():
    wide = generate_pairs(
        date(2026, 9, 1), date(2026, 9, 10),
        date(2026, 9, 5), date(2026, 10, 15),
    )
    narrow = generate_pairs(
        date(2026, 9, 1), date(2026, 9, 10),
        date(2026, 9, 5), date(2026, 10, 15),
        min_trip_days=20, max_trip_days=30,
    )
    assert len(narrow) < len(wide)
    assert all(20 <= p.trip_days <= 30 for p in narrow)


def test_return_before_departure_is_dropped():
    pairs = generate_pairs(
        date(2026, 9, 10), date(2026, 9, 12),
        date(2026, 9, 1), date(2026, 9, 20),
    )
    assert all(p.ret > p.depart for p in pairs)


def test_same_day_return_is_dropped():
    pairs = generate_pairs(
        date(2026, 9, 10), date(2026, 9, 10),
        date(2026, 9, 10), date(2026, 9, 10),
    )
    assert pairs == []


def test_pairs_are_sorted_by_departure():
    pairs = generate_pairs(
        date(2026, 9, 1), date(2026, 9, 5),
        date(2026, 9, 20), date(2026, 9, 25),
    )
    assert pairs == sorted(pairs, key=lambda p: (p.depart, p.ret))


def test_impossible_window_yields_nothing():
    assert generate_pairs(
        date(2026, 9, 1), date(2026, 9, 2),
        date(2026, 9, 3), date(2026, 9, 4),
        min_trip_days=100, max_trip_days=200,
    ) == []
