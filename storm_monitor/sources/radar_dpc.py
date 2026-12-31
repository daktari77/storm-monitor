"""Radar italiano: prodotto SRI (pioggia in mm/h) della Protezione Civile.

La griglia sorgente è di 1200×1400 celle di 1 km in Transverse Mercator; le
immagini prodotte sono su griglia regolare EPSG:3857, per Leaflet.
"""

import asyncio
import io
import json
import logging
import math
import threading
from dataclasses import dataclass
from functools import cache

import httpx
import numpy as np
from PIL import Image
from pyproj import CRS, Transformer

from storm_monitor.feeds import fetch_bytes

API_URL = "https://radar-api.protezionecivile.it"
INTERVAL_S = 300
FRAME_STEP_MS = 300_000
# Un'ora più il fotogramma attuale.
MAX_FRAMES = 13
_AT_ONCE = 2
_MAX_TIME_MS = 4_102_444_800_000  # anno 2100

WIDTH, HEIGHT = 1200, 1400
CELL_M = 1000
ORIGIN_X, ORIGIN_Y = -600_000, 650_000  # angolo in alto a sinistra, in metri
CENTER_LON, CENTER_LAT = 12.5, 42.0
NODATA = -9999
_PROJECTION = f"+proj=tmerc +lat_0={CENTER_LAT} +lon_0={CENTER_LON} +ellps=WGS84"

# Soglie in mm/h e colori del tema: turchese, giallo, ambra, rosso e viola, con le tinte intermedie.
SCALE = (
    (0.1, "#2ec4b6"),
    (1, "#8fe3d0"),
    (2, "#e6f7a8"),
    (5, "#ffe66d"),
    (10, "#ff9f1c"),
    (20, "#ff2e2e"),
    (50, "#da2366"),
    (100, "#b5179e"),
)
_THRESHOLDS = np.array([limit for limit, _ in SCALE], dtype=np.float32)
_VEIL = (128, 128, 128, 80)
_VEIL_INDEX = len(SCALE) + 1
# Indici della tavolozza: 0 trasparente, poi la scala, infine la velatura.
_PALETTE = [(0, 0, 0, 0), *((*bytes.fromhex(c[1:]), 255) for _, c in SCALE), _VEIL]
_OUTPUT_WIDTH = 1200

_log = logging.getLogger(__name__)
# httpx scrive a livello INFO l'indirizzo di ogni richiesta, firma S3 compresa.
logging.getLogger("httpx").setLevel(logging.WARNING)


@cache
def _to_grid() -> Transformer:
    return Transformer.from_crs("EPSG:4326", CRS.from_proj4(_PROJECTION), always_xy=True)


def cell_of(lat: float, lon: float) -> tuple[int, int] | None:
    """Riga e colonna della cella che contiene il punto; None fuori dalla griglia."""
    x, y = _to_grid().transform(lon, lat)
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    row, col = math.floor((ORIGIN_Y - y) / CELL_M), math.floor((x - ORIGIN_X) / CELL_M)
    return (row, col) if 0 <= row < HEIGHT and 0 <= col < WIDTH else None


def dpc_covers(lat: float, lon: float) -> bool:
    """Vero se il punto cade nella griglia (anche dove manca il dato)."""
    return cell_of(lat, lon) is not None


def _read_sri(tiff: bytes) -> np.ndarray:
    """Valori della griglia, con NaN dove manca il dato.

    Dimensioni e georiferimento si controllano sull'intestazione, prima di
    decodificare i pixel.
    """
    try:
        with Image.open(io.BytesIO(tiff), formats=["TIFF"]) as image:
            if image.size != (WIDTH, HEIGHT) or image.mode != "F":
                raise ValueError("dimensioni inattese")
            tags = image.tag_v2
            keys = tags.get(34735, ())
            projection = dict(zip(keys[4::4], keys[7::4], strict=False)).get(3075)
            if (
                tags.get(33550, ())[:2] != (CELL_M, CELL_M)
                or tags.get(33922) != (0, 0, 0, ORIGIN_X, ORIGIN_Y, 0)
                or tags.get(34736) != (CENTER_LON, CENTER_LAT)
                or projection != 1  # Transverse Mercator
            ):
                raise ValueError("georiferimento inatteso")
            values = np.array(image, dtype=np.float32)
    except ValueError:
        raise
    except Exception as exc:
        # Pillow segnala i file guasti o enormi con eccezioni di vario tipo.
        raise ValueError("file radar illeggibile") from exc
    values[~np.isfinite(values) | (values <= NODATA)] = np.nan
    return values


def sample_mm_h(tiff: bytes, lat: float, lon: float) -> float | None:
    """Pioggia nel punto; None dove non c'è dato, 0 se non piove."""
    values = _read_sri(tiff)
    cell = cell_of(lat, lon)
    if cell is None or math.isnan(values[cell]):
        return None
    return float(values[cell])


@dataclass(frozen=True)
class _Grid:
    """Per ogni pixel di uscita l'indice della cella sorgente, -1 se fuori."""

    bounds: tuple[float, float, float, float]
    index: np.ndarray


_grid_lock = threading.Lock()
_grid_cache: list[_Grid] = []


def _output_grid() -> _Grid:
    """Griglia di uscita, calcolata una volta sola anche con più thread."""
    with _grid_lock:
        if not _grid_cache:
            _grid_cache.append(_build_grid())
        return _grid_cache[0]


def _build_grid() -> _Grid:
    transformer = _to_grid()
    # I limiti geografici si trovano percorrendo il bordo della griglia sorgente.
    across = np.linspace(ORIGIN_X, ORIGIN_X + WIDTH * CELL_M, 401)
    down = np.linspace(ORIGIN_Y - HEIGHT * CELL_M, ORIGIN_Y, 401)
    edge_x = np.concatenate([across, across, np.full(401, across[0]), np.full(401, across[-1])])
    edge_y = np.concatenate([np.full(401, down[0]), np.full(401, down[-1]), down, down])
    lons, lats = transformer.transform(edge_x, edge_y, direction="INVERSE")
    west, east = float(lons.min()), float(lons.max())
    south, north = float(lats.min()), float(lats.max())

    # In EPSG:3857 la x è lineare nella longitudine e la y in asinh(tan(lat)).
    top, bottom = (math.asinh(math.tan(math.radians(lat))) for lat in (north, south))
    height = round(_OUTPUT_WIDTH * (top - bottom) / math.radians(east - west))
    lon = west + (np.arange(_OUTPUT_WIDTH) + 0.5) * (east - west) / _OUTPUT_WIDTH
    merc = top - (np.arange(height) + 0.5) * (top - bottom) / height
    lat = np.degrees(np.arctan(np.sinh(merc)))
    x, y = transformer.transform(*np.meshgrid(lon, lat))
    col = np.floor((x - ORIGIN_X) / CELL_M).astype(np.int32)
    row = np.floor((ORIGIN_Y - y) / CELL_M).astype(np.int32)
    inside = (col >= 0) & (col < WIDTH) & (row >= 0) & (row < HEIGHT)
    index = np.where(inside, row * WIDTH + col, -1).astype(np.int32)
    return _Grid((south, west, north, east), index)


@dataclass(frozen=True)
class RadarFrame:
    """Un fotogramma pronto per la mappa.

    `bounds` è (sud, ovest, nord, est) in gradi, per un'immagine regolare in
    EPSG:3857. `coverage` ha un bit per cella sorgente: 1 dove c'è il dato.
    """

    png: bytes
    bounds: tuple[float, float, float, float]
    coverage: bytes = b""

    def has_data(self, lat: float, lon: float) -> bool:
        cell = cell_of(lat, lon)
        if cell is None or not self.coverage:
            return False
        byte, bit = divmod(cell[0] * WIDTH + cell[1], 8)
        return bool(self.coverage[byte] & (0x80 >> bit))


def render_sri(tiff: bytes) -> RadarFrame:
    """Trasforma un file SRI in PNG a tavolozza su griglia EPSG:3857."""
    values = _read_sri(tiff).ravel()
    valid = ~np.isnan(values)
    codes = np.searchsorted(_THRESHOLDS, values, side="right").astype(np.uint8)
    codes[~valid] = _VEIL_INDEX
    grid = _output_grid()
    pixels = np.where(grid.index >= 0, codes[grid.index], np.uint8(_VEIL_INDEX))
    image = Image.fromarray(pixels.astype(np.uint8))
    image.putpalette([channel for colour in _PALETTE for channel in colour[:3]])
    out = io.BytesIO()
    image.save(out, "PNG", transparency=bytes(colour[3] for colour in _PALETTE))
    return RadarFrame(out.getvalue(), grid.bounds, np.packbits(valid).tobytes())


class RadarHistory:
    """Fotogrammi in memoria, per ora in millisecondi: al massimo un'ora."""

    def __init__(self) -> None:
        self._frames: dict[int, RadarFrame] = {}

    def __contains__(self, time_ms: int) -> bool:
        return time_ms in self._frames

    def add(self, time_ms: int, frame: RadarFrame) -> None:
        self._frames[time_ms] = frame
        oldest = max(self._frames) - (MAX_FRAMES - 1) * FRAME_STEP_MS
        kept = sorted(t for t in self._frames if t >= oldest)[-MAX_FRAMES:]
        self._frames = {t: self._frames[t] for t in kept}

    def times(self) -> list[int]:
        return list(self._frames)

    def get(self, time_ms: int) -> RadarFrame | None:
        return self._frames.get(time_ms)

    def newest(self) -> RadarFrame | None:
        return next(reversed(self._frames.values()), None)


def check_download_url(url: object) -> str:
    """Accetta solo indirizzi https su *.amazonaws.com; l'errore non li ripete."""
    try:
        parsed = httpx.URL(url)
    except (TypeError, httpx.InvalidURL):
        raise ValueError("indirizzo di scaricamento non valido") from None
    if parsed.scheme != "https" or not parsed.host.endswith(".amazonaws.com") or parsed.userinfo:
        raise ValueError("indirizzo di scaricamento non ammesso")
    return url


def _latest_time(body: bytes) -> int:
    try:
        time_ms = json.loads(body)["lastProducts"][0]["time"]
    except (KeyError, IndexError, TypeError):
        raise ValueError("elenco dei prodotti incompleto") from None
    if type(time_ms) is not int or not 0 < time_ms < _MAX_TIME_MS:
        raise ValueError("ora del prodotto non valida")
    return time_ms


class DpcRadar:
    """Scarica nella storia i fotogrammi dell'ultima ora che mancano."""

    def __init__(self, history: RadarHistory) -> None:
        self.history = history

    async def fetch(self, client: httpx.AsyncClient) -> int:
        """Rende l'ora del fotogramma più recente; errore se non si riesce ad averlo."""
        _, body = await fetch_bytes(client, f"{API_URL}/findLastProductByType", {"type": "SRI"})
        latest = _latest_time(body)
        gate = asyncio.Semaphore(_AT_ONCE)

        async def add(time_ms: int) -> None:
            async with gate:
                try:
                    self.history.add(time_ms, await self._frame(client, time_ms))
                except Exception as exc:  # noqa: BLE001 - un fotogramma guasto non ferma gli altri
                    # Solo il tipo: il testo può contenere l'indirizzo firmato.
                    _log.warning("Fotogramma radar saltato (%s)", type(exc).__name__)

        # Dal più recente, così il primo a comparire è quello che serve di più.
        wanted = (latest - i * FRAME_STEP_MS for i in range(MAX_FRAMES))
        await asyncio.gather(*[add(t) for t in wanted if t not in self.history])
        if latest not in self.history:
            raise ValueError("fotogramma più recente non disponibile")
        return latest

    async def _frame(self, client: httpx.AsyncClient, time_ms: int) -> RadarFrame:
        request = {"productType": "SRI", "productDate": time_ms}
        _, body = await fetch_bytes(client, f"{API_URL}/downloadProduct", json_body=request)
        reply = json.loads(body)
        url = check_download_url(reply.get("url") if isinstance(reply, dict) else None)
        _, tiff = await fetch_bytes(client, url, follow_redirects=False)
        return await asyncio.to_thread(render_sri, tiff)
