"""Qualità dell'aria: fasce dell'indice, risposte guaste e posizione."""

import json
from datetime import UTC, datetime

import httpx
import pytest

from storm_monitor.sources.air_quality import AirSource, level_of, parse_air

NOW = int(datetime(2026, 12, 30, 17, tzinfo=UTC).timestamp())


def reply(**changes):
    current = {
        "time": NOW,
        "european_aqi": 40,
        "pm2_5": 12.9,
        "pm10": 17.8,
        "nitrogen_dioxide": 8.4,
        "ozone": 61.0,
    }
    return {"current": current | changes}


@pytest.mark.parametrize(
    ("aqi", "level"),
    [
        (0, "good"),
        (20, "good"),
        (21, "fair"),
        (40, "fair"),
        (60, "moderate"),
        (80, "poor"),
        (100, "very_poor"),
        (101, "extreme"),
    ],
)
def test_levels(aqi, level):
    assert level_of(aqi) == level


def test_a_missing_pollutant_does_not_hide_the_index():
    dated = parse_air(reply(ozone=None))
    assert (dated.value.aqi, dated.value.level, dated.value.ozone) == (40, "fair", None)
    assert dated.at == dated.value.time == datetime.fromtimestamp(NOW, UTC)


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        {"current": None},
        reply(european_aqi=None),
        reply(european_aqi=float("nan")),
        reply(european_aqi=-1),
        reply(pm10=-3),
        reply(pm2_5="molto"),
        reply(time=None),
    ],
)
def test_bad_replies(data):
    with pytest.raises(ValueError):
        parse_air(data)


async def test_asks_for_the_current_place():
    place = None
    asked = []

    def answer(request):
        asked.append((request.url.host, request.url.params["latitude"]))
        return httpx.Response(200, content=json.dumps(reply()))

    source = AirSource(lambda: place)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        assert await source.fetch(client) is None
        place = (41.5, 13.0)
        assert (await source.fetch(client)).value.aqi == 40
    assert asked == [("air-quality-api.open-meteo.com", "41.5")]
    assert source.is_current()
    place = (45.0, 9.0)
    assert not source.is_current()
