import asyncio
import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pytest

from storm_monitor import passes
from storm_monitor.passes import (
    PassInputs,
    PassPlanner,
    elements_are_old,
    ground_track,
    look_angle,
    next_passes,
    subpoint,
)
from storm_monitor.sources.satellites import parse_omm

FIXTURES = Path(__file__).parent / "fixtures"
REFERENCE = json.loads((FIXTURES / "iss_reference.json").read_text())
ELEMENTS = parse_omm(json.loads((FIXTURES / "celestrak.json").read_text()))
ISS, SO50, OSCAR10, ESHAIL, GREENCUBE = 25544, 27607, 14129, 43700, 53109
LAT, LON = REFERENCE["lat"], REFERENCE["lon"]
START = datetime.fromisoformat(REFERENCE["start"])


def iss_passes(start=START, **options):
    return next_passes({ISS: ELEMENTS[ISS]}, LAT, LON, start, **options)


def angle_between(a, b):
    return abs((a - b + 180) % 360 - 180)


# --- Passaggi -----------------------------------------------------------------


def test_passes_against_reference():
    found = iss_passes()
    assert len(found) == len(REFERENCE["passes"]) >= 4
    for item, expected in zip(found, REFERENCE["passes"], strict=True):
        for name in ("rise", "set"):
            difference = getattr(item, name) - datetime.fromisoformat(expected[name])
            assert abs(difference.total_seconds()) < 30
        assert abs(item.max_elevation - expected["max_elevation"]) < 1
        assert angle_between(item.rise_azimuth, expected["rise_azimuth"]) < 1
        assert angle_between(item.set_azimuth, expected["set_azimuth"]) < 1


def test_low_passes_excluded():
    every, high = iss_passes(min_elevation=0), iss_passes()
    assert min(p.max_elevation for p in every) < 10
    assert all(p.max_elevation >= 10 for p in high)
    assert [p.rise for p in high] == [p.rise for p in every if p.max_elevation >= 10]


def test_pass_in_progress_is_included():
    first = iss_passes()[0]
    middle = first.rise + (first.set - first.rise) / 2
    current = iss_passes(middle)[0]
    assert current.rise < middle < current.set
    assert abs((current.rise - first.rise).total_seconds()) < 2
    assert current.max_elevation == pytest.approx(first.max_elevation, abs=0.1)
    assert iss_passes(first.set + timedelta(seconds=5))[0].rise > first.set


def test_pass_that_starts_before_the_end_of_the_window_is_complete():
    last = iss_passes()[-1]
    hours = (last.rise - START).total_seconds() / 3600
    assert iss_passes(hours=hours + 1 / 60)[-1].set == pytest.approx(
        last.set, abs=timedelta(seconds=2)
    )
    assert last.rise not in [p.rise for p in iss_passes(hours=hours - 1 / 60)]


def test_geostationary_does_not_break():
    assert look_angle(ELEMENTS[ESHAIL], LAT, LON, START)[1] > 30
    assert next_passes({ESHAIL: ELEMENTS[ESHAIL]}, LAT, LON, START) == []


def test_satellite_that_never_rises_gives_no_passes():
    low = {**ELEMENTS[ISS], "INCLINATION": 5.0}
    assert next_passes({1: low}, 80, 0, START) == []


@pytest.mark.parametrize("norad_id", [OSCAR10, GREENCUBE])
def test_high_orbits(norad_id):
    found = next_passes({norad_id: ELEMENTS[norad_id]}, LAT, LON, START)
    assert found
    for item in found:
        assert item.set - item.rise > timedelta(minutes=30)
        assert item.max_elevation == pytest.approx(max(p[2] for p in item.track), abs=0.1)


def test_track_goes_from_rise_to_set():
    for item in iss_passes():
        times = [point[0] for point in item.track]
        assert len(times) >= 20
        assert (times[0], times[-1]) == (item.rise, item.set)
        steps = [(b - a).total_seconds() for a, b in pairwise(times)]
        assert 0 < min(steps) and max(steps) <= 10
        assert item.track[0][2] == pytest.approx(0, abs=0.1)
        assert item.track[-1][2] == pytest.approx(0, abs=0.1)
        assert max(p[2] for p in item.track) == pytest.approx(item.max_elevation, abs=0.5)
        when, azimuth, elevation, _ = item.track[len(item.track) // 2]
        assert look_angle(ELEMENTS[ISS], LAT, LON, when) == pytest.approx(
            (azimuth, elevation), abs=0.1
        )



def test_speed_matches_the_change_of_distance():
    """Si avvicina, si ferma al punto più vicino e si allontana."""
    item = next_passes({ISS: ELEMENTS[ISS]}, LAT, LON, START)[0]
    speeds = [point[3] for point in item.track]
    assert speeds[0] < -5 and speeds[-1] > 5
    assert speeds == sorted(speeds)
    satellite, place = passes._satellite(ELEMENTS[ISS]), passes.wgs84.latlon(LAT, LON)

    def distance(when):
        at = passes._timescale().from_datetime(when)
        return (satellite - place).at(at).distance().km

    for when, _, _, speed in item.track[::10]:
        half = timedelta(seconds=0.5)
        assert speed == pytest.approx(distance(when + half) - distance(when - half), abs=0.01)

def test_short_pass_has_at_least_20_points():
    shortest = min(iss_passes(min_elevation=0), key=lambda p: p.set - p.rise)
    assert len(passes._track_times(START, START + timedelta(seconds=40))) >= 20
    assert len(shortest.track) >= 20


def test_passes_of_more_satellites_are_sorted_by_rise():
    chosen = {n: ELEMENTS[n] for n in (GREENCUBE, SO50, ISS)}
    found = next_passes(chosen, LAT, LON, START)
    assert {p.norad_id for p in found} == set(chosen)
    assert [p.rise for p in found] == sorted(p.rise for p in found)
    assert {p.name for p in found if p.norad_id == ISS} == {"ISS (ZARYA)"}


@pytest.mark.parametrize(
    "changes",
    [
        {"MEAN_MOTION": 0.0},
        {"MEAN_MOTION": 15.5, "BSTAR": 1.0},  # Decaduto.
        {"ECCENTRICITY": 1.5},
        {"EPOCH": "ieri"},
        {"INCLINATION": None},
    ],
)
def test_unusable_elements_skip_only_that_satellite(changes, caplog):
    chosen = {99: {**ELEMENTS[ISS], **changes}, ISS: ELEMENTS[ISS]}
    with caplog.at_level(logging.WARNING):
        found = next_passes(chosen, LAT, LON, START)
    assert {p.norad_id for p in found} == {ISS}
    assert "99" in caplog.text
    assert str(LAT) not in caplog.text


def test_subpoint_is_under_the_satellite():
    lat, lon = subpoint(ELEMENTS[ISS], START)
    assert look_angle(ELEMENTS[ISS], lat, lon, START)[1] > 89
    lat, lon = subpoint(ELEMENTS[ESHAIL], START)
    assert (lat, lon) == pytest.approx((0, 26), abs=1)


def test_old_elements_are_flagged():
    epoch = datetime.fromisoformat(ELEMENTS[ISS]["EPOCH"]).replace(tzinfo=UTC)
    assert not elements_are_old(ELEMENTS[ISS], epoch + timedelta(days=6, hours=23))
    assert elements_are_old(ELEMENTS[ISS], epoch + timedelta(days=7, minutes=1))


# --- Ricalcolo ----------------------------------------------------------------

QTH = (LAT, LON)
OTHER = (45.0, 9.0)


def inputs(*places, elements=None):
    return PassInputs(places or (QTH,), elements or {ISS: ELEMENTS[ISS]})


class Bench:
    """Pianificatore con ore finte e calcolo comandato dal test."""

    def __init__(self, current):
        self.current = current
        self.mono, self.wall = 1000.0, START
        self.calls, self.running, self.most = [], 0, 0
        self.gate = threading.Event()
        self.gate.set()
        self.changes = 0
        self.planner = PassPlanner(
            lambda: self.current,
            self.changed,
            compute=self.compute,
            clock=lambda: self.mono,
            now=lambda: self.wall,
        )

    def changed(self):
        self.changes += 1

    def compute(self, elements, lat, lon, start):
        self.running += 1
        self.most = max(self.most, self.running)
        self.calls.append((lat, lon, tuple(elements)))
        self.gate.wait(5)
        self.running -= 1
        return [f"passaggi a {lat}"]

    def advance(self, seconds):
        self.mono += seconds
        self.wall += timedelta(seconds=seconds)


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.005)


async def test_nothing_is_computed_without_inputs():
    bench = Bench(None)
    assert await bench.planner.step() is False
    assert bench.calls == []
    assert bench.planner.passes_at(QTH) is None


async def test_recomputed_every_ten_minutes_and_not_before():
    bench = Bench(inputs())
    assert await bench.planner.step() is True
    bench.advance(9 * 60)
    assert await bench.planner.step() is False
    bench.advance(61)
    assert await bench.planner.step() is True
    assert len(bench.calls) == 2


@pytest.mark.parametrize(
    "changed", [inputs(OTHER), inputs(elements={SO50: ELEMENTS[SO50], ISS: ELEMENTS[ISS]})]
)
async def test_recomputed_when_the_inputs_change(changed):
    bench = Bench(inputs())
    await bench.planner.step()
    bench.current = changed
    assert await bench.planner.step() is True
    assert bench.calls[-1] == (*changed.places[0], tuple(changed.elements))


async def test_recomputed_when_the_clock_jumps():
    bench = Bench(inputs())
    await bench.planner.step()
    bench.wall += timedelta(hours=3)
    assert await bench.planner.step() is True


async def test_result_for_an_old_position_is_never_published():
    bench = Bench(inputs())
    bench.gate.clear()
    step = asyncio.create_task(bench.planner.step())
    await until(lambda: bench.calls)
    bench.current = inputs(OTHER)
    bench.gate.set()
    assert await step is False
    assert bench.planner.passes_at(QTH) is None and bench.planner.passes_at(OTHER) is None
    assert bench.changes == 0
    assert await bench.planner.step() is True
    assert bench.planner.passes_at(OTHER) == ["passaggi a 45.0"]
    assert bench.planner.passes_at(QTH) is None


async def test_one_computation_at_a_time_and_a_change_wakes_the_loop():
    bench = Bench(inputs())
    bench.gate.clear()
    task = asyncio.create_task(bench.planner.run())
    await until(lambda: bench.calls)
    for _ in range(5):
        bench.planner.wake()
        await asyncio.sleep(0.01)
    assert len(bench.calls) == 1
    bench.current = inputs(OTHER)
    bench.planner.wake()
    bench.gate.set()
    await until(lambda: bench.planner.passes_at(OTHER))
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert [call[0] for call in bench.calls] == [LAT, 45.0]
    assert bench.most == 1 and bench.changes == 1


async def test_failed_computation_does_not_stop_the_loop(caplog):
    bench = Bench(inputs())

    def broken(*_):
        raise RuntimeError(f"posizione {LAT}")

    bench.planner._compute = broken
    assert await bench.planner.step() is False
    assert "RuntimeError" in caplog.text and str(LAT) not in caplog.text


async def test_version_changes_at_every_result():
    bench = Bench(inputs())
    versions = [bench.planner.version]
    for _ in range(2):
        await bench.planner.step()
        versions.append(bench.planner.version)
        bench.advance(601)
    assert len(set(versions)) == 3


# --- Traccia a terra della ISS ---


def test_ground_track_covers_the_next_orbit_until_the_following_refresh():
    track = ground_track(ELEMENTS[ISS], START)
    times = [point["time"] for point in track]
    assert times[0] == START
    # Un'orbita dura 93 minuti e la traccia si ricalcola dopo 10.
    assert timedelta(minutes=103) <= times[-1] - START <= timedelta(minutes=110)
    assert max(b - a for a, b in pairwise(times)) <= timedelta(minutes=1)


def test_ground_track_matches_the_single_positions():
    track = ground_track(ELEMENTS[ISS], START)
    for point in (track[0], track[50], track[-1]):
        lat, lon = subpoint(ELEMENTS[ISS], point["time"])
        assert (point["lat"], point["lon"]) == pytest.approx((lat, lon), abs=0.006)
    assert all(abs(p["lat"]) < 53 and -180 <= p["lon"] <= 180 for p in track)


def test_ground_track_of_a_decayed_satellite_is_refused():
    with pytest.raises(ValueError, match="decaduto"):
        ground_track({**ELEMENTS[ISS], "BSTAR": "0.5"}, START + timedelta(days=400))


async def test_planner_gives_the_iss_track_even_without_a_position():
    bench = Bench(PassInputs((), {ISS: ELEMENTS[ISS]}))
    assert await bench.planner.step() is True
    assert bench.planner.iss_track[0]["time"] == START
    assert bench.calls == [] and bench.changes == 1


async def test_planner_without_iss_elements_has_no_track():
    bench = Bench(inputs(elements={SO50: ELEMENTS[SO50]}))
    assert await bench.planner.step() is True
    assert bench.planner.iss_track == []


async def test_unusable_iss_elements_do_not_stop_the_passes(caplog):
    bench = Bench(inputs(elements={ISS: {"OBJECT_NAME": "ISS"}}))
    assert await bench.planner.step() is True
    assert bench.planner.passes_at(QTH) and bench.planner.iss_track == []
    assert "Traccia della ISS" in caplog.text
