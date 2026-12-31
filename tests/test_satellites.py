import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from storm_monitor.sources import satellites as sat
from storm_monitor.sources.satellites import (
    ElementsFeed,
    Transmitter,
    TransmittersFeed,
    parse_omm,
    parse_transmitters,
)

FIXTURES = Path(__file__).parent / "fixtures"
CELESTRAK = json.loads((FIXTURES / "celestrak.json").read_text())
SATNOGS = json.loads((FIXTURES / "satnogs.json").read_text())
NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)
HOUR = 3600
ISS, SO50 = 25544, 27607


class Time:
    """Ora di sistema e tempo monotonico, separati: la prima può saltare."""

    def __init__(self):
        self.wall, self.mono = NOW, 5000.0

    def advance(self, seconds):
        self.wall += timedelta(seconds=seconds)
        self.mono += seconds

    def reboot(self, wall=None):
        self.mono = 10.0
        self.wall = wall or self.wall

    @property
    def options(self):
        return {"clock": lambda: self.mono, "now": lambda: self.wall}


@pytest.fixture
def time():
    return Time()


class Server:
    def __init__(self, reply=CELESTRAK, status=200):
        self.reply, self.status = reply, status
        self.urls = []
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        self.urls.append(request.url)
        return httpx.Response(self.status, json=self.reply)


# --- Lettura delle risposte ---------------------------------------------------


def test_omm_by_norad_number():
    elements = parse_omm(CELESTRAK)
    assert len(elements) == 6
    assert elements[ISS]["OBJECT_NAME"] == "ISS (ZARYA)"
    assert elements[ISS]["MEAN_MOTION"] == CELESTRAK[2]["MEAN_MOTION"]


@pytest.mark.parametrize(
    "changes",
    [
        {"NORAD_CAT_ID": "x"},
        {"NORAD_CAT_ID": -1},
        {"MEAN_MOTION": None},
        {"ECCENTRICITY": float("nan")},
        {"EPOCH": "ieri"},
        {"EPOCH": "0001-01-01T00:00:00"},
        {"EPOCH": "9999-12-31T23:59:59"},
        {"OBJECT_NAME": None},
    ],
)
def test_malformed_rows_are_skipped(changes):
    assert set(parse_omm([{**CELESTRAK[0], **changes}, CELESTRAK[2], "x", None])) == {ISS}


@pytest.mark.parametrize("data", [None, {}, [], "No GP data found", [{"a": 1}]])
def test_reply_without_elements_is_an_error(data):
    with pytest.raises(ValueError):
        parse_omm(data)


def test_epoch_without_fraction_is_usable():
    row = {**CELESTRAK[2], "EPOCH": "2026-12-29T10:36:28"}
    assert parse_omm([row])[ISS]["EPOCH"] == "2026-12-29T10:36:28.000000"


def test_inactive_transmitters_hidden():
    found = parse_transmitters(SATNOGS)
    assert len(SATNOGS) == 6 and len(found) == 4
    assert found[0] == Transmitter("Mode V APRS", 145825000, 145825000, "AFSK")
    alive_only = {**SATNOGS[0], "status": "invalid"}
    active_only = {**SATNOGS[0], "alive": False}
    assert parse_transmitters([alive_only, active_only]) == []


def test_amateur_transmitters_come_first():
    row = SATNOGS[0]
    rows = [
        {**row, "description": "banda S", "uplink_low": None, "downlink_low": 2265000000},
        {**row, "description": "solo discesa", "uplink_low": None, "downlink_low": 437800000},
        {**row, "description": "ripetitore", "uplink_low": 145990000, "downlink_low": 437800000},
    ]
    names = [t.description for t in parse_transmitters(rows)]
    assert names == ["ripetitore", "solo discesa", "banda S"]


def test_transmitters_with_missing_or_wrong_fields():
    row = {"alive": True, "status": "active", "description": None, "downlink_low": "x"}
    assert parse_transmitters([row, None, 3]) == [Transmitter("", None, None, None)]
    with pytest.raises(ValueError):
        parse_transmitters({"detail": "limite superato"})


# --- Elementi orbitali --------------------------------------------------------


async def test_one_request_a_day(tmp_path, time):
    server, feed = Server(), ElementsFeed(tmp_path / "e.json", **time.options)
    assert await feed.refresh(server.client)
    assert str(server.urls[0]) == (
        "https://celestrak.org/NORAD/elements/gp.php?GROUP=amateur&FORMAT=json"
    )
    time.advance(23 * HOUR)
    await feed.refresh(server.client)
    assert len(server.urls) == 1
    time.advance(HOUR + 1)
    await feed.refresh(server.client)
    assert len(server.urls) == 2


async def test_cached_elements_used_offline(tmp_path, time):
    await ElementsFeed(tmp_path / "e.json", **time.options).refresh(Server().client)
    time.reboot(NOW + timedelta(hours=30))
    feed = ElementsFeed(tmp_path / "e.json", **time.options)
    assert feed.value == parse_omm(CELESTRAK)
    assert feed.updated_at == NOW and not feed.stale
    offline = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: (_ for _ in ()).throw(httpx.ConnectError("x")))
    )
    assert not await feed.refresh(offline)
    assert feed.value == parse_omm(CELESTRAK) and feed.error == "errore di rete"
    time.advance(50 * HOUR)
    assert feed.stale


async def test_error_waits_two_hours_even_after_restarts(tmp_path, time):
    server = Server(status=403)
    path = tmp_path / "e.json"
    assert not await ElementsFeed(path, **time.options).refresh(server.client)
    for _ in range(3):
        time.advance(30 * 60)
        time.reboot()
        await ElementsFeed(path, **time.options).refresh(server.client)
    assert len(server.urls) == 1
    time.advance(31 * 60)
    await ElementsFeed(path, **time.options).refresh(server.client)
    assert len(server.urls) == 2


async def test_attempt_is_saved_before_the_request(tmp_path, time):
    path = tmp_path / "e.json"
    seen = []

    def handle(_):
        seen.append(ElementsFeed(path, **time.options).next_delay_s())
        raise asyncio.CancelledError

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    with pytest.raises(asyncio.CancelledError):
        await ElementsFeed(path, **time.options).refresh(client)
    assert seen and seen[0] > 0
    server = Server()
    await ElementsFeed(path, **time.options).refresh(server.client)
    assert server.urls == []


async def test_failed_refresh_keeps_the_saved_elements(tmp_path, time):
    path = tmp_path / "e.json"
    await ElementsFeed(path, **time.options).refresh(Server().client)
    time.advance(25 * HOUR)
    feed = ElementsFeed(path, **time.options)
    assert not await feed.refresh(Server(reply=[]).client)
    assert feed.error == "risposta non valida"
    assert ElementsFeed(path, **time.options).value == parse_omm(CELESTRAK)


async def test_last_attempt_in_the_future_blocks_for_two_hours_at_most(tmp_path, time):
    path = tmp_path / "e.json"
    await ElementsFeed(path, **time.options).refresh(Server().client)
    time.reboot(NOW - timedelta(days=400))
    server, feed = Server(), ElementsFeed(path, **time.options)
    await feed.refresh(server.client)
    time.advance(2 * HOUR - 60)
    await feed.refresh(server.client)
    assert server.urls == []
    assert feed.value
    time.advance(61)
    assert await feed.refresh(server.client)


async def test_clock_set_forward_does_not_allow_an_early_request(tmp_path, time):
    path = tmp_path / "e.json"
    server, feed = Server(status=500), ElementsFeed(path, **time.options)
    time.wall = NOW - timedelta(days=3)  # Avvio prima della sincronizzazione.
    await feed.refresh(server.client)
    time.wall = NOW
    time.advance(60)
    await feed.refresh(server.client)
    assert len(server.urls) == 1
    # L'ora salvata è stata corretta: vale anche dopo un riavvio.
    time.reboot()
    await ElementsFeed(path, **time.options).refresh(server.client)
    assert len(server.urls) == 1


async def test_unreadable_cache_counts_as_an_attempt_at_its_date(tmp_path, time):
    path = tmp_path / "e.json"
    path.write_text('{"elements": {')
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    time.advance(HOUR)
    server, feed = Server(), ElementsFeed(path, **time.options)
    await feed.refresh(server.client)
    assert feed.value is None and server.urls == []
    time.advance(HOUR + 1)
    assert await feed.refresh(server.client)


async def test_no_request_if_the_attempt_cannot_be_saved(tmp_path, time, monkeypatch):
    def full(*_):
        raise OSError("disco pieno")

    monkeypatch.setattr(sat, "write_atomic", full)
    server, feed = Server(), ElementsFeed(tmp_path / "e.json", **time.options)
    assert not await feed.refresh(server.client)
    assert server.urls == [] and feed.error


async def test_waiting_loop_checks_often(tmp_path, time):
    feed = ElementsFeed(tmp_path / "e.json", **time.options)
    await feed.refresh(Server().client)
    assert 0 < feed.next_delay_s() <= 60


# --- Frequenze ----------------------------------------------------------------


def frequencies(tmp_path, time, followed):
    return TransmittersFeed(tmp_path / "t.json", lambda: followed, **time.options)


async def test_transmitters_asked_only_for_followed_satellites(tmp_path, time):
    server, feed = Server(SATNOGS), frequencies(tmp_path, time, [ISS, SO50])
    for _ in range(5):
        await feed.refresh(server.client)
        assert feed.next_delay_s() >= 10
        time.advance(60)
    assert [url.params["satellite__norad_cat_id"] for url in server.urls] == ["25544", "27607"]
    assert str(server.urls[0]) == (
        "https://db.satnogs.org/api/transmitters/?format=json&satellite__norad_cat_id=25544"
    )
    assert feed.value[ISS] == parse_transmitters(SATNOGS)
    time.advance(24 * HOUR)
    await feed.refresh(server.client)
    assert len(server.urls) == 3


async def test_transmitters_survive_a_restart(tmp_path, time):
    server = Server(SATNOGS)
    await frequencies(tmp_path, time, [ISS]).refresh(server.client)
    time.reboot()
    feed = frequencies(tmp_path, time, [ISS])
    assert feed.value == {ISS: parse_transmitters(SATNOGS)} and not feed.stale
    await feed.refresh(server.client)
    assert len(server.urls) == 1


async def test_transmitter_failure_is_shown_and_does_not_stop_the_others(tmp_path, time):
    feed = frequencies(tmp_path, time, [ISS, SO50])
    await feed.refresh(Server(status=503).client)
    assert feed.error == "risposta HTTP 503" and not feed.value.get(ISS)
    time.advance(60)
    good = Server(SATNOGS)
    await feed.refresh(good.client)
    assert feed.value[SO50]
    # Un satellite resta senza dati: l'errore rimane visibile.
    assert feed.error == "risposta HTTP 503"
    time.advance(60)
    await feed.refresh(good.client)
    assert len(good.urls) == 1
    time.advance(2 * HOUR)
    await feed.refresh(good.client)
    assert feed.value[ISS] and feed.error is None


async def test_transmitters_of_dropped_satellites_leave_the_cache(tmp_path, time):
    followed = [ISS, SO50]
    server, feed = Server(SATNOGS), frequencies(tmp_path, time, followed)
    for _ in range(2):
        await feed.refresh(server.client)
        time.advance(60)
    # Nemmeno togliendo e rimettendo un satellite si ripete la richiesta nel giorno.
    followed.remove(SO50)
    await feed.refresh(server.client)
    followed.append(SO50)
    await feed.refresh(server.client)
    assert len(server.urls) == 2
    followed.remove(SO50)
    time.advance(25 * HOUR)
    await feed.refresh(server.client)
    saved = json.loads((tmp_path / "t.json").read_text())
    assert set(saved) == {str(ISS)}


@pytest.mark.parametrize("text", ["", "[]", '{"25544": 3}', '{"x": {"attempt_at": "ieri"}}'])
async def test_wrong_transmitter_cache_is_ignored(tmp_path, time, text):
    (tmp_path / "t.json").write_text(text)
    feed = frequencies(tmp_path, time, [ISS])
    assert not feed.value
    server = Server(SATNOGS)
    assert await feed.refresh(server.client)
