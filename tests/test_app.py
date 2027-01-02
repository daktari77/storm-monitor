import asyncio
import contextlib
import json
import logging
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient

from storm_monitor import app as app_module
from storm_monitor.app import create_app, main_app
from storm_monitor.feeds import Dated
from storm_monitor.lightning.alarm import Strike
from storm_monitor.sources.air_map import AirMap
from storm_monitor.sources.air_quality import AirQuality
from storm_monitor.sources.quakes import Quake
from storm_monitor.sources.weather import Pressure, Weather
from storm_monitor.sources.wind import Wind

LOCAL = ("127.0.0.1", 5000)
LAN = ("192.168.1.50", 5000)
# TestClient non applica base_url ai WebSocket: serve l'indirizzo completo.
LOCAL_WS = "ws://localhost:8080/ws"
LAN_WS = "ws://monitor.lan:8080/ws"
QTH = {"qth_lat": 41.8958, "qth_lon": 12.4583}
STATIC = Path(app_module.__file__).parent / "static"


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path, start_feeds=False)


@pytest.fixture
def local(app):
    return TestClient(app, client=LOCAL, base_url="http://localhost:8080")


@pytest.fixture
def lan(app):
    return TestClient(app, client=LAN, base_url="http://monitor.lan:8080")


def make_quake(**changes):
    values = {
        "id": "ingv:1",
        "time": datetime.now(UTC) - timedelta(hours=1),
        "lat": 42.0,
        "lon": 13.0,
        "depth_km": 10.0,
        "magnitude": 3.1,
        "place": "<b>L'Aquila</b>",
    }
    return Quake(**{**values, **changes})


# --- Lettura e modifica -------------------------------------------------------


def test_lan_can_read_but_not_write(app):
    lan = TestClient(app, client=("192.168.1.50", 5000))
    assert lan.get("/api/state").status_code == 200
    assert lan.put("/api/settings", json={"volume": 10}).status_code == 403


def test_lan_with_local_host_header_cannot_write(app):
    lan = TestClient(app, client=LAN, base_url="http://localhost:8080")
    assert lan.put("/api/settings", json={"volume": 10}).status_code == 403


@pytest.mark.parametrize("header", ["X-Forwarded-For", "X-Real-IP", "Forwarded"])
def test_forwarded_header_does_not_bypass(app, header):
    lan = TestClient(app, client=LAN, base_url="http://localhost:8080")
    value = "for=127.0.0.1" if header == "Forwarded" else "127.0.0.1"
    reply = lan.put("/api/settings", json={"volume": 10}, headers={header: value})
    assert reply.status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example"},
        {"Host": "localhost.evil.example:8080"},
        {"Host": "192.168.1.10:8080"},
        {"Origin": "http://evil.example"},
        {"Origin": "http://localhost.evil.example"},
        {"Origin": "http://localhost@evil.example"},
        {"Origin": "null"},
        {"Origin": ""},
    ],
)
def test_foreign_host_or_origin_rejected(local, headers):
    assert local.put("/api/settings", json={"volume": 10}, headers=headers).status_code == 403
    assert local.get("/api/state").json()["settings"]["volume"] == 80


@pytest.mark.parametrize("client", ["127.0.0.1", "127.0.0.2", "::1", "::ffff:127.0.0.1"])
@pytest.mark.parametrize("host", ["localhost", "localhost:8080", "127.0.0.1:99", "[::1]:8080"])
def test_loopback_forms_are_local(app, client, host):
    local = TestClient(app, client=(client, 5000))
    headers = {"Host": host, "Origin": f"http://{host}"}
    assert local.put("/api/settings", json={"volume": 10}, headers=headers).status_code == 200


def test_local_update(local, tmp_path):
    reply = local.put("/api/settings", json={"volume": 10})
    assert reply.status_code == 200
    assert reply.json()["volume"] == 10
    assert local.get("/api/state").json()["settings"]["volume"] == 10
    assert json.loads((tmp_path / "settings.json").read_text())["volume"] == 10


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", ""])
def test_update_requires_json_content_type(local, content_type):
    reply = local.put(
        "/api/settings", content=b'{"volume": 10}', headers={"Content-Type": content_type}
    )
    assert reply.status_code == 415
    assert local.get("/api/state").json()["settings"]["volume"] == 80


# --- Errori di validazione ----------------------------------------------------


def test_invalid_update_is_422(local):
    before = local.get("/api/state").json()["settings"]
    reply = local.put("/api/settings", json={"alarm_km": 60})
    assert reply.status_code == 422
    assert reply.json()["detail"] == "La soglia di allarme non può superare quella di attenzione"
    assert local.get("/api/state").json()["settings"] == before


@pytest.mark.parametrize(
    ("changes", "label"),
    [
        ({"qth_lat": 941.8958, "qth_lon": 12.4583}, "Latitudine"),
        ({"qth_lat": 41.8958}, "Latitudine e longitudine"),
        ({"qth_lat": "41.8958", "qth_lon": 12.4583}, "Latitudine"),
        ({"night_start": "41.8958"}, "Inizio notte"),
        ({"41.8958": 1}, "Campo sconosciuto"),
        ({"satellites": [41.8958]}, "Satelliti"),
        ({"air_limit": 418958}, "Soglia dell'aria"),
    ],
)
def test_422_names_the_field_and_hides_the_values(local, caplog, changes, label):
    caplog.set_level(logging.DEBUG)
    reply = local.put("/api/settings", json=changes)
    assert reply.status_code == 422
    assert reply.json()["detail"].startswith(label)
    assert "8958" not in reply.text
    own_logs = [r.getMessage() for r in caplog.records if r.name.startswith("storm_monitor")]
    assert "8958" not in "".join(own_logs)


@pytest.mark.parametrize("body", [b"{41.8958", b"[41.8958]", b"\xff", b"", b"[" * 100_000])
def test_unreadable_body_is_422_without_echo(local, body):
    reply = local.put("/api/settings", content=body, headers={"Content-Type": "application/json"})
    assert reply.status_code == 422
    assert "8958" not in reply.text


def test_default_validation_handler_does_not_echo(app, local):
    @app.get("/prova")
    def prova(qth_lat: int) -> None: ...

    reply = local.get("/prova", params={"qth_lat": "41.8958"})
    assert reply.status_code == 422
    assert reply.json() == {"detail": "Latitudine: valore non valido (da -90 a 90)"}


def test_write_failure_is_reported(app, local, monkeypatch):
    def fail(_changes):
        raise OSError("/percorso/segreto")

    monkeypatch.setattr(app.state.monitor.store, "update", fail)
    reply = local.put("/api/settings", json={"volume": 10})
    assert reply.status_code == 500
    assert reply.json() == {"detail": "Impostazioni non salvate: errore di scrittura"}


# --- Posizione ----------------------------------------------------------------


def test_lan_state_hides_precise_qth(local, lan):
    assert local.put("/api/settings", json=QTH).status_code == 200

    own = local.get("/api/state").json()
    assert (own["settings"]["qth_lat"], own["settings"]["qth_lon"]) == (41.8958, 12.4583)
    assert own["locator"] == "JN61fv"
    assert own["editable"] is True

    reply = lan.get("/api/state")
    seen = reply.json()
    assert (seen["settings"]["qth_lat"], seen["settings"]["qth_lon"]) == (41.9, 12.5)
    assert seen["locator"] == "JN61"
    assert seen["editable"] is False
    assert "8958" not in reply.text


def test_callsign_is_shown_only_on_the_monitor(local, lan):
    assert local.put("/api/settings", json={"callsign": "IU0XYZ/P"}).status_code == 200
    assert local.get("/api/state").json()["settings"]["callsign"] == "IU0XYZ/P"

    assert "IU0XYZ" not in lan.get("/api/state").text
    with lan.websocket_connect(LAN_WS) as socket:
        assert "IU0XYZ" not in socket.receive_text()

    assert local.put("/api/settings", json={"callsign": ""}).json()["callsign"] == ""


@pytest.mark.parametrize("value", ["iu0xyz", "IU0 XYZ", "IU0XYZ\n", "A" * 13, "<B>", None])
def test_invalid_callsign_is_refused(local, value):
    reply = local.put("/api/settings", json={"callsign": value})
    assert reply.status_code == 422
    assert "Nominativo" in reply.json()["detail"]
    assert local.get("/api/state").json()["settings"]["callsign"] == ""


def test_foreign_host_on_loopback_gets_the_reduced_state(app, local):
    local.put("/api/settings", json=QTH)
    rebound = TestClient(app, client=LOCAL, base_url="http://evil.example")
    seen = rebound.get("/api/state").json()
    assert seen["settings"]["qth_lat"] == 41.9
    assert seen["editable"] is False


def test_lan_websocket_hides_precise_qth(local, lan):
    local.put("/api/settings", json=QTH)
    with lan.websocket_connect(LAN_WS) as socket:
        text = socket.receive_text()
    assert json.loads(text)["settings"]["qth_lat"] == 41.9
    assert json.loads(text)["editable"] is False
    assert "8958" not in text and "JN61fv" not in text


def test_no_automatic_documentation(local):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert local.get(path).status_code == 404


# --- Stato --------------------------------------------------------------------


def test_initial_state(local):
    state = local.get("/api/state").json()
    lightning = state["lightning"]
    assert (lightning["display"], lightning["level"]) == ("unavailable", 0)
    assert lightning["source_ok"] is False and lightning["strikes"] == []
    assert state["quakes"] == []
    assert state["clock_synced"] is None
    assert state["locator"] is None
    assert isinstance(state["night"], bool)
    assert datetime.fromisoformat(state["server_time"]).tzinfo is not None
    assert set(state["feeds"]) == {
        "ingv",
        "weather_alert",
        "usgs",
        "wwv",
        "xray",
        "kp_forecast",
        "ssn",
        "weather",
        "air",
        "air_map",
        "wind",
        "dpc",
        "rainviewer",
        "celestrak",
        "satnogs",
    }
    assert state["feeds"]["ingv"] == {
        "updated_at": None,
        "data_at": None,
        "stale": True,
        "error": None,
    }


def test_state_combines_the_feeds(app, local):
    feeds = app.state.monitor.feeds
    feeds["ingv"].value = [make_quake()]
    feeds["usgs"].value = [make_quake(id="usgs:1", lat=-20.0, lon=-70.0, magnitude=6.0)]
    feeds["wwv"].value = {"sfi": 150, "a_index": 8, "k_index": 2.0}
    feeds["kp_forecast"].value = [(datetime(2026, 12, 29, tzinfo=UTC), 3.0)]
    state = local.get("/api/state").json()
    assert {q["id"] for q in state["quakes"]} == {"ingv:1", "usgs:1"}
    assert state["quakes"][0]["place"] == "<b>L'Aquila</b>"
    assert state["space_weather"]["sfi"] == 150
    assert state["space_weather"]["kp_forecast"] == [["2026-12-29T00:00:00+00:00", 3.0]]


def test_local_weather_is_shown_only_if_current_and_for_this_place(app, local, monkeypatch):
    monitor = app.state.monitor
    feed = monitor.feeds["weather"]
    feed.value = Weather(Pressure(1021.2, -2.5, "falling"), ())
    shown = lambda: local.get("/api/state").json()["pressure"]
    assert shown() is None
    feed._updated_mono = feed._clock()
    assert shown() is None
    monkeypatch.setattr(monitor._weather, "is_current", lambda: True)
    assert shown() == {"hpa": 1021.2, "change_hpa": -2.5, "trend": "falling"}
    feed._updated_mono -= 3 * feed.interval_s + 1
    assert shown() is None


def test_air_is_shown_only_if_current_and_for_this_place(app, local, monkeypatch):
    monitor = app.state.monitor
    feed = monitor.feeds["air"]
    at = datetime(2026, 12, 30, 17, tzinfo=UTC)
    feed.value = AirQuality(40, "fair", 12.9, 17.8, None, 61.0, at)
    shown = lambda: local.get("/api/state").json()["air"]
    feed._updated_mono = feed._clock()
    assert shown() is None
    monkeypatch.setattr(monitor._air, "is_current", lambda: True)
    assert (shown()["aqi"], shown()["level"], shown()["nitrogen_dioxide"]) == (40, "fair", None)
    feed._updated_mono -= 3 * feed.interval_s + 1
    assert shown() is None


def test_air_map_is_shown_until_it_is_old(app, local, lan):
    feed = app.state.monitor.feeds["air_map"]
    assert local.get("/api/state").json()["air_map"] is None
    feed.value = AirMap(b"png", datetime(2026, 12, 30, 17, tzinfo=UTC))
    feed._updated_mono = feed._clock()
    shown = local.get("/api/state").json()["air_map"]
    assert shown["bounds"] == [36.0, 6, 47.9, 19]
    assert lan.get(shown["url"]).content == b"png"
    assert local.get("/api/air/1.png").status_code == 404
    feed._updated_mono -= 3 * feed.interval_s + 1
    assert local.get("/api/state").json()["air_map"] is None


def test_wind_is_shown_until_it_is_old(app, local):
    feed = app.state.monitor.feeds["wind"]
    assert local.get("/api/state").json()["wind"] is None
    feed.value = Wind([(1.5, -2.0), None], datetime(2026, 12, 30, 17, tzinfo=UTC))
    feed._updated_mono = feed._clock()
    shown = local.get("/api/state").json()["wind"]
    assert (shown["rows"], shown["columns"]) == (11, 11)
    assert shown["vectors"] == [[1.5, -2.0], None]
    feed._updated_mono -= 3 * feed.interval_s + 1
    assert local.get("/api/state").json()["wind"] is None


@pytest.mark.parametrize("name", ["weather", "air"])
def test_only_a_new_place_wakes_the_local_weather(app, local, name):
    wake = app.state.monitor.feeds[name]._wake
    local.put("/api/settings", json={"volume": 30})
    assert not wake.is_set()
    local.put("/api/settings", json=QTH)
    assert wake.is_set()
    wake.clear()
    local.put("/api/settings", json=QTH | {"attention_km": 90})
    assert not wake.is_set()


def test_state_never_contains_nan(app, local):
    feeds = app.state.monitor.feeds
    feeds["ingv"].value = [make_quake(depth_km=float("nan"))]
    feeds["wwv"].value = {"sfi": 150, "a_index": 8, "k_index": float("inf")}
    text = local.get("/api/state").text

    def refuse(name):
        raise AssertionError(name)

    state = json.loads(text, parse_constant=refuse)
    assert state["quakes"][0]["depth_km"] is None
    assert state["space_weather"]["k_index"] is None


def test_state_estimates_the_bands(app, local):
    assert local.get("/api/state").json()["bands"] is None
    wwv = app.state.monitor.feeds["wwv"]
    wwv.value = {"sfi": 142, "a_index": 8, "k_index": 2.33}
    assert local.get("/api/state").json()["bands"]["30-20"] == {"day": "good", "night": "good"}
    wwv.value = {"sfi": 142, "a_index": 8, "k_index": None}
    assert local.get("/api/state").json()["bands"] is None


async def test_frozen_bulletin_is_old_and_gives_no_estimate(app, monkeypatch):
    monitor = app.state.monitor
    issued = datetime.now(UTC) - timedelta(hours=10)
    text = (Path(__file__).parent / "fixtures" / "wwv.txt").read_text()
    text = re.sub(r"(?<=:Issued: ).*(?= UTC)", issued.strftime("%Y %b %d %H%M"), text)

    def state():
        return json.loads(monitor.render(precise=True))

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, text=text))
    ) as client:
        assert await monitor.feeds["wwv"].refresh(client)
    # Senza ora sincronizzata vale solo lo scaricamento, appena riuscito.
    for synced in (None, False):
        monitor.clock_synced = synced
        assert state()["feeds"]["wwv"]["stale"] is False and state()["bands"] is not None
    monitor.clock_synced = True
    now = state()
    assert now["feeds"]["wwv"]["stale"] is True and now["bands"] is None
    assert now["feeds"]["wwv"]["data_at"] == issued.replace(second=0, microsecond=0).isoformat()
    assert now["space_weather"]["sfi"] == 105


def test_night_follows_the_settings(local):
    local.put("/api/settings", json={"night_start": "00:00", "night_end": "23:59"})
    now = datetime.now().astimezone()
    if (now.hour, now.minute) != (23, 59):
        assert local.get("/api/state").json()["night"] is True
    local.put("/api/settings", json={"night_start": "00:00", "night_end": "00:00"})
    assert local.get("/api/state").json()["night"] is False


# --- WebSocket ----------------------------------------------------------------


def test_websocket_sends_state_and_changes(local):
    with local.websocket_connect(LOCAL_WS, headers={"Origin": "http://localhost:8080"}) as socket:
        first = socket.receive_json()
        assert first["settings"]["volume"] == 80
        assert first["editable"] is True
        local.put("/api/settings", json={"volume": 10})
        assert socket.receive_json()["settings"]["volume"] == 10


@pytest.mark.parametrize(
    "origin", ["http://evil.example", "http://monitor.lan:9999", "null", "http://monitor.lan"]
)
def test_websocket_rejects_foreign_origin(lan, origin):
    with (
        pytest.raises(WebSocketDisconnect),
        lan.websocket_connect(LAN_WS, headers={"Origin": origin}),
    ):
        pass


def test_websocket_accepts_its_own_origin(lan):
    with lan.websocket_connect(LAN_WS, headers={"Origin": "http://monitor.lan:8080"}) as socket:
        assert socket.receive_json()["editable"] is False


class FakeSocket:
    """Client WebSocket minimo: può restare bloccato in invio."""

    def __init__(self, blocked=False):
        self.blocked = blocked
        self.sent = []
        self.closed = False
        self.gone = asyncio.Event()

    async def send_text(self, text):
        if self.blocked:
            await asyncio.Event().wait()
        self.sent.append(json.loads(text))

    async def receive(self):
        await self.gone.wait()
        return {"type": "websocket.disconnect"}

    async def close(self, code=1000):
        self.closed = True


async def until(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.005)


async def test_slow_client_does_not_block_the_others(app, monkeypatch):
    monkeypatch.setattr(app_module, "SEND_TIMEOUT_S", 0.1)
    monitor = app.state.monitor
    slow, fast = FakeSocket(blocked=True), FakeSocket()
    tasks = [asyncio.create_task(monitor.stream(s, precise=False)) for s in (slow, fast)]
    await until(lambda: fast.sent)
    monitor.notify()
    await until(lambda: len(fast.sent) == 2)
    assert slow.sent == []

    await until(lambda: slow.closed and tasks[0].done())
    fast.gone.set()
    async with asyncio.timeout(2):
        await asyncio.gather(*tasks)
    assert not monitor.listeners


async def test_state_is_repeated_without_changes(app, monkeypatch):
    monkeypatch.setattr(app_module, "HEARTBEAT_S", 0.02)
    socket = FakeSocket()
    task = asyncio.create_task(app.state.monitor.stream(socket, precise=False))
    await until(lambda: len(socket.sent) >= 3)
    socket.gone.set()
    async with asyncio.timeout(2):
        await task


def test_heartbeat_is_at_most_five_seconds():
    assert app_module.HEARTBEAT_S <= 5


# --- Avvio, arresto, orologio -------------------------------------------------


def test_feeds_run_during_the_lifespan_and_stop_cleanly(tmp_path, monkeypatch):
    events = []

    async def fake_run(self, client, on_change):
        events.append(("start", self.name))
        on_change()
        try:
            await asyncio.Event().wait()
        finally:
            events.append(("stop", self.name, client.is_closed))

    async def fake_clock():
        return False

    monkeypatch.setattr(app_module.Feed, "run", fake_run)
    monkeypatch.setattr(app_module, "read_clock_synced", fake_clock)
    app = create_app(tmp_path)
    with TestClient(app, client=LOCAL, base_url="http://localhost") as client:
        assert client.get("/api/state").json()["clock_synced"] is False
    names = set(app.state.monitor.feeds)
    assert {e[1] for e in events if e[0] == "start"} == names
    assert {e[1:] for e in events if e[0] == "stop"} == {(name, False) for name in names}


class Exits:
    """Al posto della fine del processo: conta le richieste."""

    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1


def quiet_background(monkeypatch):
    """Attività di fondo ferme e senza rete; ogni prova ne rompe una sola."""

    async def idle(*_args):
        await asyncio.Event().wait()

    monkeypatch.setattr(app_module.Feed, "run", idle)
    monkeypatch.setattr(app_module.PassPlanner, "run", idle)
    monkeypatch.setattr(app_module.AlarmService, "run", idle)
    monkeypatch.setattr(app_module.Monitor, "watch_clock", idle)


@pytest.mark.parametrize(
    ("owner", "method"),
    [
        ("Feed", "run"),
        ("PassPlanner", "run"),
        ("AlarmService", "run"),
        ("Monitor", "watch_clock"),
    ],
)
@pytest.mark.parametrize("outcome", ["error", "return", "stray cancel"])
async def test_dead_background_task_ends_the_process(
    tmp_path, monkeypatch, caplog, owner, method, outcome
):
    quiet_background(monkeypatch)

    async def broken(*_args):
        if outcome == "error":
            raise KeyError("token-987654 lat 41.123")
        if outcome == "stray cancel":
            raise asyncio.CancelledError

    monkeypatch.setattr(getattr(app_module, owner), method, broken)
    exits = Exits()
    monitor = create_app(tmp_path, terminate=exits).state.monitor
    async with monitor.running():
        await until(lambda: exits.calls)
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and "terminata" in errors[0].getMessage()
    assert "987654" not in caplog.text and "41.123" not in caplog.text
    if outcome == "error":
        assert "KeyError" in errors[0].getMessage() and "test_app.py" in errors[0].getMessage()


async def test_error_inside_the_alarm_service_ends_the_process(tmp_path, monkeypatch):
    exits = Exits()

    async def idle(*_args):
        await asyncio.Event().wait()

    async def broken(_self):
        raise RuntimeError

    monkeypatch.setattr(app_module.Feed, "run", idle)
    monkeypatch.setattr(app_module.Monitor, "watch_clock", idle)
    monkeypatch.setattr(app_module.AlarmService, "_run_outbox", broken)
    monitor = create_app(tmp_path, terminate=exits, sound=FakeSound()).state.monitor
    async with monitor.running():
        await until(lambda: exits.calls)


async def test_normal_shutdown_does_not_end_the_process(tmp_path, monkeypatch, caplog):
    quiet_background(monkeypatch)
    exits = Exits()
    monitor = create_app(tmp_path, terminate=exits).state.monitor
    async with monitor.running():
        await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert exits.calls == 0
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("error", [KeyError, RuntimeError])
async def test_state_that_cannot_be_built_ends_the_process(tmp_path, monkeypatch, caplog, error):
    exits = Exits()
    monitor = create_app(tmp_path, start_feeds=False, terminate=exits).state.monitor

    def broken(**_kwargs):
        raise error("lat 41.123")

    monkeypatch.setattr(monitor, "render", broken)
    async with asyncio.timeout(2):
        await monitor.stream(FakeSocket(), precise=True)
    assert exits.calls == 1 and not monitor.listeners
    assert error.__name__ in caplog.text and "41.123" not in caplog.text


@pytest.mark.parametrize("when", ["0001-01-01T00:00:00", "9999-12-31T23:59:59"])
@pytest.mark.parametrize("skip_parser", [False, True])
async def test_absurd_data_times_never_stop_the_lightning_watch(tmp_path, when, skip_parser):
    """Una data assurda rende vecchia la sua fonte e non tocca il resto del servizio."""
    exits = Exits()
    monitor = create_app(tmp_path, start_feeds=False, terminate=exits).state.monitor
    monitor.clock_synced = True
    replies = {
        "ssn": [{"Obsdate": when, "swpc_ssn": 5}],
        "xray": [{"time_tag": when, "energy": "0.1-0.8nm", "flux": 1e-6}],
        "kp_forecast": [{"time_tag": when, "kp": 2, "observed": "predicted"}],
        "wwv": None,
    }
    at = datetime.fromisoformat(when).replace(tzinfo=UTC)
    values = {"ssn": 5, "xray": "C1.0", "kp_forecast": [(at, 2.0)]}
    values["wwv"] = {"sfi": 105, "a_index": 6, "k_index": 3.0}
    wwv = (Path(__file__).parent / "fixtures" / "wwv.txt").read_text()
    wwv = wwv.replace("2026 Dec 29", at.strftime("%Y").zfill(4) + " Dec 31")
    for name, reply in replies.items():
        feed = monitor.feeds[name]
        if skip_parser:
            # Seconda difesa: la data è arrivata fin qui nonostante i controlli.
            async def fetch(_client, value=values[name]):
                return Dated(value, at, at, at)

            feed._fetch = fetch
        text = wwv if reply is None else json.dumps(reply)
        transport = httpx.MockTransport(lambda _request, text=text: httpx.Response(200, text=text))
        async with httpx.AsyncClient(transport=transport) as client:
            assert await feed.refresh(client) is skip_parser

    socket = FakeSocket()
    task = asyncio.create_task(monitor.stream(socket, precise=True))
    await until(lambda: socket.sent or task.done())
    assert exits.calls == 0 and socket.sent
    state = socket.sent[0]
    assert state["lightning"]["display"] and state["bands"] is None
    for name in replies:
        assert state["feeds"][name]["stale"] is True
        assert bool(state["feeds"][name]["error"]) is not skip_parser
    socket.gone.set()
    await task


async def test_an_epoch_that_cannot_be_judged_makes_only_its_satellite_old(tmp_path):
    exits = Exits()
    monitor = create_app(tmp_path, start_feeds=False, terminate=exits).state.monitor
    monitor.feeds["celestrak"].value = {25544: {"OBJECT_NAME": "ISS", "EPOCH": "1-01-01T00:00:00"}}
    state = json.loads(monitor.render(precise=True))
    assert state["lightning"]["display"]
    reply = json.loads(await monitor.passes_text(precise=True))
    [iss] = [s for s in reply["satellites"] if s["norad_id"] == 25544]
    assert iss["elements_old"] is True


async def test_client_connection_errors_do_not_end_the_process(tmp_path):
    exits = Exits()
    monitor = create_app(tmp_path, start_feeds=False, terminate=exits).state.monitor
    socket = FakeSocket()

    async def broken(_text):
        raise RuntimeError

    socket.send_text = broken
    await monitor.stream(socket, precise=False)
    assert exits.calls == 0


def test_the_process_ends_with_an_error_code():
    code = "from storm_monitor.app import terminate_process; terminate_process()"
    done = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True)
    assert (done.returncode, done.stderr) == (1, b"")


class FakeProcess:
    def __init__(self, output, hang=False):
        self.output, self.hang = output, hang
        self.returncode = None
        self.killed = False

    async def communicate(self):
        if self.hang:
            await asyncio.Event().wait()
        self.returncode = 0
        return self.output, None

    def kill(self):
        self.killed = True

    async def wait(self):
        self.returncode = -9


@pytest.mark.parametrize(
    ("output", "expected"),
    [(b"NTPSynchronized=yes\n", True), (b"NTPSynchronized=no\n", False), (b"", None)],
)
async def test_clock_synced_values(monkeypatch, output, expected):
    async def spawn(*args, **_kwargs):
        assert args == ("timedatectl", "show", "-p", "NTPSynchronized")
        return FakeProcess(output)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    assert await app_module.read_clock_synced() is expected


async def test_clock_synced_is_none_when_unreadable(monkeypatch):
    async def missing(*_args, **_kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", missing)
    assert await app_module.read_clock_synced() is None


async def test_stuck_timedatectl_is_killed(monkeypatch):
    process = FakeProcess(b"", hang=True)

    async def spawn(*_args, **_kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(app_module, "CLOCK_TIMEOUT_S", 0.02)
    assert await app_module.read_clock_synced() is None
    assert process.killed


def test_main_app_uses_the_systemd_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path / "stato"))
    app = main_app()
    app.state.monitor.store.update({"volume": 10})
    assert (tmp_path / "stato" / "settings.json").exists()


def test_main_app_falls_back_to_data(tmp_path, monkeypatch):
    monkeypatch.delenv("STATE_DIRECTORY", raising=False)
    monkeypatch.chdir(tmp_path)
    main_app().state.monitor.store.update({"volume": 10})
    assert (tmp_path / "data" / "settings.json").exists()


# --- Pagina -------------------------------------------------------------------


def test_no_external_assets():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.findall(r"""(?:src|href)\s*=\s*["']?\s*(?:https?:)?//""", html, re.IGNORECASE)
    for path in [*(STATIC / "css").glob("*.css"), *(STATIC / "vendor").rglob("*.css")]:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"(?:url\(|@import)\s*[\"']?(?:https?:)?//", text), path


def test_scripts_never_write_html():
    for path in (STATIC / "js").glob("*.js"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", text), path


def test_every_referenced_asset_is_served(lan):
    page = lan.get("/")
    assert page.status_code == 200
    assets = re.findall(r'(?:src|href)="(/[^"]+)"', page.text)
    assert assets
    for asset in assets:
        assert lan.get(asset).status_code == 200, asset


def test_basemap_is_complete_and_small():
    files = {path.name: path for path in (STATIC / "basemap").glob("*.geojson")}
    assert set(files) == {"land.geojson", "lines.geojson", "cities.geojson", "world.geojson"}
    assert sum(path.stat().st_size for path in files.values()) < 3_000_000
    cities = json.loads(files["cities.geojson"].read_text(encoding="utf-8"))["features"]
    assert "Roma" in {city["properties"]["name"] for city in cities}


class BrokenSocket(FakeSocket):
    """Client sparito: l'invio fallisce come fa Starlette."""

    async def send_text(self, text):
        raise WebSocketDisconnect(1006)


async def test_failed_send_closes_the_stream_quietly(app):
    monitor = app.state.monitor
    async with asyncio.timeout(2):
        await monitor.stream(BrokenSocket(), precise=False)
    assert not monitor.listeners


# --- Allarme fulmini ----------------------------------------------------------


class FakeSound:
    error = None

    def __init__(self):
        self.played = []

    def play(self, name, volume):
        self.played.append((name, volume))

    def stop(self, name):
        pass

    async def close(self):
        pass


class NearbyStorm:
    """Fonte con un fulmine a nord del QTH appena il servizio parte."""

    delay_s = 0
    covered_until = None

    async def run(self, on_strike, on_status):
        on_status(True)
        on_strike(Strike(QTH["qth_lat"] + 0.1, QTH["qth_lon"]))
        await asyncio.Event().wait()


@pytest.fixture
def quiet(tmp_path, monkeypatch):
    """Applicazione senza suoni, con il QTH impostato e le fonti spente."""
    monkeypatch.setattr(app_module.Monitor, "running", _only_alarm)
    app = create_app(tmp_path, source=NearbyStorm(), sound=FakeSound())
    app.state.monitor.store.update(QTH)
    return app


@contextlib.asynccontextmanager
async def _only_alarm(self):
    task = asyncio.create_task(self.alarm.run())
    await asyncio.sleep(0.05)
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


ALARM_ROUTES = ["/api/alarm/silence", "/api/alarm/test", "/api/notify/test", "/api/power-off"]


@pytest.mark.parametrize("route", ALARM_ROUTES)
def test_alarm_routes_only_from_the_monitor(lan, local, route):
    assert lan.post(route, json={}).status_code == 403
    assert local.post(route, content="{}").status_code == 415
    evil = {"Origin": "http://evil.example"}
    assert local.post(route, json={}, headers=evil).status_code == 403


def test_real_alarm_through_the_api(quiet):
    with TestClient(quiet, client=LOCAL, base_url="http://localhost") as local:
        lightning = local.get("/api/state").json()["lightning"]
        assert lightning["display"] == "alarm"
        assert lightning["last_distance_km"] == pytest.approx(11.1, abs=0.1)
        assert local.post("/api/alarm/test", json={}).status_code == 409
        assert local.post("/api/alarm/silence", json={"id": "altro"}).status_code == 409
        assert local.post("/api/alarm/silence", json={"id": lightning["id"]}).status_code == 200
        assert local.get("/api/state").json()["lightning"]["silenced"] is True

        lan = TestClient(quiet, client=LAN, base_url="http://monitor.lan")
        text = lan.get("/api/state").text
        seen = json.loads(text)["lightning"]
        assert seen["display"] == "alarm"
        assert seen["last_distance_km"] != lightning["last_distance_km"]
        assert str(QTH["qth_lat"]) not in text and str(QTH["qth_lon"]) not in text


def test_mute_alarm_is_reported_on_every_view(quiet):
    quiet.state.monitor.store.update({"volume": 0})
    with TestClient(quiet, client=LOCAL, base_url="http://localhost") as local:
        lan = TestClient(quiet, client=LAN, base_url="http://monitor.lan")
        for view in (local, lan):
            sound = view.get("/api/state").json()["lightning"]["sound"]
            assert sound == {"error": None, "problem": "off"}


def test_drill_through_the_api(tmp_path):
    app = create_app(tmp_path, start_feeds=False, sound=FakeSound())
    local = TestClient(app, client=LOCAL, base_url="http://localhost")
    reply = local.post("/api/alarm/test", json={})
    assert reply.status_code == 409 and "posizione" in reply.json()["detail"]
    local.put("/api/settings", json=QTH)
    assert local.post("/api/alarm/test", json={}).status_code == 200
    assert local.get("/api/state").json()["lightning"]["drill"] is True
    assert local.post("/api/alarm/test", json={}).status_code == 409


def test_power_off_through_the_api(local, monkeypatch):
    asked = []

    async def fake():
        asked.append(True)

    assert local.post("/api/power-off", json={}).status_code == 409
    monkeypatch.setattr("storm_monitor.app.power_off", fake)
    assert local.post("/api/power-off", json={}).status_code == 200
    assert asked == [True]


def test_notification_test_needs_notifications_on(local):
    assert local.post("/api/notify/test", json={}).status_code == 409
    local.put("/api/settings", json={"notifications": True})
    assert local.post("/api/notify/test", json={}).status_code == 200


def test_new_thresholds_reach_the_alarm(quiet):
    quiet.state.monitor.store.update({"alarm_km": 5, "attention_km": 8})
    with TestClient(quiet, client=LOCAL, base_url="http://localhost") as local:
        assert local.get("/api/state").json()["lightning"]["level"] == 0
        local.put("/api/settings", json={"attention_km": 50, "alarm_km": 20})
        assert local.get("/api/state").json()["lightning"]["display"] == "alarm"
