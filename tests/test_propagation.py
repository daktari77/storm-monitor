"""Stima delle condizioni per banda."""

import math

import pytest

from storm_monitor.propagation import band_conditions

G, F, P = "good", "fair", "poor"
TABLE = {
    "80-40": [(F, G), (F, G), (P, G), (P, G)],
    "30-20": [(F, F), (G, F), (G, G), (G, G)],
    "17-15": [(P, P), (F, P), (G, F), (G, F)],
    "12-10": [(P, P), (P, P), (F, P), (G, P)],
}


def test_table():
    assert band_conditions(105, 3)["30-20"] == {"day": "good", "night": "fair"}
    assert band_conditions(105, 4)["30-20"] == {"day": "fair", "night": "poor"}
    assert band_conditions(200, 5)["12-10"] == {"day": "poor", "night": "poor"}
    assert band_conditions(150, 0)["12-10"]["day"] == "good"


def test_missing_data_gives_no_estimate():
    assert band_conditions(None, 2) is None and band_conditions(120, None) is None


@pytest.mark.parametrize(
    ("sfi", "column"),
    [(0, 0), (89.9, 0), (90, 1), (119.9, 1), (120, 2), (149.9, 2), (150, 3), (300, 3)],
)
def test_every_cell_and_threshold(sfi, column):
    expected = {
        band: dict(zip(("day", "night"), cells[column], strict=True))
        for band, cells in TABLE.items()
    }
    assert band_conditions(sfi, 3.99) == expected
    assert list(band_conditions(sfi, 0)) == list(TABLE)


@pytest.mark.parametrize("k", [4, 4.33, 4.99])
def test_active_field_lowers_every_cell_by_one_level(k):
    lower = {G: F, F: P, P: P}
    quiet, active = band_conditions(130, 0), band_conditions(130, k)
    for band, cells in quiet.items():
        assert active[band] == {time: lower[level] for time, level in cells.items()}


@pytest.mark.parametrize("k", [5, 9])
def test_storm_makes_everything_poor(k):
    levels = {level for cells in band_conditions(250, k).values() for level in cells.values()}
    assert levels == {P}


@pytest.mark.parametrize("bad", [math.nan, math.inf, -1])
def test_invalid_values_give_no_estimate(bad):
    assert band_conditions(bad, 2) is None and band_conditions(120, bad) is None
