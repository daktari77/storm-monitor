"""Rotte dei satelliti, nella vista del monitor e in quella della LAN."""

import asyncio
import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from storm_monitor import app as app_module
from storm_monitor.app import create_app
from storm_monitor.sources.satellites import Transmitter, parse_omm

CELESTRAK = json.loads((Path(__file__).parent / "fixtures" / "celestrak.json").read_text())
ISS, SO50, ESHAIL, MISSING = 25544, 27607, 43700, 99999
QTH = {"qth_lat": 41.5208, "qth_lon": 13.0417}


def fresh_elements():
    """Elementi con l'epoca di oggi: le prove non dipendono dalla data."""
    epoch = (datetime.now(UTC) - timedelta(hours=6)).replace(tzinfo=None).isoformat()
    return parse_omm([{**row, "EPOCH": epoch} for row in CELESTRAK])


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path, start_feeds=False)


@pytest.fixture
def monitor(app):
    return app.state.monitor


@pytest.fixture
def local(app):
    return TestClient(app, client=("127.0.0.1", 5000), base_url="http://localhost:8080")


@pytest.fixture
def lan(app):
    return TestClient(app, client=("192.168.1.50", 5000), base_url="http://monitor.lan:8080")


def configure(local, **changes):
    assert local.put("/api/settings", json=changes).status_code == 200


@pytest.fixture
def renders(monkeypatch):
    """Thread in cui si è serializzato ogni passaggio."""
    threads = []
    original = app_module._pass_view

    def spy(item):
        threads.append(threading.current_thread())
        return original(item)

    monkeypatch.setattr(app_module, "_pass_view", spy)
    return threads


def test_without_position(local):
    reply = local.get("/api/passes").json()
    assert (reply["status"], reply["passes"]) == ("no_qth", [])


def test_without_elements(local):
    configure(local, **QTH)
    assert local.get("/api/passes").json()["status"] == "no_elements"


async def test_passes_once_computed(local, monitor):
    configure(local, **QTH, satellites=[SO50])
    monitor.feeds["celestrak"].value = fresh_elements()
    monitor.feeds["satnogs"].value = {SO50: [Transmitter("FM", 145850000, 436795000, "FM")]}
    assert local.get("/api/passes").json()["status"] == "computing"
    before = local.get("/api/state").json()["passes"]
    await monitor.passes.step()
    assert local.get("/api/state").json()["passes"] != before

    reply = local.get("/api/passes")
    assert reply.headers["cache-control"] == "no-store"
    reply = reply.json()
    assert reply["status"] == "ready" and reply["elements_old"] is False
    assert [s["norad_id"] for s in reply["satellites"]] == [ISS, SO50]
    assert reply["satellites"][1] == {
        "norad_id": SO50,
        "name": "SAUDISAT 1C (SO-50)",
        "available": True,
        "elements_old": False,
        "transmitters": [
            {"description": "FM", "uplink_hz": 145850000, "downlink_hz": 436795000, "mode": "FM"}
        ],
    }
    assert {p["norad_id"] for p in reply["passes"]} == {ISS, SO50}
    first = reply["passes"][0]
    assert set(first) == {
        "norad_id",
        "name",
        "rise",
        "culmination",
        "set",
        "max_elevation",
        "rise_azimuth",
        "set_azimuth",
        "track",
    }
    rise = datetime.fromisoformat(first["rise"]).timestamp() * 1000
    assert first["track"][0][0] == pytest.approx(rise, abs=1)


async def test_missing_satellite_is_listed_without_errors(local, monitor):
    configure(local, **QTH, satellites=[MISSING])
    monitor.feeds["celestrak"].value = fresh_elements()
    await monitor.passes.step()
    reply = local.get("/api/passes").json()
    assert reply["status"] == "ready"
    assert reply["satellites"][1] == {
        "norad_id": MISSING,
        "name": f"NORAD {MISSING}",
        "available": False,
        "elements_old": False,
        "transmitters": [],
    }
    listed = local.get("/api/satellites").json()["satellites"]
    assert {"norad_id": MISSING, "name": f"NORAD {MISSING}", "available": False} in listed


async def test_only_missing_satellites_is_ready_with_no_passes(local, monitor):
    configure(local, **QTH)
    monitor.feeds["celestrak"].value = {SO50: fresh_elements()[SO50]}
    await monitor.passes.step()
    reply = local.get("/api/passes").json()
    assert (reply["status"], reply["passes"]) == ("ready", [])


async def test_old_elements(local, monitor):
    configure(local, **QTH)
    elements = fresh_elements()
    elements[ISS]["EPOCH"] = (datetime.now(UTC) - timedelta(days=8)).strftime(
        "%Y-%m-%dT%H:%M:%S.%f"
    )
    monitor.feeds["celestrak"].value = elements
    reply = local.get("/api/passes").json()
    assert reply["elements_old"] is True and reply["satellites"][0]["elements_old"] is True


async def test_new_position_hides_the_old_passes_at_once(local, monitor):
    configure(local, **QTH)
    monitor.feeds["celestrak"].value = fresh_elements()
    await monitor.passes.step()
    assert local.get("/api/passes").json()["passes"]
    configure(local, qth_lat=-30.0, qth_lon=150.0)
    reply = local.get("/api/passes").json()
    assert (reply["status"], reply["passes"]) == ("computing", [])


async def test_changed_selection_keeps_the_passes_still_valid(local, monitor):
    configure(local, **QTH, satellites=[SO50])
    monitor.feeds["celestrak"].value = fresh_elements()
    await monitor.passes.step()
    configure(local, satellites=[ESHAIL])
    reply = local.get("/api/passes").json()
    assert reply["status"] == "computing"
    assert {p["norad_id"] for p in reply["passes"]} == {ISS}


@pytest.mark.parametrize("position", [(41.5208, 13.0417), (41.4801, 12.9602)])
async def test_lan_passes_come_from_the_rounded_position(local, lan, monitor, position):
    configure(local, qth_lat=position[0], qth_lon=position[1])
    monitor.feeds["celestrak"].value = fresh_elements()
    await monitor.passes.step()

    def angles(client):
        return [
            [p[1:] for p in item["track"]] for item in client.get("/api/passes").json()["passes"]
        ]

    def expected(place):
        found = monitor.passes.passes_at(place)
        return [[[round(az, 2), round(el, 2), round(v, 3)] for _, az, el, v in p.track] for p in found]

    assert angles(lan) == expected((41.5, 13.0)) != expected(position)
    assert angles(local) == expected(position)
    assert "qth" not in lan.get("/api/passes").text
    text = lan.get("/api/state").text
    assert str(position[0]) not in text and str(position[1]) not in text


def test_selection_changes_only_from_the_monitor(lan):
    reply = lan.put("/api/settings", json={"satellites": [SO50]})
    assert reply.status_code == 403


async def test_group_is_sorted_by_name(lan, monitor):
    monitor.feeds["celestrak"].value = fresh_elements()
    listed = lan.get("/api/satellites").json()["satellites"]
    assert len(listed) == 6 and all(item["available"] for item in listed)
    names = [item["name"] for item in listed]
    assert names == sorted(names, key=str.casefold)


def test_group_not_yet_received(local):
    assert local.get("/api/satellites").json()["satellites"] == [
        {"norad_id": ISS, "name": "ISS (ZARYA)", "available": False}
    ]


async def test_reply_is_built_off_the_event_loop(app, local, monitor, monkeypatch):
    configure(local, **QTH)
    monitor.feeds["celestrak"].value = fresh_elements()
    await monitor.passes.step()
    started, released = threading.Event(), threading.Event()
    original = app_module._pass_view

    def slow(item):
        started.set()
        assert released.wait(5)
        return original(item)

    monkeypatch.setattr(app_module, "_pass_view", slow)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8080") as client:
        request = asyncio.create_task(client.get("/api/passes"))
        async with asyncio.timeout(5):
            while not started.is_set():
                await asyncio.sleep(0.005)
        # Con la risposta a metà il ciclo degli eventi è libero.
        assert not request.done()
        released.set()
        assert (await request).json()["status"] == "ready"


async def test_reply_is_built_once_per_version(local, monitor, renders):
    configure(local, **QTH)
    monitor.feeds["celestrak"].value = fresh_elements()
    await monitor.passes.step()
    first = local.get("/api/passes").text
    built = len(renders)
    assert built > 0
    assert local.get("/api/passes").text == first
    assert len(renders) == built

    monitor.passes._done_at -= 3600
    await monitor.passes.step()
    local.get("/api/passes")
    assert len(renders) > built


async def test_cached_reply_follows_what_changes_without_a_new_version(local, monitor):
    configure(local, **QTH)
    elements = fresh_elements()
    monitor.feeds["celestrak"].value = elements
    await monitor.passes.step()
    assert local.get("/api/passes").json()["satellites"][0]["transmitters"] == []

    monitor.feeds["satnogs"].value = {ISS: [Transmitter("FM", None, 145_800_000, "FM")]}
    assert len(local.get("/api/passes").json()["satellites"][0]["transmitters"]) == 1

    # Gli elementi invecchiano col solo passare del tempo.
    old = (datetime.now(UTC) - timedelta(days=8)).replace(tzinfo=None).isoformat()
    elements[ISS]["EPOCH"] = old
    assert local.get("/api/passes").json()["elements_old"] is True


async def test_cached_replies_of_lan_and_monitor_stay_apart(local, lan, monitor):
    configure(local, **QTH)
    monitor.feeds["celestrak"].value = fresh_elements()
    await monitor.passes.step()
    precise, rounded = local.get("/api/passes").text, lan.get("/api/passes").text
    assert precise != rounded
    assert (lan.get("/api/passes").text, local.get("/api/passes").text) == (rounded, precise)

    # Una nuova posizione non lascia in giro la copia precedente, per nessuno dei due.
    configure(local, qth_lat=-30.0, qth_lon=150.0)
    for client in (local, lan):
        reply = client.get("/api/passes").json()
        assert (reply["status"], reply["passes"]) == ("computing", [])


async def test_iss_track_needs_no_position(lan, monitor):
    assert lan.get("/api/iss").json() == {"track": [], "elements_old": False}
    monitor.feeds["celestrak"].value = fresh_elements()
    await monitor.passes.step()
    reply = lan.get("/api/iss")
    assert reply.headers["cache-control"] == "no-store"
    reply = reply.json()
    assert set(reply["track"][0]) == {"time", "lat", "lon"} and reply["elements_old"] is False
    age = datetime.now(UTC) - datetime.fromisoformat(reply["track"][0]["time"])
    assert timedelta(0) <= age < timedelta(minutes=1)
    assert lan.get("/api/passes").json()["status"] == "no_qth"


async def test_iss_track_with_old_elements_says_so(lan, monitor):
    elements = fresh_elements()
    elements[ISS]["EPOCH"] = (datetime.now(UTC) - timedelta(days=8)).strftime(
        "%Y-%m-%dT%H:%M:%S.%f"
    )
    monitor.feeds["celestrak"].value = elements
    await monitor.passes.step()
    reply = lan.get("/api/iss").json()
    assert reply["track"] and reply["elements_old"] is True
