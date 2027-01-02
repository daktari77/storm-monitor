"""Meteo locale: pressione, previsioni e cambio di posizione."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from storm_monitor.sources.weather import Outlook, WeatherSource, parse_weather

NOW = int(datetime(2026, 12, 30, 17, 30, tzinfo=UTC).timestamp())


def reply(before=1010, now=1010, **hours):
    """Risposta con ore dalle 17 in poi; `hours` cambia valori: cape={2: 900}."""
    times = [NOW - 900 * i for i in range(12, -1, -1)]
    hourly = {"time": [NOW - 1800 + 3600 * i for i in range(16)]}
    for key in (
        "weather_code",
        "cape",
        "precipitation",
        "wind_gusts_10m",
        "temperature_2m",
        "wind_speed_10m",
        "wind_direction_10m",
    ):
        hourly[key] = [hours.get(key, {}).get(i, 0) for i in range(16)]
    return {
        "minutely_15": {"time": times, "pressure_msl": [before, *[1000.0] * 11, now]},
        "hourly": hourly,
    }


def at_hour(index):
    """Inizio dell'ora che finisce alla posizione `index`."""
    return datetime.fromtimestamp(NOW - 1800, UTC) + timedelta(hours=index - 1)


@pytest.mark.parametrize(
    ("before", "now", "change", "trend"),
    [
        (1023.7, 1021.2, -2.5, "falling"),
        (1010, 1011, 1.0, "rising"),
        (1010, 1010.9, 0.9, "steady"),
        (1010, 1009.1, -0.9, "steady"),
        (1010, 1009, -1.0, "falling"),
    ],
)
def test_trend_over_three_hours(before, now, change, trend):
    dated = parse_weather(reply(before, now))
    value = dated.value.pressure
    assert (value.hpa, value.change_hpa, value.trend) == (now, change, trend)
    assert dated.at == datetime.fromtimestamp(NOW, UTC)


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        {"minutely_15": {"time": [], "pressure_msl": []}},
        {"minutely_15": {"time": [NOW], "pressure_msl": [1010]}},
        reply(None, 1010),
        reply(1010, 0),
        reply(1010, float("nan")),
        {**reply(), "hourly": {}},
        {**reply(), "hourly": None},
        reply(wind_gusts_10m=dict.fromkeys(range(16))),
    ],
)
def test_bad_replies(data):
    with pytest.raises(ValueError):
        parse_weather(data)


START = datetime.fromtimestamp(NOW, UTC)


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        ({}, ()),
        ({"weather_code": {3: 95}}, (3,)),
        ({"cape": {4: 500}, "precipitation": {4: 0.5}}, (4,)),
        # Aria instabile senza pioggia, o pioggia senza instabilità: nessun avviso.
        ({"cape": {4: 3000}, "precipitation": {5: 9}}, ()),
        ({"weather_code": {2: None, 5: 99, 3: 96}}, (3,)),
        ({"wind_gusts_10m": {2: 49.9, 4: 60, 6: 55}}, (None, 4, 60)),
        # La prima raffica e il massimo restano distinti.
        ({"wind_gusts_10m": {1: 51, 9: 100.4, 10: 70}}, (None, 1, 51, 9, 100)),
        # L'ora già finita non conta; quella in corso sì.
        ({"weather_code": {0: 95}, "wind_gusts_10m": {0: 90}}, ()),
        ({"weather_code": {1: 95}}, (1,)),
        # Oltre 12 ore è presto per dirlo.
        ({"weather_code": {13: 95}}, (13,)),
        ({"weather_code": {14: 95}}, ()),
    ],
)
def test_outlook(hours, expected):
    storm, gust, kmh, peak, top = (*expected, *[None] * (5 - len(expected)))
    at = lambda index: None if index is None else at_hour(index)
    outlook = parse_weather(reply(**hours)).value.outlook(START)
    assert outlook == Outlook(at(storm), at(gust), kmh, at(peak), top)


def test_outlook_moves_on_without_new_data():
    data = reply(weather_code={1: 95, 4: 95}, wind_gusts_10m={1: 80})
    weather = parse_weather(data).value
    assert weather.outlook(START) == Outlook(at_hour(1), at_hour(1), 80)
    # Finita la prima ora restano solo i rischi successivi.
    assert weather.outlook(START + timedelta(minutes=30)) == Outlook(at_hour(4))
    assert weather.outlook(START + timedelta(hours=5)) == Outlook()


async def test_value_belongs_to_the_place_it_was_asked_for():
    place = None
    asked = []

    def answer(request):
        asked.append(request.url.params["latitude"])
        return httpx.Response(200, content=json.dumps(reply(1010, 1012)))

    source = WeatherSource(lambda: place)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        assert await source.fetch(client) is None
        assert asked == [] and not source.is_current()
        place = (41.5, 13.0)
        assert (await source.fetch(client)).value.pressure.trend == "rising"
        assert asked == ["41.5"] and source.is_current()
        place = (45.0, 9.0)
        assert not source.is_current()


def test_forecast_starts_from_the_current_hour():
    weather = parse_weather(
        reply(
            temperature_2m={0: 9.5, 1: 8},
            wind_speed_10m={0: 14},
            wind_direction_10m={0: 300},
            precipitation={1: 0.4, 2: None},
            wind_gusts_10m={1: 31.9},
        )
    ).value
    first, second, *_ = weather.forecast(START)
    # Pioggia e raffiche dell'ora che finisce, temperatura e vento del suo inizio.
    assert (first.start, first.rain_mm, first.gust_kmh) == (at_hour(1), 0.4, 31)
    assert (first.temperature_c, first.wind_kmh, first.wind_deg) == (9.5, 14, 300)
    assert (second.temperature_c, second.rain_mm) == (8, None)
    assert weather.forecast(START + timedelta(hours=1))[0] == second


def test_forecast_covers_at_most_24_hours():
    weather = parse_weather(reply()).value
    assert len(weather.forecast(START)) == 15
    long = replace(weather, hours=weather.hours * 3)
    assert len(long.forecast(START)) == 24
