import asyncio
import json
import re
import socket
import threading

import pytest
from fastapi.testclient import TestClient

from storm_monitor import wifi, wifi_client
from storm_monitor.app import create_app

PASSWORD = "segreta-123"
NEW = "11111111-2222-3333-4444-555555555555"
SCAN = r""" :40:WPA2:Casa\: piano \\2
*:80:WPA2:Stazione
 :90:WPA2:Stazione
 :70::Aperta
 :60:WPA3:Nuova
 :50:WPA2 802.1X:Ufficio
 :30:WPA2:
"""


@pytest.fixture
def nmcli(monkeypatch):
    """Finto nmcli: registra i comandi; `fail` elenca le parole che li fanno fallire."""

    class Fake:
        fail: tuple = ()

        async def __call__(self, *arguments, password=None):
            self.calls.append(arguments)
            self.passwords.append(password)
            if any(" ".join(arguments).endswith(end) for end in self.fail):
                raise wifi.WifiRefused("no")
            if "list" in arguments:
                return SCAN
            if "--active" in arguments:
                return "cavo:eth0\nvecchio:wlan0\n"
            if arguments[-1] == "show":
                return "".join(f"{uuid}:802-11-wireless\n" for uuid in self.saved)
            if "-g" in arguments:
                return self.saved[arguments[-1]] + "\n"
            return f"Connection 'x' ({NEW}) successfully added.\n" if "add" in arguments else ""

    fake = Fake()
    fake.calls = []
    fake.passwords = []
    fake.saved = {}
    monkeypatch.setattr(wifi, "_nmcli", fake)
    return fake


def join(ssid, password=PASSWORD):
    asyncio.run(wifi.connect(wifi.WifiRequest(ssid=ssid, password=password)))


def test_scan_lists_each_network_once(nmcli):
    networks = asyncio.run(wifi.scan())
    assert [(n["ssid"], n["signal"], n["security"]) for n in networks] == [
        ("Stazione", 80, "psk"),
        ("Aperta", 70, "open"),
        ("Nuova", 60, "sae"),
        ("Ufficio", 50, "unsupported"),
        ("Casa: piano \\2", 40, "psk"),
    ]


def test_connect_enables_the_new_profile_only_after_success(nmcli):
    join("Nuova")
    add = next(call for call in nmcli.calls if "add" in call)
    assert add[-4:] == ("autoconnect", "no", "wifi-sec.key-mgmt", "sae")
    assert all(PASSWORD not in call for call in nmcli.calls)
    assert [p for p in nmcli.passwords if p] == [PASSWORD]
    assert nmcli.calls[-1][-2:] == ("connection.autoconnect", "yes")


def test_saved_network_reuses_its_profile(nmcli):
    nmcli.saved = {"altro": "Aperta", "salvato": "Casa: piano \\2"}
    join("Casa: piano \\2")
    assert not any({"add", "delete"} & set(call) for call in nmcli.calls)
    assert nmcli.calls[-2][-4:] == ("uuid", "salvato", "ifname", "wlan0")
    # Può essere il resto di un tentativo interrotto, ancora senza collegamento automatico.
    assert nmcli.calls[-1][-3:] == ("salvato", "connection.autoconnect", "yes")


def test_failure_keeps_a_saved_profile(nmcli):
    nmcli.saved = {"salvato": "Stazione"}
    nmcli.fail = ("up uuid salvato ifname wlan0",)
    with pytest.raises(wifi.WifiRefused, match="password"):
        join("Stazione")
    assert not any("delete" in call for call in nmcli.calls)
    assert nmcli.calls[-1][-2:] == ("uuid", "vecchio")


def test_failed_connection_goes_back_to_the_previous_one(nmcli):
    nmcli.fail = (f"up uuid {NEW} ifname wlan0",)
    with pytest.raises(wifi.WifiRefused, match="password"):
        join("Stazione")
    assert [call[-3:] for call in nmcli.calls[-2:]] == [
        ("delete", "uuid", NEW),
        ("up", "uuid", "vecchio"),
    ]


@pytest.mark.parametrize(
    ("ssid", "password"), [("Sparita", PASSWORD), ("Ufficio", PASSWORD), ("Stazione", "corta")]
)
def test_refusals_leave_the_profiles_alone(nmcli, ssid, password):
    with pytest.raises(wifi.WifiRefused):
        join(ssid, password)
    assert all("list" in call for call in nmcli.calls)


@pytest.fixture
def helper(tmp_path, monkeypatch):
    """Il socket dell'aiutante, servito in un thread al posto di systemd."""
    path = str(tmp_path / "wifi.sock")
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    listener.listen()

    def serve():
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection, connection.makefile("rb") as stream:
                reply = asyncio.run(wifi.handle(stream.readline()))
                connection.sendall(json.dumps(reply).encode() + b"\n")

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setattr(wifi_client, "SOCKET", path)
    yield
    listener.shutdown(socket.SHUT_RDWR)
    listener.close()


@pytest.mark.parametrize(
    "line",
    [
        b"",
        b"{",
        b"[]",
        b'{"op": "delete"}',
        b'{"op": "scan", "ifname": "eth0"}',
        b'{"op": "connect", "ssid": "Stazione", "password": "segreta-123", "ifname": "eth0"}',
    ],
)
def test_helper_rejects_anything_else(nmcli, line):
    assert asyncio.run(wifi.handle(line)) == {"error": "Richiesta non valida"}
    assert nmcli.calls == []


def test_only_one_connection_at_a_time(nmcli):
    with wifi._one_at_a_time(), pytest.raises(wifi.WifiRefused, match="in corso"):
        join("Stazione")
    assert nmcli.calls == []


def test_missing_helper_is_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("STORM_WIFI", "1")
    monkeypatch.setattr(wifi_client, "SOCKET", str(tmp_path / "assente"))
    with pytest.raises(wifi.WifiRefused, match="non disponibile"):
        asyncio.run(wifi_client.ask("scan"))


def test_wifi_routes(tmp_path, nmcli, helper, monkeypatch):
    app = create_app(tmp_path, start_feeds=False)
    local = TestClient(app, client=("127.0.0.1", 1), base_url="http://localhost")
    lan = TestClient(app, client=("192.168.1.5", 1), base_url="http://monitor.lan")
    body = {"ssid": "Stazione", "password": PASSWORD}
    for route in ("/api/wifi/scan", "/api/wifi/connect"):
        assert lan.post(route, json=body).status_code == 403
    monkeypatch.delenv("STORM_WIFI", raising=False)
    assert local.post("/api/wifi/scan", json={}).status_code == 409
    assert local.post("/api/wifi/connect", json=body).status_code == 409
    assert nmcli.calls == []
    monkeypatch.setenv("STORM_WIFI", "1")
    assert local.post("/api/wifi/scan", json={}).json()["networks"][0]["ssid"] == "Stazione"
    assert local.post("/api/wifi/connect", json=body).status_code == 200
    reply = local.post("/api/wifi/connect", json={"ssid": "Stazione", "password": "è" * 9})
    assert reply.status_code == 422 and "è" * 9 not in reply.text


def test_new_network_wakes_the_feeds_in_error(tmp_path, nmcli, helper, monkeypatch):
    monkeypatch.setenv("STORM_WIFI", "1")
    app = create_app(tmp_path, start_feeds=False)
    feeds = app.state.monitor.feeds
    feeds["dpc"].error = "errore di rete"
    woken = []
    monkeypatch.setattr(app.state.monitor.aircraft, "wake", lambda: woken.append(1), raising=False)
    local = TestClient(app, client=("127.0.0.1", 1), base_url="http://localhost")
    body = {"ssid": "Stazione", "password": PASSWORD}
    nmcli.fail = (f"up uuid {NEW} ifname wlan0",)
    assert local.post("/api/wifi/connect", json=body).status_code == 409
    assert not feeds["dpc"]._wake.is_set() and not woken
    nmcli.fail = ()
    assert local.post("/api/wifi/connect", json=body).status_code == 200
    assert [name for name, feed in feeds.items() if feed._wake.is_set()] == ["dpc"]
    assert woken


@pytest.mark.parametrize("password", [PASSWORD, r" spazi \e \134 #:= "])
def test_password_goes_through_a_pipe(monkeypatch, caplog, tmp_path, password):
    fake = tmp_path / "nmcli"
    fake.write_text(
        '#!/bin/sh\necho "$@" > "$0.args"\necho "$@" >&2\n'
        'for last; do :; done\n/bin/cat "$last" > "$0.secret"\nexit 4\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(wifi.WifiRefused) as refused:
        asyncio.run(wifi._nmcli("connection", "up", password=password))
    arguments = (tmp_path / "nmcli.args").read_text()
    assert arguments.startswith("connection up passwd-file /dev/fd/")
    assert password not in arguments + caplog.text + str(refused.value)
    name, _, value = (tmp_path / "nmcli.secret").read_text().removesuffix("\n").partition(":")
    assert name == "802-11-wireless-security.psk"
    # Come nmcli: spazi ai bordi tolti, poi le sequenze ottali.
    assert re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value.strip()) == password
