import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from storm_monitor import feeds
from storm_monitor.feeds import Dated, Feed, GridFeed, fetch_bytes
from storm_monitor.sources.quakes import fetch_usgs

VALID_USGS = (Path(__file__).parent / "fixtures" / "usgs.json").read_text()
NOW = datetime(2026, 12, 29, 20, 0, tzinfo=UTC)
URL = "https://example.invalid/dati"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def mock_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def usgs_feed_replying(*bodies):
    replies = iter(bodies)
    client = mock_client(lambda request: httpx.Response(200, text=next(replies)))
    return Feed("usgs", 300, fetch_usgs), client


def scripted_feed(outcomes, interval_s=60, **kwargs):
    """Fonte che a ogni giro restituisce, o solleva, il prossimo elemento."""
    script = iter(outcomes)

    async def fetch(client):
        item = next(script)
        if isinstance(item, BaseException):
            raise item
        return item

    return Feed("prova", interval_s, fetch, **kwargs)


@pytest.mark.parametrize("body", ["<html>errore</html>", "{", "{}"])
async def test_bad_reply_keeps_last_value(body):
    feed, client = usgs_feed_replying(VALID_USGS, body)
    assert await feed.refresh(client) is True
    before, when = feed.value, feed.updated_at
    assert len(before) == 3 and when.tzinfo is UTC and feed.error is None
    assert await feed.refresh(client) is False
    assert feed.value == before and feed.updated_at == when
    assert feed.error == "risposta non valida"


def test_new_feed_is_empty_and_stale():
    feed = scripted_feed([])
    assert (feed.value, feed.updated_at, feed.error, feed.stale) == (None, None, None, True)


async def test_stale_after_three_intervals():
    clock = Clock()
    feed = scripted_feed(["a"], clock=clock, now=lambda: NOW)
    await feed.refresh(None)
    assert feed.updated_at == NOW
    clock.t += 180
    assert feed.stale is False
    clock.t += 1
    assert feed.stale is True


async def test_stale_follows_the_time_of_the_data():
    wall, synced = [NOW], [True]
    reading = Dated.measured(5, NOW - timedelta(minutes=20), timedelta(minutes=30))
    feed = scripted_feed(
        [reading, reading], clock=Clock(), now=lambda: wall[0], clock_ok=lambda: synced[0]
    )
    assert feed.data_at is None
    await feed.refresh(None)
    assert (feed.value, feed.data_at, feed.stale) == (5, NOW - timedelta(minutes=20), False)
    wall[0] += timedelta(minutes=11)  # passa solo il tempo
    assert feed.stale is True
    await feed.refresh(None)  # la fonte risponde ancora con lo stesso dato
    assert feed.stale is True and feed.updated_at == wall[0]
    synced[0] = False  # ora di sistema inaffidabile: conta solo lo scaricamento
    assert feed.stale is False


@pytest.mark.parametrize("extreme", [datetime.min, datetime.max])
async def test_an_age_that_cannot_be_judged_counts_as_old(extreme, caplog):
    when = extreme.replace(tzinfo=UTC)

    class Broken(Dated):
        def is_old(self, now):
            raise OverflowError("lat 41.123")

    for reading in (Dated(5, when, when, when), Broken(5, when, when, when)):
        feed = scripted_feed([reading], clock=Clock(), clock_ok=lambda: True)
        await feed.refresh(None)
        assert feed.stale is True and feed.stale is True and feed.value == 5
    # Un solo avviso per dato, col tipo e senza il testo.
    assert caplog.text.count("OverflowError") == (2 if extreme == datetime.min else 1)
    assert "41.123" not in caplog.text


async def test_backoff_doubles_and_is_capped():
    feed = scripted_feed([ValueError()] * 6 + ["ok"])
    assert feed.next_delay_s() == 60
    delays = []
    for _ in range(6):
        await feed.refresh(None)
        delays.append(feed.next_delay_s())
    assert delays == [60, 120, 240, 480, 900, 900]
    await feed.refresh(None)
    assert feed.next_delay_s() == 60 and feed.error is None


async def test_missing_network_is_retried_soon():
    # All'accensione il Wi-Fi arriva dopo il programma: niente attesa di un intero intervallo.
    offline = httpx.ConnectError("")
    feed = scripted_feed([offline] * 8 + [ValueError(), "ok"])
    delays = []
    for _ in range(9):
        await feed.refresh(None)
        delays.append(feed.next_delay_s())
    # Mai più tardi del ritardo normale; un errore della fonte torna alla regola normale.
    assert delays == [10, 20, 40, 80, 160, 320, 640, 900, 900]
    await feed.refresh(None)
    assert feed.next_delay_s() == 60


async def test_connection_without_answer_is_a_missing_network(monkeypatch):
    # Pacchetti persi: la connessione non si apre e non viene rifiutata.
    monkeypatch.setattr(feeds, "TIMEOUT_S", 0.5)
    monkeypatch.setattr(feeds, "CONNECT_TIMEOUT_S", 0.1, raising=False)
    done = asyncio.Event()

    async def silent(reader, writer):
        await done.wait()
        writer.close()

    server = await asyncio.start_server(silent, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    feed = GridFeed("prova", 3600, lambda client: fetch_bytes(client, f"https://127.0.0.1:{port}"))
    async with server, httpx.AsyncClient(trust_env=False) as client:
        await feed.refresh(client)
        done.set()
    assert feed.error == "tempo scaduto"
    assert feed.next_delay_s() == 10


def test_connection_phases_end_before_the_total_time():
    # Connessione e TLS hanno ciascuna il proprio tempo: insieme devono stare nel totale.
    assert 2 * feeds.CONNECT_TIMEOUT_S < feeds.TIMEOUT_S


async def test_grid_waits_after_a_request_without_reply():
    feed = GridFeed("prova", 3600, scripted_feed([httpx.ReadTimeout("")])._fetch)
    await feed.refresh(None)
    assert feed.next_delay_s() == 3600


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (httpx.ConnectError("https://segreto.invalid"), "errore di rete"),
        (httpx.ReadTimeout("https://segreto.invalid"), "tempo scaduto"),
        (TimeoutError(), "tempo scaduto"),
        (ValueError("https://segreto.invalid"), "risposta non valida"),
        (RuntimeError("https://segreto.invalid"), "errore interno"),
    ],
)
async def test_errors_are_short_and_without_url(failure, expected, caplog):
    feed = scripted_feed([failure])
    with caplog.at_level(logging.WARNING):
        assert await feed.refresh(None) is False
    assert feed.error == expected
    assert "prova" in caplog.text and "segreto" not in caplog.text


async def test_http_status_is_an_error():
    client = mock_client(lambda request: httpx.Response(503, text=VALID_USGS))
    feed = Feed("usgs", 300, fetch_usgs)
    assert await feed.refresh(client) is False
    assert feed.error == "risposta HTTP 503" and feed.value is None


async def test_cancellation_propagates():
    feed = scripted_feed([asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await feed.refresh(None)


@pytest.mark.parametrize("asynchronous", [False, True])
async def test_run_notifies_every_refresh_and_survives_failing_callback(asynchronous):
    feed = scripted_feed(["a", ValueError(), "c", asyncio.CancelledError()], interval_s=0)
    seen = []

    def record():
        seen.append((feed.value, feed.error))
        if len(seen) == 1:
            raise RuntimeError("callback guasta")

    async def record_async():
        record()

    with pytest.raises(asyncio.CancelledError):
        await feed.run(None, record_async if asynchronous else record)
    assert seen == [("a", None), ("a", "risposta non valida"), ("c", None)]


async def test_fetch_sends_generic_user_agent():
    agents = []

    def handler(request):
        agents.append(request.headers["user-agent"])
        return httpx.Response(200, content=b"abc")

    assert await fetch_bytes(mock_client(handler), URL) == (200, b"abc")
    assert agents == ["storm-monitor/1.0"]


async def test_size_cap_stops_the_download():
    sent = []

    async def body():
        for _ in range(100):
            sent.append(1)
            yield b"x" * (1024 * 1024)

    client = mock_client(lambda request: httpx.Response(200, content=body()))
    feed = Feed("grande", 60, lambda c: fetch_bytes(c, URL))
    assert await feed.refresh(client) is False
    assert feed.error == "risposta troppo grande"
    assert len(sent) == 11


async def test_body_of_exactly_the_cap_is_accepted():
    client = mock_client(lambda request: httpx.Response(200, content=b"x" * feeds.MAX_BYTES))
    _, content = await fetch_bytes(client, URL)
    assert len(content) == 10 * 1024 * 1024


async def test_total_timeout(monkeypatch):
    assert feeds.TIMEOUT_S == 15
    monkeypatch.setattr(feeds, "TIMEOUT_S", 0.01)

    async def handler(request):
        await asyncio.Event().wait()

    feed = Feed("lenta", 60, lambda c: fetch_bytes(c, URL))
    assert await feed.refresh(mock_client(handler)) is False
    assert feed.error == "tempo scaduto"


async def test_redirect_to_https_is_followed():
    def handler(request):
        if request.url.path == "/dati":
            return httpx.Response(302, headers={"location": "/nuovo"})
        return httpx.Response(200, content=json.dumps(str(request.url)).encode())

    _, content = await fetch_bytes(mock_client(handler), URL, params={"a": "1"})
    assert json.loads(content) == "https://example.invalid/nuovo"


@pytest.mark.parametrize("target", ["http://example.invalid/x", "https://example.invalid/dati"])
async def test_insecure_or_endless_redirect_fails(target):
    requests = []

    def handler(request):
        requests.append(request.url.scheme)
        return httpx.Response(301, headers={"location": target})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)
    feed = Feed("giro", 60, lambda c: fetch_bytes(c, URL))
    assert await feed.refresh(client) is False
    assert feed.error
    assert set(requests) == {"https"} and len(requests) <= 6


async def test_query_already_in_url_is_kept():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200)

    await fetch_bytes(mock_client(handler), URL + "?type=SRI")
    assert seen == [URL + "?type=SRI"]


async def test_wake_asks_again_at_once_even_during_a_download():
    calls = []

    async def fetch(_client):
        calls.append(len(calls))
        if len(calls) == 1:
            feed.wake()
        return "dato"

    feed = Feed("prova", 3600, fetch)
    task = asyncio.create_task(feed.run(None, lambda: None))
    try:
        async with asyncio.timeout(5):
            while len(calls) < 2:
                await asyncio.sleep(0)
            feed.wake()
            while len(calls) < 3:
                await asyncio.sleep(0)
        for _ in range(20):
            await asyncio.sleep(0)
        assert len(calls) == 3
    finally:
        task.cancel()
