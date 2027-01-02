import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from storm_monitor.sources import quakes
from storm_monitor.sources.quakes import (
    Quake,
    filter_quakes,
    locate,
    merge_quakes,
    parse_ingv,
    parse_usgs,
    strong_quake,
)

FIXTURES = Path(__file__).parent / "fixtures"
INGV = (FIXTURES / "ingv.txt").read_text()
USGS = json.loads((FIXTURES / "usgs.json").read_text())
HEADER = INGV.splitlines()[0]
NOW = datetime(2026, 12, 29, 20, 0, tzinfo=UTC)


def quake(id, lat=42.0, lon=12.0, magnitude=3.0, hours_ago=1.0):
    return Quake(id, NOW - timedelta(hours=hours_ago), lat, lon, 10.0, magnitude, "x")


def test_parse_ingv():
    rows = parse_ingv(INGV)
    assert len(rows) == 3
    assert rows[0] == Quake(
        "48430442",
        datetime(2026, 12, 29, 19, 35, 43, 600000, tzinfo=UTC),
        38.5878,
        13.4413,
        31.2,
        2.3,
        "Tirreno Meridionale [Mare]",
    )


def test_parse_usgs():
    rows = parse_usgs(USGS)
    assert len(rows) == 3
    assert rows[0] == Quake(
        "us7000u983",
        datetime.fromtimestamp(1798563713.715, UTC),
        -10.6589,
        164.8563,
        77.242,
        5.0,
        "103 km W of Lata, Solomon Islands",
    )


def test_empty_replies_are_valid():
    assert parse_ingv(HEADER + "\n") == []
    assert parse_usgs({"type": "FeatureCollection", "features": []}) == []


@pytest.mark.parametrize("text", ["", "<html>errore</html>", "Error 400: Bad Request"])
def test_ingv_rejects_wrong_reply(text):
    with pytest.raises(ValueError):
        parse_ingv(text)


@pytest.mark.parametrize(
    "data",
    [{}, [], None, {"features": []}, {"type": "FeatureCollection", "features": {}}],
)
def test_usgs_rejects_wrong_reply(data):
    with pytest.raises(ValueError):
        parse_usgs(data)


def test_ingv_skips_single_bad_row():
    good = INGV.splitlines()[1]
    no_magnitude = good.replace("|2.3|", "||")
    no_latitude = good.replace("|38.5878|", "||")
    text = f"{HEADER}\n{no_magnitude}\n{good}\n{no_latitude}\n123|2026-12-29T"
    assert [q.id for q in parse_ingv(text)] == ["48430442"]
    with pytest.raises(ValueError):
        parse_ingv(f"{HEADER}\n{no_magnitude}\n{no_latitude}")


def test_usgs_skips_single_bad_feature():
    good = USGS["features"][0]
    no_magnitude = {**good, "properties": {**good["properties"], "mag": None}}
    no_coordinates = {**good, "geometry": None}
    data = {**USGS, "features": [no_magnitude, good, no_coordinates, 7]}
    assert [q.id for q in parse_usgs(data)] == ["us7000u983"]
    with pytest.raises(ValueError):
        parse_usgs({**USGS, "features": [no_magnitude, no_coordinates]})


def test_merge_quakes():
    ingv = [
        quake("it", magnitude=2.0),
        quake("it-debole", magnitude=1.9),
        quake("it-bordo-so", lat=35.0, lon=6.0, hours_ago=2),
        quake("it-bordo-ne", lat=48.0, lon=19.0, hours_ago=3),
        quake("it-24h", hours_ago=24),
        quake("it-vecchio", hours_ago=24.01),
        quake("ingv-estero", lat=-21.0, lon=-173.0, magnitude=5.8),
    ]
    usgs = [
        quake("us", lat=34.99, magnitude=5.0, hours_ago=0.5),
        quake("us-debole", lat=34.99, magnitude=4.9),
        quake("us-italia", magnitude=5.5),
        quake("us-bordo", lat=48.0, lon=19.0, magnitude=5.5),
        quake("us-vecchio", lat=0.0, magnitude=6.0, hours_ago=25),
    ]
    merged = merge_quakes(ingv, usgs, NOW)
    assert [q.id for q in merged] == ["us", "it", "it-bordo-so", "it-bordo-ne", "it-24h"]


async def test_fetch_ingv_query_and_no_content():
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await quakes.fetch_ingv(client) == []
    url = seen[0]
    assert str(url).startswith("https://webservices.ingv.it/fdsnws/event/1/query?")
    assert url.params["format"] == "text" and url.params["minmag"] == "2"
    start = datetime.fromisoformat(url.params["starttime"]).replace(tzinfo=UTC)
    assert abs(datetime.now(UTC) - timedelta(hours=24) - start) < timedelta(minutes=1)


async def test_fetch_usgs():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json=USGS)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert len(await quakes.fetch_usgs(client)) == 3
    assert seen == ["https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson"]


def test_intervals():
    assert (quakes.INGV_INTERVAL_S, quakes.USGS_INTERVAL_S) == (120, 300)


ROME = (41.9, 12.5)


def at(lat, magnitude, minutes=10):
    return Quake(str(lat), NOW - timedelta(minutes=minutes), lat, 12.5, 10, magnitude, "x")


def test_located_quakes_are_filtered_by_magnitude_and_distance():
    located = locate([at(42.0, 2.1), at(43.0, 3.0), at(47.0, 5.0)], ROME)
    assert round(located[0]["distance_km"]) == 11 and located[0]["bearing_deg"] == 0

    def chosen(*wanted):
        return [q["lat"] for q in filter_quakes(located, *wanted)]

    assert chosen(2.0, 0) == [42.0, 43.0, 47.0]
    assert chosen(3.0, 0) == [43.0, 47.0]
    assert chosen(2.0, 200) == [42.0, 43.0]


def test_without_position_only_the_magnitude_counts():
    located = locate([at(42.0, 2.1), at(47.0, 5.0)], None)
    assert located[0]["distance_km"] is None
    assert [q["lat"] for q in filter_quakes(located, 3.0, 100)] == [47.0]
    assert strong_quake(located, NOW) is None


@pytest.mark.parametrize(
    ("lat", "magnitude", "minutes", "expected"),
    [
        (42.0, 4.0, 60, True),
        (42.0, 3.9, 10, False),
        (42.0, 4.0, 61, False),
        (45.0, 6.0, 10, False),  # circa 345 km
    ],
)
def test_strong_quake(lat, magnitude, minutes, expected):
    located = locate([at(lat, magnitude, minutes)], ROME)
    assert (strong_quake(located, NOW) is not None) is expected


def test_strongest_quake_wins_over_the_latest():
    located = locate([at(42.0, 4.1, 5), at(42.5, 5.2, 30)], ROME)
    assert strong_quake(located, NOW)["magnitude"] == 5.2
