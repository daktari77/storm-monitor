import httpx
import pytest

from storm_monitor.sources.aircraft import INTERVAL_S, MAX_AIRCRAFT, AircraftSource, parse_aircraft

PLANE = {
    "hex": "440219", "flight": "EJU62UD ", "r": "OE-IZJ", "t": "A320", "alt_baro": 34125,
    "gs": 397.1, "track": 296.31, "baro_rate": -960, "lat": 42.779, "lon": 10.2336, "seen_pos": 0.4,
}  # fmt: skip
HERE = (41.9, 12.5)


def test_units_are_metric():
    [plane] = parse_aircraft({"ac": [PLANE]}, HERE)
    assert (plane.flight, plane.type, plane.registration) == ("EJU62UD", "A320", "OE-IZJ")
    assert (plane.altitude_m, plane.speed_kmh, plane.climb_ms) == (10401, 735, -4.9)


@pytest.mark.parametrize(
    "changes",
    [{"alt_baro": "ground"}, {"lat": None}, {"lon": 999}, {"seen_pos": 61}, {"hex": None}],
)
def test_unusable_aircraft_are_skipped(changes):
    assert parse_aircraft({"ac": [{**PLANE, **changes}, None]}, HERE) == []


def test_missing_details_do_not_hide_the_aircraft():
    [plane] = parse_aircraft(
        {"ac": [{"hex": "440219", "lat": 42, "lon": 12, "gs": float("nan")}]}, HERE
    )
    assert plane.flight is plane.altitude_m is plane.speed_kmh is plane.track is None


@pytest.mark.parametrize("data", [[], {}, {"ac": None}])
def test_bad_replies(data):
    with pytest.raises(ValueError):
        parse_aircraft(data, HERE)


def test_crowded_sky_keeps_the_nearest():
    far = [{**PLANE, "hex": f"far{n}", "lat": 44.0} for n in range(MAX_AIRCRAFT)]
    planes = parse_aircraft({"ac": [*far, {**PLANE, "hex": "near", "lat": 41.9}]}, HERE)
    assert len(planes) == MAX_AIRCRAFT and planes[0].hex == "near"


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
        # Un errore isolato non svuota la mappa, e l'età resta quella dell'ultimo dato buono.
        view = await source.view()
        assert view["status"] == "ready" and len(asked) == 2
        assert view["age_s"] == INTERVAL_S
        now += 3 * INTERVAL_S
        view = await source.view()
        assert (view["status"], view["aircraft"]) == ("error", [])
        place, status = (45.0, 9.0), 200
        assert (await source.view())["status"] == "ready"
        assert asked[-1] == "/v2/point/45.00/9.00/160"


async def test_wake_skips_the_wait_only_after_an_error():
    now, online, asked = 100.0, False, 0

    def answer(request):
        nonlocal asked
        asked += 1
        if not online:
            # Una sveglia arrivata durante la richiesta vale per la prossima.
            if asked == 3:
                source.wake()
            raise httpx.ConnectError("")
        return httpx.Response(200, json={"ac": [PLANE]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        source = AircraftSource(client, lambda: HERE, clock=lambda: now)
        source.wake()
        for _ in range(3):
            await source.view()
            now += 1000
        now -= 1000
        online = True
        assert (await source.view())["status"] == "ready" and asked == 4
        source.wake()
        await source.view()
        assert asked == 4
