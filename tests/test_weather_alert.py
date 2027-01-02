"""Allerta della Protezione Civile: lettura, zona, validità nel tempo e avviso sul telefono."""

import io
import json
import struct
import zipfile
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from storm_monitor.app import create_app
from storm_monitor.notify import weather_alert_text
from storm_monitor.sources.weather_alert import AlertSource, parse_bulletin, view

NONE = "Assenza di fenomeni significativi prevedibili / NESSUNA ALLERTA"
YELLOW = "Ordinaria / ALLERTA GIALLA"
ORANGE = "Moderata / ALLERTA ARANCIONE"
RED = "Elevata / ALLERTA ROSSA"
UNKNOWN = "Valutazione non trasmessa"
COLUMNS = (("Zona_all", 80), ("Nome_zona", 146), ("Temporali", 80), ("Idraulico", 80), ("Idrogeo", 80))
DAY = date(2027, 1, 2)
WEST, EAST = (41.5, 12.5), (41.5, 13.5)


def table(rows):
    size = 1 + sum(length for _, length in COLUMNS)
    fields = b"".join(
        name.encode().ljust(11, b"\0") + b"C" + bytes(4) + bytes([length]) + bytes(15)
        for name, length in COLUMNS
    )
    header = struct.pack("<4xIHH20x", len(rows), 32 + len(fields) + 1, size) + fields + b"\r"
    body = b"".join(
        b" " + b"".join(v.encode("cp1252").ljust(n) for v, (_, n) in zip(row, COLUMNS, strict=True))
        for row in rows
    )
    return header + body


def square(west, south, east, north):
    return [(west, south), (west, north), (east, north), (east, south), (west, south)]


def shapes(polygons):
    data = bytes(100)
    for number, rings in enumerate(polygons, 1):
        points = [point for ring in rings for point in ring]
        starts = [sum(map(len, rings[:i])) for i in range(len(rings))]
        body = struct.pack("<i4d2i", 5, 0, 0, 0, 0, len(rings), len(points))
        body += struct.pack(f"<{len(rings)}i", *starts)
        body += b"".join(struct.pack("<2d", *point) for point in points)
        data += struct.pack(">2i", number, len(body) // 2) + body
    return data


def archive(today=(NONE,) * 3, tomorrow=(NONE,) * 3, stamp="20270102_1554", codes=("A", "B")):
    """Due zone affiancate: a ovest con un buco, a est senza allerte."""
    west = [square(12, 41, 13, 42), square(12.1, 41.1, 12.3, 41.3)]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as out:
        east = ("B", "Costa", NONE, NONE, NONE)
        out.writestr(f"{stamp}_today.dbf", table([("A", "Valle d?Aosta", *today), east]))
        out.writestr(
            f"{stamp}_tomorrow.dbf",
            table([(codes[0], "x", *tomorrow), (codes[1], *east[1:])]),
        )
        out.writestr(f"{stamp}_today.shp", shapes([west, [square(13, 41, 14, 42)]]))
    return buffer.getvalue()


def shown(data, place=WEST, day=DAY, *, stale=False):
    return view(parse_bulletin(data), place, day, stale=stale)


def test_levels_of_the_right_zone():
    data = archive((YELLOW, UNKNOWN, NONE), (ORANGE, RED, NONE))
    assert shown(data) == {
        "level": "red",
        "zone": "Valle d'Aosta",
        "issued": "2027-01-02T15:54",
        "today": {"storms": "yellow", "hydraulic": None, "hydrogeological": "none"},
        "tomorrow": {"storms": "orange", "hydraulic": "red", "hydrogeological": "none"},
    }
    assert shown(data, EAST)["level"] == "none"


def test_place_outside_every_zone():
    data = archive((ORANGE,) * 3)
    assert shown(data, (48.8, 2.3)) is None
    assert shown(data, None) is None
    # Il buco è fuori dalla zona, ma vicino al bordo vale la tolleranza della costa.
    assert shown(data, (41.5, 11.96))["zone"] == "Valle d'Aosta"
    assert shown(data, (41.5, 11.9)) is None
    assert shown(data, (41.2, 12.2)) is None


def test_after_midnight_tomorrow_becomes_today():
    data = archive((RED,) * 3, (YELLOW,) * 3)
    after = shown(data, day=DAY + timedelta(days=1))
    assert (after["level"], after["today"]["storms"], after["tomorrow"]) == ("yellow", "yellow", None)
    assert shown(data, day=DAY + timedelta(days=2)) == {"level": None}
    assert shown(data, day=DAY - timedelta(days=5)) == {"level": None}


def test_missing_data_never_means_no_alert():
    assert view(None, WEST, DAY, stale=True) == {"level": None}
    assert shown(archive(), stale=True) == {"level": None}
    assert shown(archive((NONE, UNKNOWN, NONE))) == {"level": None}
    # Un'allerta nota resta anche a fonte ferma.
    assert shown(archive((ORANGE,) * 3), stale=True)["level"] == "orange"


@pytest.mark.parametrize("data", [b"", b"PK", archive()[:-40], archive(codes=("B", "A"))])
def test_unusable_archive_is_refused(data):
    with pytest.raises(ValueError):
        parse_bulletin(data)


async def test_archive_is_downloaded_only_when_changed():
    etag, calls = ['"1"'], []

    def reply(request):
        calls.append(request.method)
        content = archive() if request.method == "GET" else b""
        return httpx.Response(200, headers={"etag": etag[0]}, content=content)

    source = AlertSource()
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        first = await source.fetch(client)
        assert await source.fetch(client) is first
        assert calls == ["HEAD", "GET", "HEAD"]
        etag[0] = '"2"'
        await source.fetch(client)
    assert calls[3:] == ["HEAD", "GET"]


def test_message_has_risks_but_not_the_zone():
    text = weather_alert_text(shown(archive((YELLOW, NONE, NONE), (ORANGE, NONE, YELLOW))))
    assert text == (
        "Allerta meteo ARANCIONE nella tua zona. Oggi: temporali gialla. "
        "Domani: temporali arancione, idrogeologico gialla. "
        "Bollettino della Protezione Civile del 02/01, ore 15:54."
    )


# --- Monitor ------------------------------------------------------------------


def monitor_with(folder, data):
    monitor = create_app(folder, start_feeds=False).state.monitor
    monitor.store.update({"qth_lat": WEST[0], "qth_lon": WEST[1], "notifications": True})
    feed = monitor.feeds["weather_alert"]
    feed.value = parse_bulletin(data)
    feed._updated_mono = feed._clock()
    sent = []
    monitor.alarm.send_notice = lambda text, done: sent.append((text, done)) or True
    return monitor, sent


def today_archive(level):
    stamp = datetime.now(UTC).astimezone().strftime("%Y%m%d_0001")
    return archive((level,) * 3, stamp=stamp)


async def test_one_message_per_bulletin_even_after_a_restart(tmp_path):
    data = today_archive(ORANGE)
    monitor, sent = monitor_with(tmp_path, data)
    monitor._feed_changed()
    monitor._feed_changed()
    assert len(sent) == 1
    # Non arrivato: si riprova, ma non subito.
    await sent[0][1](False)
    monitor._feed_changed()
    assert len(sent) == 1
    monitor._alert_retry_at = 0
    monitor._feed_changed()
    assert len(sent) == 2
    await sent[1][1](True)
    monitor._alert_retry_at = 0
    monitor._feed_changed()
    assert len(sent) == 2

    again, sent = monitor_with(tmp_path, data)
    again._feed_changed()
    assert sent == []


def test_yellow_alert_sends_nothing(tmp_path):
    monitor, sent = monitor_with(tmp_path, today_archive(YELLOW))
    monitor._feed_changed()
    assert sent == []
    state = json.loads(monitor.render(precise=True))
    assert state["weather_alert"]["level"] == "yellow"


def test_lan_gets_the_zone_of_the_approximate_place(tmp_path, monkeypatch):
    monitor, _ = monitor_with(tmp_path, today_archive(ORANGE))
    asked = []
    monkeypatch.setattr(
        "storm_monitor.sources.weather_alert._find_zone",
        lambda zones, lat, lon: asked.append((lat, lon)),
    )
    monitor.store.update({"qth_lat": 41.61, "qth_lon": 12.71})
    monitor.state(precise=False)
    assert asked == [monitor._place(precise=False)] != [(41.61, 12.71)]
