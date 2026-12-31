"""Test delle notifiche Telegram: nessuna richiesta esce davvero."""

import json
import logging
import traceback

import httpx
import pytest

from storm_monitor import notify
from storm_monitor.notify import (
    CLEARED_TEXT,
    LOST_TEXT,
    TelegramNotifier,
    alarm_text,
    drill_text,
)

TOKEN = "123456:ABC-def_GHIjklMNOpqrs"


class Clock:
    """Orologio che avanza solo quando qualcuno attende."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


class Server:
    """Risposte in sequenza; l'ultima si ripete."""

    def __init__(self, clock, *replies):
        self.clock = clock
        self.replies = list(replies)
        self.requests = []
        self.times = []

    def __call__(self, request):
        self.requests.append(request)
        self.times.append(self.clock.now)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        status, body = reply
        return httpx.Response(status, json=body)


OK = (200, {"ok": True, "result": {}})


@pytest.fixture
def make(tmp_path):
    def build(*replies, content=None):
        clock = Clock()
        server = Server(clock, *replies)
        path = tmp_path / "telegram.json"
        content = {"token": TOKEN, "chat_id": 42} if content is None else content
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        client = httpx.AsyncClient(transport=httpx.MockTransport(server))
        return TelegramNotifier(path, client, clock=clock, sleep=clock.sleep), server, clock

    return build


# --- Testi --------------------------------------------------------------------


def test_messages():
    assert alarm_text(12.4, 315) == (
        "⚡ ALLARME: fulmine a 12 km, direzione NO. "
        "Stacca le antenne se puoi farlo in sicurezza."
    )
    assert CLEARED_TEXT == "Cessato allarme: nessun fulmine entro la soglia da 30 minuti."
    assert LOST_TEXT == (
        "Dati fulmini interrotti durante un'allerta. Assenza di avvisi non significa sereno."
    )


def test_message_after_a_restart():
    assert getattr(notify, "STILL_ACTIVE_TEXT", None) == (
        "⚡ ALLARME ancora attivo dopo un riavvio. Stacca le antenne se puoi farlo in sicurezza."
    )


def test_message_details():
    assert "fulmine a meno di 1 km, direzione N." in alarm_text(0.99, 0)
    assert "a 13 km" in alarm_text(12.5, 0)
    assert "ALLARME: fulmine vicino." in alarm_text(None, None)
    assert drill_text(10, 0).startswith("PROVA")


# --- Invio --------------------------------------------------------------------


async def test_send(make):
    notifier, server, _ = make(OK)
    assert notifier.configured
    assert await notifier.send("ciao *mondo*") is True
    request = server.requests[0]
    assert str(request.url) == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert request.method == "POST"
    assert json.loads(request.content) == {"chat_id": 42, "text": "ciao *mondo*"}
    assert notifier.last_error is None
    assert notifier.last_sent_at is not None


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_permanent_errors_stop(make, status):
    notifier, server, _ = make((status, {"ok": False, "description": f"bot{TOKEN}"}))
    assert await notifier.send("x") is False
    assert len(server.requests) == 1
    assert str(status) in notifier.last_error
    assert TOKEN not in notifier.last_error


@pytest.mark.parametrize(
    "failure", [(500, {}), (200, {"ok": False}), (200, []), httpx.ConnectError("giù")]
)
async def test_temporary_errors_are_retried(make, failure):
    notifier, server, _ = make(failure, failure, OK)
    assert await notifier.send("x") is True
    assert len(server.requests) == 3
    assert notifier.last_error is None


async def test_retry_stops_after_10_minutes(make):
    notifier, server, clock = make(httpx.ConnectError("giù"))
    assert await notifier.send("x") is False
    assert server.times[-1] <= 600
    assert clock.now <= 600
    gaps = [b - a for a, b in zip(server.times, server.times[1:], strict=False)]
    assert gaps == sorted(gaps) and gaps[-1] > gaps[0]
    assert "errore di rete" in notifier.last_error


async def test_retry_after_is_honoured(make):
    limited = (429, {"ok": False, "parameters": {"retry_after": 100}})
    notifier, server, _ = make(limited, OK)
    assert await notifier.send("x") is True
    assert server.times == [0, 100]


async def test_retry_after_beyond_the_limit_gives_up(make):
    limited = (429, {"ok": False, "parameters": {"retry_after": 5000}})
    notifier, server, clock = make(limited, OK)
    assert await notifier.send("x") is False
    assert notifier.last_error
    assert await notifier.send("y") is False  # il divieto vale anche per i messaggi dopo
    assert len(server.requests) == 1
    clock.now = 5000
    assert await notifier.send("z") is True


@pytest.mark.parametrize("value", ["100", None, -5, True, 1e400])
async def test_strange_retry_after_is_ignored(make, value):
    reply = httpx.Response(429, text=json.dumps({"parameters": {"retry_after": value}}))
    notifier, _, clock = make(OK)
    replies = [reply, httpx.Response(200, json={"ok": True})]
    transport = httpx.MockTransport(lambda _: replies.pop(0))
    notifier._client = httpx.AsyncClient(transport=transport)
    assert await notifier.send("x") is True
    assert clock.now < 60


async def test_unwanted_message_is_dropped_while_waiting(make):
    notifier, server, clock = make(httpx.ConnectError("giù"))
    assert await notifier.send("x", lambda: clock.now < 5) is False
    assert clock.now <= 6
    assert max(server.times) < 5


# --- Credenziali e segreti ----------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        {"token": TOKEN},
        {"token": "", "chat_id": 1},
        {"token": f"{TOKEN}/../x", "chat_id": 1},
        {"token": f"{TOKEN}\n", "chat_id": 1},
        {"token": 5, "chat_id": 1},
        {"token": TOKEN, "chat_id": None},
        {"token": TOKEN, "chat_id": True},
        {"token": TOKEN, "chat_id": "a b"},
    ],
)
async def test_malformed_credentials(make, content):
    notifier, server, _ = make(OK, content=content)
    assert not notifier.configured
    assert await notifier.send("x") is False
    assert "non configurate" in notifier.last_error
    assert not server.requests


@pytest.mark.parametrize("kind", ["none", "missing", "folder"])
async def test_unreadable_credentials(tmp_path, kind):
    path = {"none": None, "missing": tmp_path / "x", "folder": tmp_path}[kind]
    notifier = TelegramNotifier(path, httpx.AsyncClient())
    assert not notifier.configured
    assert await notifier.send("x") is False


async def test_credentials_added_later_are_found(make, tmp_path):
    notifier, _, _ = make(OK, content="{")
    (tmp_path / "telegram.json").write_text(json.dumps({"token": TOKEN, "chat_id": "@canale"}))
    assert await notifier.send("x") is True
    assert notifier.configured


@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError(f"https://api.telegram.org/bot{TOKEN}/sendMessage"),
        httpx.InvalidURL(f"bot{TOKEN}"),
        RuntimeError(TOKEN),
        (404, {"description": TOKEN}),
        (500, {"description": TOKEN}),
        OK,
    ],
)
async def test_token_never_in_error_or_log(make, caplog, failure):
    caplog.set_level(logging.DEBUG)
    notifier, _, _ = make(failure)
    try:
        await notifier.send("x")
    except Exception:  # nemmeno un'eccezione inattesa deve contenerlo
        assert TOKEN not in traceback.format_exc()
        raise
    secret = TOKEN.partition(":")[2]
    everything = [repr(notifier), str(notifier.last_error), caplog.text]
    everything += [str(record.__dict__) for record in caplog.records]
    assert not any(secret in text for text in everything)
