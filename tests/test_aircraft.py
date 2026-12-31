import httpx
import pytest

from storm_monitor.sources.aircraft import INTERVAL_S, AircraftSource, parse_aircraft

PLANE = {
    "hex": "440219", "flight": "EJU62UD ", "r": "OE-IZJ", "t": "A320", "alt_baro": 34125,
    "gs": 397.1, "track": 296.31, "baro_rate": -960, "lat": 42.779, "lon": 10.2336, "seen_pos": 0.4,
}  # fmt: skip


def test_units_are_metric():
    [plane] = parse_aircraft({"ac": [PLANE]})
    assert (plane.flight, plane.type, plane.registration) == ("EJU62UD", "A320", "OE-IZJ")
    assert (plane.altitude_m, plane.speed_kmh, plane.climb_ms) == (10401, 735, -4.9)


@pytest.mark.parametrize(
    "changes",
    [{"alt_baro": "ground"}, {"lat": None}, {"lon": 999}, {"seen_pos": 61}, {"hex": None}],
)
def test_unusable_aircraft_are_skipped(changes):
    assert parse_aircraft({"ac": [{**PLANE, **changes}, None]}) == []


def test_missing_details_do_not_hide_the_aircraft():
    [plane] = parse_aircraft({"ac": [{"hex": "440219", "lat": 42, "lon": 12, "gs": float("nan")}]})
    assert plane.flight is plane.altitude_m is plane.speed_kmh is plane.track is None


@pytest.mark.parametrize("data", [[], {}, {"ac": None}])
def test_bad_replies(data):
    with pytest.raises(ValueError):
        parse_aircraft(data)


async def test_one_request_per_interval_and_no_old_positions():
    now, place, status, asked = 100.0, None, 200, []

    def answer(request):
        asked.append(request.url.path)
        return httpx.Response(status, json={"ac": [PLANE]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        source = AircraftSource(client, lambda: place, clock=lambda: now)
        assert (await source.view())["status"] == "no_qth" and not asked
        place = (41.9, 12.5)
        assert len((await source.view())["aircraft"]) == 1
        await source.view()
        assert asked == ["/v2/point/41.90/12.50/160"]
        now += INTERVAL_S
        status = 500
        # Un errore isolato non svuota la mappa.
        assert (await source.view())["status"] == "ready" and len(asked) == 2
        now += 3 * INTERVAL_S
        view = await source.view()
        assert (view["status"], view["aircraft"]) == ("error", [])
        place, status = (45.0, 9.0), 200
        assert (await source.view())["status"] == "ready"
        assert asked[-1] == "/v2/point/45.00/9.00/160"
