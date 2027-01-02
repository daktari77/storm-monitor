"""Fulmini di EUMETSAT: lettura dei prodotti, continuità dei dati e credenziali."""

import io
import json
import logging
import zipfile
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl

import h5py
import httpx
import numpy as np
import pytest

from storm_monitor.lightning import eumetsat
from storm_monitor.lightning.alarm import AlarmMachine, Event, Level, Strike
from storm_monitor.lightning.eumetsat import (
    EumetsatSource,
    Product,
    parse_flashes,
    parse_products,
    read_refresh_token,
)

T0 = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
TEN = timedelta(minutes=10)
EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
ROME = (41.9, 12.5)


def product(number):
    return Product(f"LI+{number}", T0 + number * TEN, T0 + (number + 1) * TEN)


def archive(flashes, name="X-CHK-BODY-X.nc", units="seconds since 2000-01-01 00:00:00.0"):
    """Prodotto come lo descrive la specifica: coordinate intere con fattore di scala."""
    data = io.BytesIO()
    with h5py.File(data, "w") as file:
        file["flash_time"] = np.array([(at - EPOCH).total_seconds() for _, _, at in flashes])
        file["flash_time"].attrs["units"] = units
        for index, key in enumerate(("latitude", "longitude")):
            raw = [f[index] if f[index] == -32767 else round(f[index] / 0.00275) for f in flashes]
            file[key] = np.array(raw, dtype=np.int16)
            file[key].attrs["scale_factor"] = np.array([0.00275], dtype=np.float32)
            file[key].attrs["add_offset"] = np.array([0], dtype=np.float32)
            file[key].attrs["_FillValue"] = np.array([-32767], dtype=np.int16)
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as file:
        file.writestr("manifest.xml", "<x/>")
        file.writestr("X-CHK-TRAIL-X.nc", b"altro")
        file.writestr(name, data.getvalue())
    return body.getvalue()


def test_flashes_are_read_and_bad_values_dropped():
    at = T0 + timedelta(minutes=3)
    body = archive([(*ROME, at), (-32767, 12.5, at), (41.9, 12.5, T0 - timedelta(days=1))])
    (flash,) = parse_flashes(body, product(0))
    assert (flash.lat, flash.lon) == pytest.approx(ROME, abs=0.003)
    assert abs(flash.at - at) < timedelta(milliseconds=1)


@pytest.mark.parametrize(
    "body",
    [
        b"non uno zip",
        archive([]),
        archive([(*ROME, T0)], name="altro.nc"),
        archive([(*ROME, T0)], units="days since 1970-01-01"),
        archive([(*ROME, T0 + timedelta(days=9))]),
    ],
)
def test_unusable_product_is_an_error_not_a_clear_sky(body):
    with pytest.raises(ValueError):
        parse_flashes(body, product(0))


@pytest.mark.parametrize("body", [b"{", b"[]", b'{"features": [{"id": "x"}]}'])
def test_bad_search_reply(body):
    with pytest.raises(ValueError):
        parse_products(body)


class Stop(Exception):
    pass


class Service:
    """Data Store finto: pubblica ogni prodotto 40 secondi dopo la fine."""

    def __init__(self, tmp_path, missing=(), broken=()):
        self.now = T0 + timedelta(minutes=61)
        self.missing, self.broken = missing, broken
        self.download_status = 200
        self.tokens = 0
        self.downloads, self.statuses, self.strikes = [], [], []
        self.path = tmp_path / "eumetsat.json"
        self.path.write_text(json.dumps({"refresh_token": "permesso-0"}))
        self.source = EumetsatSource(
            self.path,
            httpx.AsyncClient(transport=httpx.MockTransport(self.reply)),
            clock=lambda: self.now.timestamp(),
            now=lambda: self.now,
            sleep=self.sleep,
        )

    def reply(self, request):
        path = request.url.path
        if path == "/cas/oauth2.0/accessToken":
            form = dict(parse_qsl(request.content.decode()))
            assert form["grant_type"] == "refresh_token"
            if form["refresh_token"] != f"permesso-{self.tokens}":
                return httpx.Response(400)
            self.tokens += 1
            reply = {"access_token": "gettone", "refresh_token": f"permesso-{self.tokens}"}
            return httpx.Response(200, json={**reply, "expires_in": 28800})
        if path.endswith("/os"):
            assert "authorization" not in request.headers
            ready = [
                product(n)
                for n in range(40)
                if n not in self.missing
                and product(n).end + timedelta(seconds=40) <= self.now
                and product(n).end > self.now - timedelta(hours=1)
            ]
            features = [
                {"id": p.id, "properties": {"date": f"{p.start.isoformat()}/{p.end.isoformat()}"}}
                for p in reversed(ready)
            ]
            return httpx.Response(200, json={"features": features})
        assert request.headers["authorization"] == "Bearer gettone"
        number = int(path.rsplit("+", 1)[1])
        self.downloads.append(number)
        if self.download_status != 200:
            return httpx.Response(self.download_status)
        if number in self.broken:
            return httpx.Response(200, content=b"guasto")
        flash = (*ROME, product(number).start + timedelta(minutes=5))
        return httpx.Response(200, content=archive([flash]))

    async def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)
        self.turns -= 1
        if self.turns <= 0:
            raise Stop

    async def run(self, turns):
        self.turns = turns
        with pytest.raises(Stop):
            await self.source.run(self.strikes.append, self.statuses.append)


async def test_each_product_is_delivered_once_with_the_true_age(tmp_path):
    service = Service(tmp_path)
    await service.run(1)
    assert service.statuses == [True]
    assert service.downloads == [0, 1, 2, 3, 4, 5]
    assert service.strikes[-1].age_s == pytest.approx(360, abs=1)
    await service.run(30)
    assert service.downloads == list(range(9))
    assert all(service.statuses)
    assert service.tokens == 1


@pytest.mark.parametrize("problem", ["missing", "broken"])
async def test_a_hole_in_the_data_interrupts_the_observation(tmp_path, problem):
    service = Service(tmp_path, **{problem: (6,)})
    await service.run(40)
    # Il prodotto 6 finisce a T0+70: la copertura si ferma a T0+60 e scade a T0+75.
    assert service.statuses[:15] == [True] * 15
    # Si riparte da capo solo col prodotto 7, pubblicato poco dopo T0+80.
    assert service.statuses[15:20] == [False] * 5
    assert all(service.statuses[20:])
    assert {7, 8} <= set(service.downloads)


async def test_silent_service_becomes_unavailable(tmp_path):
    service = Service(tmp_path, missing=range(6, 40))
    await service.run(40)
    assert service.statuses[0] is True
    assert not any(service.statuses[15:])


async def test_wrong_system_clock_is_not_trusted(tmp_path):
    service = Service(tmp_path)
    published = service.now
    service.now = published - timedelta(minutes=30)
    original = service.reply

    def ahead(request):
        service.now, behind = published, service.now
        try:
            return original(request)
        finally:
            service.now = behind

    service.source._client = httpx.AsyncClient(transport=httpx.MockTransport(ahead))
    await service.run(1)
    service.now = published + timedelta(hours=5)
    await service.run(1)
    assert service.statuses[-1] is False


@pytest.mark.parametrize("content", [None, "{}", '{"refresh_token": "a b"}', "["])
async def test_without_a_key_nothing_is_asked(tmp_path, content):
    service = Service(tmp_path)
    service.path.unlink()
    if content is not None:
        service.path.write_text(content)
    assert read_refresh_token(service.path) is None
    await service.run(2)
    assert service.statuses == [False, False]
    assert service.downloads == [] and service.tokens == 0


async def test_refused_access_stops_the_turn_and_logs_no_secret(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    service = Service(tmp_path)
    service.download_status = 403
    await service.run(1)
    assert service.statuses == [False]
    assert len(service.downloads) == 1
    assert "risposta HTTP 403" in caplog.text
    for secret in ("permesso", "gettone"):
        assert secret not in caplog.text


async def test_renewed_permit_is_saved_and_survives_a_restart(tmp_path):
    service = Service(tmp_path)
    await service.run(9 * 60)
    assert service.tokens == 2
    assert read_refresh_token(service.path) == "permesso-2"
    service.source._token = None  # come dopo un riavvio
    await service.run(1)
    assert service.tokens == 3


async def test_unsaved_permit_is_kept_and_written_later(tmp_path, monkeypatch, caplog):
    service = Service(tmp_path)

    def full_disk(*_args):
        raise OSError("disco pieno")

    with monkeypatch.context() as patch:
        patch.setattr(eumetsat, "write_atomic", full_disk)
        await service.run(2)
    assert service.statuses == [True, True]
    assert "non salvato" in caplog.text
    assert read_refresh_token(service.path) == "permesso-0"
    await service.run(1)
    assert read_refresh_token(service.path) == "permesso-1"


async def test_expired_permit_asks_for_a_new_login(tmp_path, caplog):
    service = Service(tmp_path)
    service.path.write_text('{"refresh_token": "vecchio"}')
    await service.run(1)
    assert service.statuses == [False]
    assert "ripetere eumetsat_setup.py" in caplog.text
    assert "vecchio" not in caplog.text


async def test_strikes_outside_europe_are_dropped(tmp_path, monkeypatch):
    service = Service(tmp_path)
    at = T0 + timedelta(minutes=55)
    flashes = [eumetsat.Flash(*place, at) for place in ((-10, 25), ROME, (5, 10), (38, 24))]
    monkeypatch.setattr(eumetsat, "parse_flashes", lambda _body, _product: flashes)
    await service.run(1)
    assert {(s.lat, s.lon) for s in service.strikes} == {ROME, (38, 24)}


async def test_only_far_strikes_is_still_working_data(tmp_path, monkeypatch):
    service = Service(tmp_path)
    far = [eumetsat.Flash(-10, 25, T0)]
    monkeypatch.setattr(eumetsat, "parse_flashes", lambda _body, _product: far)
    await service.run(1)
    assert service.statuses == [True] and service.strikes == []


@pytest.mark.parametrize(
    ("watched", "ok"),
    [
        (None, True),
        ((*ROME, 80), True),
        ((*ROME, 1500), True),
        ((*ROME, 2500), False),
        ((26, 12, 150), False),
        ((45, 44, 150), False),
        ((-33.9, 18.4, 50), False),
        ((40.7, -74, 50), False),
    ],
)
async def test_uncovered_station_never_looks_clear(tmp_path, caplog, watched, ok):
    service = Service(tmp_path)
    service.source._watched = lambda: watched
    await service.run(1)
    assert service.statuses == [ok]
    assert ("fuori dall'area" in caplog.text) is not ok


def test_late_source_delays_clear_sky_and_all_clear():
    machine = AlarmMachine(50, 20, delay_s=900)
    machine.configure(ROME, 50, 20, 0)
    machine.set_source(True, 0)
    machine.on_strike(Strike(*ROME, age_s=600), 0)
    assert machine.level is Level.ALARM
    # Mezz'ora dopo il fulmine non basta: altri possono non essere ancora arrivati.
    assert machine.tick(1200) == []
    assert machine.recent_strikes(1300, 10) == []
    assert machine.last_strike(1300, 20) is not None
    assert machine.tick(2699) == []
    assert machine.tick(2700) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]
    assert machine.snapshot(2700).display == "clear"
