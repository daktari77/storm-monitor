"""Mappa della qualità dell'aria: indice europeo su una griglia attorno all'Italia.

I valori vengono dal modello CAMS, da Open-Meteo, in una sola richiesta con molti punti.
L'immagine prodotta è in EPSG:3857, per Leaflet.
"""

import io
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
import numpy as np
from PIL import Image

from storm_monitor.feeds import Dated, fetch_bytes, plausible_date
from storm_monitor.sources.air_quality import MAX_AGE, AirSource

# Nel dubbio ogni punto vale una richiesta: 210 punti all'ora sono 5040 al giorno,
# e il piano gratuito ne concede 10000.
INTERVAL_S = 3600
LATS = tuple(round(36 + 0.85 * step, 2) for step in range(15))
LONS = tuple(range(6, 20))
BOUNDS = (LATS[0], LONS[0], LATS[-1], LONS[-1])
# Indice europeo e tinta; fra una soglia e l'altra il colore sfuma. Mai rosso: è dei fulmini.
SCALE = (
    (0, "#2ec4b6"),
    (20, "#8fe3d0"),
    (40, "#ffe66d"),
    (60, "#ff9f1c"),
    (80, "#b95fa8"),
    (100, "#7b2cbf"),
)
_WIDTH = 416


@dataclass(frozen=True)
class AirMap:
    png: bytes
    time: datetime

    @property
    def time_ms(self) -> int:
        return round(self.time.timestamp() * 1000)


def parse_grid(data: object) -> tuple[np.ndarray, datetime]:
    """Indici per latitudine e longitudine crescenti, NaN dove mancano, e la loro ora."""
    if not isinstance(data, list) or len(data) != len(LATS) * len(LONS):
        raise ValueError("griglia dell'aria incompleta")
    try:
        current = [point["current"] for point in data]
        times = {item["time"] for item in current}
        values = np.array(
            [math.nan if (v := item["european_aqi"]) is None else float(v) for item in current]
        )
        # Se i punti non concordano vale l'ora più vecchia.
        at = plausible_date(datetime.fromtimestamp(min(times), UTC))
    except (KeyError, TypeError, OverflowError, OSError) as exc:
        raise ValueError("griglia dell'aria non valida") from exc
    known = values[~np.isnan(values)]
    if not known.size or not ((known >= 0) & (known <= 2000)).all():
        raise ValueError("indici dell'aria fuori dai limiti")
    return values.reshape(len(LATS), len(LONS)), at


def _between(count: int, position: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Nodo precedente e distanza da esso, fra 0 e 1."""
    first = np.clip(np.floor(position).astype(int), 0, count - 2)
    return first, position - first


def render(values: np.ndarray) -> bytes:
    """Sfumatura fra i nodi della griglia; trasparente dove manca un nodo vicino."""
    south, west, north, east = BOUNDS
    top, bottom = (math.asinh(math.tan(math.radians(lat))) for lat in (north, south))
    height = round(_WIDTH * (top - bottom) / math.radians(east - west))
    y = top - (np.arange(height) + 0.5) * (top - bottom) / height
    lat = np.degrees(np.arctan(np.sinh(y)))
    row, down = _between(len(LATS), (lat - south) / (LATS[1] - LATS[0]))
    column, across = _between(len(LONS), (np.arange(_WIDTH) + 0.5) * (len(LONS) - 1) / _WIDTH)
    down = down[:, None]
    lower = values[row][:, column] * (1 - across) + values[row][:, column + 1] * across
    upper = values[row + 1][:, column] * (1 - across) + values[row + 1][:, column + 1] * across
    index = lower * (1 - down) + upper * down

    limits = [limit for limit, _ in SCALE]
    colours = np.array([list(bytes.fromhex(colour[1:])) for _, colour in SCALE])
    known = ~np.isnan(index)
    filled = np.where(known, index, 0)
    channels = [np.interp(filled, limits, colours[:, channel]) for channel in range(3)]
    pixels = np.dstack([*channels, known * 255]).round().astype(np.uint8)
    out = io.BytesIO()
    Image.fromarray(pixels, "RGBA").save(out, "PNG")
    return out.getvalue()


async def fetch_air_map(client: httpx.AsyncClient) -> Dated[AirMap]:
    points = [(lat, lon) for lat in LATS for lon in LONS]
    params = {
        "latitude": ",".join(str(lat) for lat, _ in points),
        "longitude": ",".join(str(lon) for _, lon in points),
        "current": "european_aqi",
        "timeformat": "unixtime",
    }
    _, body = await fetch_bytes(client, AirSource.url, params)
    values, at = parse_grid(json.loads(body))
    return Dated.measured(AirMap(render(values), at), at, MAX_AGE)
