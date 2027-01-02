from datetime import UTC, date, datetime, timedelta

import pytest

from storm_monitor.sun import sun_times

ROME = (41.9, 12.5)


@pytest.mark.parametrize(
    ("day", "rise", "sunset"),
    [
        (date(2026, 6, 21), (3, 35), (18, 49)),
        (date(2026, 12, 21), (6, 34), (15, 42)),
    ],
)
def test_rome_at_the_solstices(day, rise, sunset):
    times = sun_times(*ROME, day)
    for found, (hour, minute) in ((times["rise"], rise), (times["set"], sunset)):
        expected = datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)
        assert abs(found - expected) <= timedelta(minutes=3)


def test_equator_day_lasts_about_twelve_hours():
    times = sun_times(0, 0, date(2026, 3, 20))
    assert times["set"] - times["rise"] == pytest.approx(
        timedelta(hours=12, minutes=7), abs=timedelta(minutes=2)
    )


@pytest.mark.parametrize("day", [date(2026, 6, 21), date(2026, 12, 21)])
def test_polar_day_and_night_have_no_times(day):
    assert sun_times(78, 15, day) == {"rise": None, "set": None}
