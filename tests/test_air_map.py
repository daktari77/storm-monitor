"""Mappa dell'aria: griglia, colori, orientamento e tentativi dopo un errore."""

import io
import json
from datetime import UTC, datetime

import httpx
import numpy as np
import pytest
from PIL import Image

from storm_monitor.feeds import GridFeed
from storm_monitor.sources.air_map import (
    INTERVAL_S,
    LATS,
    LONS,
    SCALE,
    fetch_air_map,
    parse_grid,
    render,
)

NOW = int(datetime(2026, 12, 30, 17, tzinfo=UTC).timestamp())
COUNT = len(LATS) * len(LONS)


def reply(values):
    return [{"current": {"time": NOW, "european_aqi": value}} for value in values]


def pixels(values):
    return np.asarray(Image.open(io.BytesIO(render(values))))


def rgb(colour):
    return tuple(bytes.fromhex(colour[1:]))


def test_daily_requests_stay_in_the_free_plan():
    assert COUNT * 86400 / INTERVAL_S < 6000


@pytest.mark.parametrize(("index", "colour"), [*SCALE, (300, SCALE[-1][1])])
def test_colours_follow_the_scale(index, colour):
    image = pixels(np.full((len(LATS), len(LONS)), float(index)))
    assert (image[..., :3] == rgb(colour)).all()
    assert (image[..., 3] == 255).all()


def test_north_is_up_and_east_is_right():
    values = np.zeros((len(LATS), len(LONS)))
    values[-1, -1] = 100
    image = pixels(values).astype(int)
    assert np.abs(image[0, -1, :3] - rgb(SCALE[-1][1])).max() < 20
    for corner in (image[0, 0], image[-1, 0], image[-1, -1]):
        assert tuple(corner[:3]) == rgb(SCALE[0][1])


def test_a_missing_point_leaves_a_hole():
    values, _ = parse_grid(reply([None] + [40] * (COUNT - 1)))
    image = pixels(values)
    assert image[-1, 0, 3] == 0
    assert image[0, 0, 3] == image[-1, -1, 3] == 255


@pytest.mark.parametrize(
    "data",
    [
        {},
        reply([40] * (COUNT - 1)),
        reply([None] * COUNT),
        reply([-1] * COUNT),
        reply([float("inf")] * COUNT),
        reply(["molto"] * COUNT),
        [{}] * COUNT,
    ],
)
def test_bad_replies(data):
    with pytest.raises(ValueError):
        parse_grid(data)


async def run(answer):
    feed = GridFeed("air_map", INTERVAL_S, fetch_air_map)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        await feed.refresh(client)
    return feed


async def test_one_request_asks_for_every_point():
    asked = []

    def answer(request):
        asked.append(request.url.params["latitude"].split(","))
        return httpx.Response(200, content=json.dumps(reply([40] * COUNT)))

    feed = await run(answer)
    assert [len(points) for points in asked] == [COUNT]
    assert feed.value.time == datetime.fromtimestamp(NOW, UTC)


async def test_waits_after_an_error_but_not_when_offline():
    def offline(request):
        raise httpx.ConnectError("senza rete", request=request)

    assert (await run(lambda _: httpx.Response(429))).next_delay_s() == INTERVAL_S
    assert (await run(offline)).next_delay_s() < 60
