import asyncio
import io
import json
import logging
import math
import struct
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageFile, TiffImagePlugin
from pyproj import Transformer

from storm_monitor import app as app_module
from storm_monitor import feeds
from storm_monitor.app import create_app
from storm_monitor.sources import radar_dpc, rainviewer
from storm_monitor.sources.radar_dpc import (
    RadarFrame,
    RadarHistory,
    dpc_covers,
    render_sri,
    sample_mm_h,
)

FIXTURE = Path(__file__).parent / "fixtures" / "sri.tif"
STEP = 300_000
T0 = 1_798_579_200_000
NODATA_POINT = (45.0, 8.0)
DRY_POINT = (42.1, 12.5)
TMERC = "+proj=tmerc +lat_0=42 +lon_0=12.5 +ellps=WGS84"
TO_GRID = Transformer.from_crs("EPSG:4326", TMERC, always_xy=True)
SIGNED = "https://bucket.s3.eu-south-1.amazonaws.com/a.tif?X-Amz-Signature=segretissimo"


# --- File di prova ------------------------------------------------------------


def cell(lat, lon):
    """Riga e colonna della cella sorgente che contiene il punto."""
    x, y = TO_GRID.transform(lon, lat)
    return int((650_000 - y) // 1000), int((x + 600_000) // 1000)


def make_tiff(values, *, origin=(12.5, 42.0), tiepoint=(-600000.0, 650000.0), projection=1):
    """GeoTIFF con i tag osservati nei file SRI veri."""
    tags = TiffImagePlugin.ImageFileDirectory_v2()
    doubles = {
        33550: (1000.0, 1000.0, 0.0),
        33922: (0.0, 0.0, 0.0, *tiepoint, 0.0),
        34736: origin,
    }
    for tag, value in doubles.items():
        tags.tagtype[tag] = 12
        tags[tag] = value
    keys = (1, 1, 0, 3, 1024, 0, 1, 1, 2048, 0, 1, 4326, 3075, 0, 1, projection)
    tags.tagtype[34735] = 3
    tags[34735] = keys
    out = io.BytesIO()
    Image.fromarray(values).save(out, "TIFF", tiffinfo=tags, compression="tiff_lzw")
    return out.getvalue()


@cache
def synthetic_sri(wet=((42.0, 12.5),), rate=10.0, **tags):
    """-9999 ovunque, 0 in un rettangolo, `rate` in blocchi di 3×3 celle sui punti dati."""
    values = np.full((1400, 1200), -9999, dtype=np.float32)
    values[450:1250, 300:900] = 0
    for lat, lon in wet:
        row, col = cell(lat, lon)
        values[row - 1 : row + 2, col - 1 : col + 2] = rate
    return make_tiff(values, **tags)


def pixels(frame):
    return np.array(Image.open(io.BytesIO(frame.png)).convert("RGBA"))


def mercator(lat):
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def alpha_at(frame, lat, lon):
    """Opacità del pixel che Leaflet mette sul punto, con i limiti in EPSG:3857."""
    south, west, north, east = frame.bounds
    image = pixels(frame)
    height, width = image.shape[:2]
    col = int((lon - west) / (east - west) * width)
    row = int((mercator(north) - mercator(lat)) / (mercator(north) - mercator(south)) * height)
    return image[row, col, 3]


# --- Elaborazione -------------------------------------------------------------


def test_known_point_lands_in_place():
    frame = render_sri(synthetic_sri())
    assert alpha_at(frame, 42.0, 12.5) > 0
    assert alpha_at(frame, *DRY_POINT) == 0


# Centro e due angoli opposti della griglia.
@pytest.mark.parametrize("point", [(42.0, 12.5), (46.8, 7.2), (36.3, 17.6)])
def test_placement_within_one_cell(point):
    frame = render_sri(synthetic_sri(wet=(point,)))
    south, west, north, east = frame.bounds
    image = pixels(frame)
    height, width = image.shape[:2]
    rows, cols = np.nonzero(image[:, :, 3] == 255)
    lon = west + (cols.mean() + 0.5) / width * (east - west)
    top, bottom = mercator(north), mercator(south)
    merc = top - (rows.mean() + 0.5) / height * (top - bottom)
    lat = math.degrees(2 * math.atan(math.exp(merc)) - math.pi / 2)
    # Il blocco di prova è centrato sul centro della cella che contiene il punto.
    row, col = cell(*point)
    x, y = TO_GRID.transform(lon, lat)
    assert abs(x - (col * 1000 + 500 - 600_000)) < 1000
    assert abs(y - (650_000 - row * 1000 - 500)) < 1000


def test_png_is_about_1200_wide_and_veils_nodata():
    frame = render_sri(synthetic_sri())
    assert Image.open(io.BytesIO(frame.png)).width == 1200
    assert 0 < alpha_at(frame, *NODATA_POINT) < 255
    south, west, north, east = frame.bounds
    assert 34 < south < 36 and 4 < west < 6 and 47 < north < 49 and 19 < east < 22


@pytest.mark.parametrize(
    ("rate", "index"),
    [(0.05, None), (0.1, 0), (1, 1), (2, 2), (5, 3), (10, 4), (20, 5), (50, 6), (500, 7)],
)
def test_colour_scale(rate, index):
    frame = render_sri(synthetic_sri(rate=rate))
    colours = {tuple(c) for c in pixels(frame).reshape(-1, 4) if c[3] == 255}
    if index is None:
        assert not colours
    else:
        colour = radar_dpc.SCALE[index][1]
        assert colours == {(*bytes.fromhex(colour[1:]), 255)}


def test_nodata_differs_from_no_rain():
    assert sample_mm_h(synthetic_sri(), *NODATA_POINT) is None
    assert sample_mm_h(synthetic_sri(), *DRY_POINT) == 0
    assert sample_mm_h(synthetic_sri(), 42.0, 12.5) == 10
    assert sample_mm_h(synthetic_sri(), 60.0, 12.5) is None


def test_frame_knows_where_it_has_data():
    frame = render_sri(synthetic_sri())
    assert frame.has_data(*DRY_POINT)
    assert not frame.has_data(*NODATA_POINT)
    assert not frame.has_data(51.5, 0.0)


def test_dpc_covers():
    assert dpc_covers(41.9, 12.5)
    assert not dpc_covers(51.5, 0.0)


@pytest.mark.parametrize(
    "tags", [{"origin": (10.0, 42.0)}, {"tiepoint": (0.0, 0.0)}, {"projection": 7}]
)
def test_unexpected_projection_is_refused(tags):
    with pytest.raises(ValueError, match="georiferimento"):
        render_sri(make_tiff(np.zeros((1400, 1200), np.float32), **tags))


def test_wrong_size_and_not_a_tiff_are_refused():
    for data in (make_tiff(np.zeros((10, 10), np.float32)), b"<html>errore</html>", b""):
        with pytest.raises(ValueError):
            render_sri(data)


@pytest.mark.filterwarnings("ignore::UserWarning")
def test_truncated_tiff_is_refused():
    with pytest.raises(ValueError):
        render_sri(synthetic_sri()[:2000])


def resized(tiff, width, height):
    """Cambia le dimensioni dichiarate, senza toccare i dati."""
    data = bytearray(tiff)
    order = "<" if data[:2] == b"II" else ">"
    start = struct.unpack_from(order + "I", data, 4)[0]
    for entry in range(struct.unpack_from(order + "H", data, start)[0]):
        offset = start + 2 + entry * 12
        tag = struct.unpack_from(order + "H", data, offset)[0]
        if tag in (256, 257):
            size = width if tag == 256 else height
            struct.pack_into(order + "HHII", data, offset, tag, 4, 1, size)
    return bytes(data)


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
@pytest.mark.parametrize("side", [1201, 10_000, 20_000])
def test_oversized_tiff_is_refused(side, monkeypatch):
    def decode(self):
        pytest.fail("decodifica dei pixel")

    data = resized(synthetic_sri(), side, side)
    monkeypatch.setattr(ImageFile.ImageFile, "load", decode)
    with pytest.raises(ValueError):
        render_sri(data)


def test_real_file():
    data = FIXTURE.read_bytes()
    frame = render_sri(data)
    assert sample_mm_h(data, 41.9, 12.5) is not None
    assert sample_mm_h(data, 35.2, 5.0) is None
    assert frame.has_data(41.9, 12.5)


# --- Storia -------------------------------------------------------------------


def frame(tag=b""):
    return RadarFrame(tag, (35.0, 5.0, 48.0, 21.0))


def test_history_is_sorted_deduplicated_and_short():
    history = RadarHistory()
    for i in (3, 1, 2, 3, 0):
        history.add(T0 + i * STEP, frame())
    assert history.times() == [T0 + i * STEP for i in range(4)]
    for i in range(20):
        history.add(T0 + i * STEP, frame())
    assert history.times() == [T0 + i * STEP for i in range(7, 20)]
    assert history.get(T0) is None


def test_history_drops_frames_older_than_one_hour():
    history = RadarHistory()
    history.add(T0, frame())
    history.add(T0 + 100 * STEP, frame(b"nuovo"))
    assert history.times() == [T0 + 100 * STEP]
    assert history.newest().png == b"nuovo"


# --- Scaricamento -------------------------------------------------------------


class Dpc:
    """Server finto: elenco, indirizzo firmato e file."""

    def __init__(self, latest=T0):
        self.latest = latest
        self.broken = set()
        self.asked = []
        self.active = self.peak = 0

    async def __call__(self, request):
        if request.url.path == "/findLastProductByType":
            product = {"productType": "SRI", "time": self.latest, "period": "PT5M"}
            return httpx.Response(200, json={"total": 1, "lastProducts": [product]})
        if request.method == "POST":
            body = json.loads(request.content)
            assert body["productType"] == "SRI"
            self.asked.append(body["productDate"])
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0.01)
            self.active -= 1
            url = f"{SIGNED}&t={body['productDate']}"
            return httpx.Response(200, json={"bucket": "b", "key": "k", "url": url})
        if int(request.url.params["t"]) in self.broken:
            return httpx.Response(403, text="scaduto")
        return httpx.Response(200, content=b"tiff")


@pytest.fixture
def fake_render(monkeypatch):
    monkeypatch.setattr(radar_dpc, "render_sri", frame)


def client_for(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def times(last, count=13):
    return [last - i * STEP for i in reversed(range(count))]


async def test_backfill_two_at_a_time_then_only_new(fake_render):
    server, history = Dpc(), RadarHistory()
    source = radar_dpc.DpcRadar(history)
    async with client_for(server) as client:
        assert await source.fetch(client) == T0
        assert history.times() == times(T0)
        assert server.peak == 2
        server.asked.clear()
        server.latest = T0 + STEP
        await source.fetch(client)
    assert server.asked == [T0 + STEP]
    assert history.times() == times(T0 + STEP)


async def test_broken_frame_is_skipped_and_gaps_are_filled(fake_render, caplog):
    caplog.set_level(logging.DEBUG)
    server, history = Dpc(), RadarHistory()
    server.broken = {T0 - 2 * STEP}
    source = radar_dpc.DpcRadar(history)
    async with client_for(server) as client:
        await source.fetch(client)
        assert history.times() == [t for t in times(T0) if t != T0 - 2 * STEP]
        # Dopo un'interruzione di mezz'ora si riempie il buco.
        server.broken, server.asked = set(), []
        server.latest = T0 + 6 * STEP
        await source.fetch(client)
    assert history.times() == times(T0 + 6 * STEP)
    assert sorted(server.asked) == [T0 - 2 * STEP, *times(T0 + 6 * STEP, 6)]
    assert "segretissimo" not in caplog.text


async def test_missing_newest_frame_is_an_error(fake_render, caplog):
    caplog.set_level(logging.DEBUG)
    server, history = Dpc(), RadarHistory()
    server.broken = {T0}
    feed = feeds.Feed("dpc", 300, radar_dpc.DpcRadar(history).fetch)
    async with client_for(server) as client:
        assert not await feed.refresh(client)
    assert feed.stale and feed.error == "risposta non valida"
    assert history.times() == times(T0)[:-1]
    assert "segretissimo" not in caplog.text


@pytest.mark.parametrize(
    "reply",
    [
        {},
        {"lastProducts": []},
        {"lastProducts": [{"time": "ora"}]},
        {"lastProducts": [{"time": True}]},
        {"lastProducts": [{"time": 10**18}]},
        [],
    ],
)
async def test_invalid_product_list(reply):
    async with client_for(lambda _: httpx.Response(200, json=reply)) as client:
        with pytest.raises(ValueError):
            await radar_dpc.DpcRadar(RadarHistory()).fetch(client)


@pytest.mark.parametrize(
    "url",
    [
        "http://bucket.s3.amazonaws.com/a.tif",
        "https://evil.example/a.tif",
        "https://amazonaws.com.evil.example/a.tif",
        "https://evil-amazonaws.com/a.tif",
        "https://evil.example/?x=.amazonaws.com",
        "https://evil.example\\@bucket.amazonaws.com/a.tif",
        "ftp://bucket.amazonaws.com/a",
        "",
        None,
    ],
)
def test_download_url_host_is_checked(url):
    with pytest.raises(ValueError) as error:
        radar_dpc.check_download_url(url)
    assert not url or url not in str(error.value)


def test_download_url_accepted():
    assert radar_dpc.check_download_url(SIGNED) == SIGNED


async def test_post_keeps_the_limits(monkeypatch):
    seen = []

    def handler(request):
        seen.append((request.method, json.loads(request.content)))
        if request.url.path == "/via":
            return httpx.Response(307, headers={"location": "https://altro.example/"})
        return httpx.Response(200, content=b"x" * 20)

    async with client_for(handler) as client:
        url = "https://api.example/"
        assert await feeds.fetch_bytes(client, url, json_body={"a": 1}) == (200, b"x" * 20)
        with pytest.raises(httpx.HTTPError):
            await feeds.fetch_bytes(client, url + "via", json_body={})
        monkeypatch.setattr(feeds, "MAX_BYTES", 10)
        with pytest.raises(feeds.ResponseTooLarge):
            await feeds.fetch_bytes(client, url, json_body={})
    assert seen[0] == ("POST", {"a": 1})
    assert len(seen) == 3


# --- RainViewer ---------------------------------------------------------------


def weather_maps(host="https://tilecache.rainviewer.com", count=13, latest=T0):
    past = [{"time": latest // 1000 - i * 600, "path": f"/v2/radar/ab{i:02}"} for i in range(count)]
    return {"version": "2.0", "host": host, "radar": {"past": past, "nowcast": []}}


def test_parse_rainviewer():
    parsed = rainviewer.parse_rainviewer(weather_maps())
    assert len(parsed) == 13
    assert parsed == sorted(parsed)
    when, template = parsed[-1]
    assert when == datetime.fromtimestamp(T0 // 1000, UTC)
    expected = "https://tilecache.rainviewer.com/v2/radar/ab00/256/{z}/{x}/{y}/2/1_1.png"
    assert template == expected


@pytest.mark.parametrize(
    "host",
    [
        "http://tilecache.rainviewer.com",
        "https://rainviewer.com.evil.example",
        "https://evilrainviewer.com",
        "https://tilecache.rainviewer.com@evil.example",
        "https://tilecache.rainviewer.com/x",
        "https://evil.example/.rainviewer.com",
        None,
    ],
)
def test_rainviewer_host_is_checked(host):
    with pytest.raises(ValueError):
        rainviewer.parse_rainviewer(weather_maps(host))


def test_rainviewer_skips_broken_entries():
    data = weather_maps(count=2)
    data["radar"]["past"] += [None, {"time": "x", "path": "/v2/radar/a"}, {"time": 1}]
    data["radar"]["past"].append({"time": 2, "path": "/v2/../{z}"})
    assert len(rainviewer.parse_rainviewer(data)) == 2
    for broken in ({}, [], weather_maps(count=0)):
        with pytest.raises(ValueError):
            rainviewer.parse_rainviewer(broken)


# --- Server -------------------------------------------------------------------


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path, start_feeds=False)


@pytest.fixture
def local(app):
    return TestClient(app, client=("127.0.0.1", 5000), base_url="http://localhost:8080")


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


async def fill(app, *, dpc=True, rv=True, rv_latest=T0):
    """Riempie le fonti radar senza rete; rende l'orologio che le fa invecchiare."""
    monitor, clock = app.state.monitor, Clock()

    async def dpc_fetch(_client):
        monitor.radar_history.add(T0, render_sri(synthetic_sri()))
        return T0

    async def rv_fetch(_client):
        return rainviewer.parse_rainviewer(weather_maps(latest=rv_latest))

    for name, wanted, fetch in (("dpc", dpc, dpc_fetch), ("rainviewer", rv, rv_fetch)):
        feed = monitor.feeds[name]
        monitor.feeds[name] = feeds.Feed(name, feed.interval_s, fetch, clock=clock)
        if wanted:
            await monitor.feeds[name].refresh(None)
    return clock


class Wall:
    """Ora del monitor, ferma finché il test non la sposta."""

    def __init__(self):
        self.minutes = 5.0

    def __call__(self):
        return datetime.fromtimestamp(T0 / 1000, UTC) + timedelta(minutes=self.minutes)


@pytest.fixture(autouse=True)
def wall(monkeypatch):
    clock = Wall()
    monkeypatch.setattr(app_module, "utc_now", clock)
    return clock


def set_qth(local, lat, lon):
    assert local.put("/api/settings", json={"qth_lat": lat, "qth_lon": lon}).status_code == 200


def radar(local):
    return local.get("/api/radar").json()


async def test_fallback_when_dpc_stale_or_outside(app, local):
    clock = await fill(app)
    assert radar(local)["provider"] == "dpc"  # senza QTH
    set_qth(local, *DRY_POINT)
    assert radar(local)["provider"] == "dpc"
    set_qth(local, *NODATA_POINT)
    assert radar(local)["provider"] == "rainviewer"
    set_qth(local, 51.5, 0.0)
    assert radar(local)["provider"] == "rainviewer"
    set_qth(local, *DRY_POINT)
    clock.now = 901
    assert radar(local)["provider"] == "rainviewer"


async def test_radar_unavailable(app, local):
    empty = radar(local)
    assert empty["provider"] is None and empty["frames"] == []
    await fill(app, rv=False)
    set_qth(local, 51.5, 0.0)
    assert radar(local)["provider"] is None
    assert local.get("/api/state").json()["radar"] == {
        "provider": None,
        "latest": None,
        "frames": 0,
        "old": False,
    }


async def test_dpc_reply_and_png(app, local):
    await fill(app)
    reply = radar(local)
    (only,) = reply["frames"]
    assert only["url"] == f"/api/radar/{T0}.png"
    assert only["time"] == datetime.fromtimestamp(T0 / 1000, UTC).isoformat()
    assert len(only["bounds"]) == 4
    assert reply["scale"][0] == [0.1, radar_dpc.SCALE[0][1]]
    image = local.get(only["url"])
    assert image.headers["content-type"] == "image/png"
    assert "immutable" in image.headers["cache-control"]
    assert image.content.startswith(b"\x89PNG")
    for path in (f"/api/radar/{T0 + 1}.png", "/api/radar/abc.png", "/api/radar/-1.png"):
        assert local.get(path).status_code == 404
    state = local.get("/api/state").json()
    assert state["radar"] == {"provider": "dpc", "latest": T0, "frames": 1, "old": False}


async def test_rainviewer_max_zoom_is_7(app, local):
    await fill(app, dpc=False)
    reply = radar(local)
    assert reply["provider"] == "rainviewer"
    assert reply["max_native_zoom"] == rainviewer.MAX_ZOOM == 7
    assert reply["scale"] == []  # la scala in mm/h è solo della Protezione Civile
    # Un'ora di fotogrammi: meno tile da chiedere, entro il limite di richieste.
    assert len(reply["frames"]) == 7
    assert reply["frames"][-1]["url"].endswith("/256/{z}/{x}/{y}/2/1_1.png")
    assert "bounds" not in reply["frames"][-1]


# --- Dati vecchi --------------------------------------------------------------


async def test_old_only_when_the_newest_frame_is(app, local, wall):
    await fill(app, rv=False)
    wall.minutes = 25
    assert radar(local)["old"] is False
    wall.minutes = 25.1
    reply = radar(local)
    assert (reply["provider"], reply["old"]) == ("dpc", True)
    assert local.get("/api/state").json()["radar"]["old"] is True


@pytest.mark.parametrize("behind", [0, 10])
async def test_old_dpc_stays_when_rainviewer_is_not_newer(app, local, wall, behind):
    await fill(app, rv_latest=T0 - behind * 60_000)
    wall.minutes = 40
    reply = radar(local)
    assert (reply["provider"], reply["old"]) == ("dpc", True)


async def test_old_dpc_gives_way_to_newer_rainviewer_and_comes_back(app, local, wall):
    await fill(app, rv_latest=T0 + 20 * 60_000)
    assert radar(local)["provider"] == "dpc"
    wall.minutes = 26  # passa solo il tempo: nessuna fonte cambia valore
    reply = radar(local)
    assert (reply["provider"], reply["old"]) == ("rainviewer", False)
    app.state.monitor.radar_history.add(T0 + 25 * 60_000, render_sri(synthetic_sri()))
    assert radar(local)["provider"] == "dpc"


async def test_the_switch_reaches_the_page_as_time_passes(app, local, wall, monkeypatch):
    monkeypatch.setattr(app_module, "HEARTBEAT_S", 0.05)
    await fill(app, rv_latest=T0 + 20 * 60_000)
    with local.websocket_connect("ws://localhost:8080/ws") as socket:
        assert socket.receive_json()["radar"]["provider"] == "dpc"
        wall.minutes = 26
        for _ in range(20):
            sent = socket.receive_json()["radar"]
            if sent["provider"] == "rainviewer":
                break
    assert sent["provider"] == "rainviewer"
