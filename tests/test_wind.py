from datetime import UTC, datetime

import httpx
import pytest

from storm_monitor.feeds import GridFeed
from storm_monitor.sources import air_map
from storm_monitor.sources.wind import INTERVAL_S, LATS, LONS, fetch_wind, parse_wind

NOW = int(datetime(2026, 12, 30, 17, tzinfo=UTC).timestamp())
COUNT = len(LATS) * len(LONS)


def reply(speed=20, origin=0, count=COUNT):
    current = {"time": NOW, "wind_speed_10m": speed, "wind_direction_10m": origin}
    return [{"current": current} for _ in range(count)]


def test_daily_requests_stay_in_the_free_plan():
    points = COUNT / INTERVAL_S + len(air_map.LATS) * len(air_map.LONS) / air_map.INTERVAL_S
    assert points * 86400 < 9000


@pytest.mark.parametrize(
    ("origin", "vector"), [(0, (0, -20)), (90, (-20, 0)), (180, (0, 20)), (270, (20, 0))]
)
def test_vectors_point_where_the_wind_goes(origin, vector):
    assert parse_wind(reply(origin=origin)).vectors[0] == pytest.approx(vector)


def test_a_missing_point_stays_missing():
    data = [*reply(speed=None, count=1), *reply(count=COUNT - 1)]
    assert parse_wind(data).vectors[0] is None


@pytest.mark.parametrize(
    "data",
    [{}, reply(count=3), [{}] * COUNT, reply(speed=-1), reply(speed=float("nan")),
     reply(origin=361), reply(speed="forte"), reply(speed=None)],
)  # fmt: skip
def test_bad_replies(data):
    with pytest.raises(ValueError):
        parse_wind(data)


async def test_one_request_asks_for_every_point():
    asked = []

    def answer(request):
        asked.append(request.url.params["latitude"].split(","))
        return httpx.Response(200, json=reply())

    feed = GridFeed("wind", INTERVAL_S, fetch_wind)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        await feed.refresh(client)
    assert [len(points) for points in asked] == [COUNT]
    assert feed.value.time == datetime.fromtimestamp(NOW, UTC)
