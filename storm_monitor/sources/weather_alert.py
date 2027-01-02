"""Allerta meteo-idrogeologica: Bollettino di criticità della Protezione Civile.

Un archivio a indirizzo fisso contiene i livelli di oggi e di domani per ogni zona di
allerta e i confini delle zone. La zona si cerca qui: la posizione non esce dal monitor.
"""

import asyncio
import io
import re
import struct
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import httpx
import numpy as np

from storm_monitor.feeds import CONNECT_TIMEOUT_S, TIMEOUT_S, USER_AGENT, fetch_bytes

INTERVAL_S = 1800
URL = (
    "https://raw.githubusercontent.com/pcm-dpc/"
    "DPC-Bollettini-Criticita-Idrogeologica-Idraulica/master/files/all/latest_all.zip"
)
# In ordine di gravità; None è un livello non comunicato.
LEVELS = ("none", "yellow", "orange", "red")
RISKS = {"Temporali": "storms", "Idraulico": "hydraulic", "Idrogeo": "hydrogeological"}
# Una stazione sulla costa può cadere poco fuori dal confine semplificato.
COAST_KM = 5
_WORDS = {
    "NESSUNA ALLERTA": "none",
    "ALLERTA GIALLA": "yellow",
    "ALLERTA ARANCIONE": "orange",
    "ALLERTA ROSSA": "red",
}
_MAX_FILE_BYTES = 20 * 1024 * 1024
_NAME = re.compile(r"([0-9]{8}_[0-9]{4})_today\.shp")
_POLYGON = 5
_KM_PER_DEGREE = 111.2

Levels = dict[str, str | None]


@dataclass(frozen=True)
class Zone:
    name: str
    today: Levels
    tomorrow: Levels
    # Un anello per elemento, punti (longitudine, latitudine).
    rings: tuple[np.ndarray, ...] = field(repr=False, compare=False)


@dataclass(frozen=True)
class Bulletin:
    issued: datetime  # ora italiana, senza fuso
    zones: tuple[Zone, ...] = field(repr=False)
    _found: dict = field(default_factory=dict, repr=False, compare=False)

    def zone_at(self, place: tuple[float, float]) -> Zone | None:
        """Zona di una posizione (latitudine, longitudine); None fuori dall'Italia."""
        if place not in self._found:
            self._found[place] = _find_zone(self.zones, *place)
        return self._found[place]

    def days(self, zone: Zone, today: date) -> tuple[Levels | None, Levels | None]:
        """Livelli per oggi e domani; dopo mezzanotte il «domani» di ieri vale oggi."""
        levels = {
            self.issued.date(): zone.today,
            self.issued.date() + timedelta(days=1): zone.tomorrow,
        }
        return levels.get(today), levels.get(today + timedelta(days=1))


def worst(levels: Levels | None) -> str | None:
    """Livello più grave; None se nessuna allerta è certa."""
    if levels is None:
        return None
    known = [level for level in levels.values() if level is not None]
    top = max(known, key=LEVELS.index, default="none")
    return None if top == "none" and None in levels.values() else top


def view(
    bulletin: Bulletin | None, place: tuple[float, float] | None, today: date, *, stale: bool
) -> dict | None:
    """Allerta da mostrare; None senza posizione o fuori dall'Italia.

    Se la fonte è ferma un'allerta nota resta, ma «nessuna allerta» non si può più dire.
    """
    if place is None:
        return None
    unavailable = {"level": None}
    if bulletin is None:
        return unavailable
    zone = bulletin.zone_at(place)
    if zone is None:
        return None
    first, second = bulletin.days(zone, today)
    if first is None:
        return unavailable
    tops = [worst(first), *([worst(second)] if second else [])]
    level = max((top for top in tops if top), key=LEVELS.index, default=None)
    if level in (None, "none") and (stale or None in tops):
        return unavailable
    return {
        "level": level,
        "zone": zone.name,
        "issued": bulletin.issued.isoformat(timespec="minutes"),
        "today": first,
        "tomorrow": second,
    }


# --- Lettura dell'archivio ----------------------------------------------------


def _level(text: str) -> str | None:
    return next((level for words, level in _WORDS.items() if text.upper().endswith(words)), None)


def _table(data: bytes) -> list[dict[str, str]]:
    """Righe di una tabella dBase."""
    count, header, size = struct.unpack_from("<IHH", data, 4)
    fields, offset = [], 32
    while data[offset] != 0x0D:
        name = data[offset : offset + 11].split(b"\0")[0].decode("ascii")
        fields.append((name, data[offset + 16]))
        offset += 32
    if header + count * size > len(data):
        raise ValueError("tabella incompleta")
    rows = []
    for index in range(count):
        position = header + index * size + 1
        row = {}
        for name, length in fields:
            row[name] = data[position : position + length].decode("cp1252", "replace").strip()
            position += length
        rows.append(row)
    return rows


def _shapes(data: bytes) -> list[tuple[np.ndarray, ...]]:
    """Anelli di ogni poligono di uno shapefile."""
    shapes, offset = [], 100
    while offset < len(data):
        words = struct.unpack_from(">i", data, offset + 4)[0]
        start = offset + 8
        offset = start + words * 2
        if words < 2 or offset > len(data):
            raise ValueError("confini incompleti")
        if struct.unpack_from("<i", data, start)[0] != _POLYGON:
            raise ValueError("confini non riconosciuti")
        parts, count = struct.unpack_from("<2i", data, start + 36)
        if parts < 1 or count < 1 or 44 + parts * 4 + count * 16 > words * 2:
            raise ValueError("confini incompleti")
        starts = struct.unpack_from(f"<{parts}i", data, start + 44)
        points = np.frombuffer(data, "<f8", count * 2, start + 44 + parts * 4).reshape(-1, 2)
        if not np.isfinite(points).all():
            raise ValueError("confini non validi")
        shapes.append(tuple(np.split(points, starts[1:])))
    return shapes


def parse_bulletin(data: bytes) -> Bulletin:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [match for name in archive.namelist() if (match := _NAME.fullmatch(name))]
            if len(names) != 1:
                raise ValueError("bollettino non riconosciuto")
            stamp = names[0][1]

            def read(suffix: str) -> bytes:
                info = archive.getinfo(f"{stamp}_{suffix}")
                if info.file_size > _MAX_FILE_BYTES:
                    raise ValueError("bollettino troppo grande")
                return archive.read(info)

            today, tomorrow = _table(read("today.dbf")), _table(read("tomorrow.dbf"))
            shapes = _shapes(read("today.shp"))
        # Le righe si abbinano per posizione: devono essere le stesse zone.
        codes = [row["Zona_all"] for row in today]
        if not codes or len(shapes) != len(codes) or codes != [r["Zona_all"] for r in tomorrow]:
            raise ValueError("zone non corrispondenti")
        zones = tuple(
            Zone(
                # La fonte perde alcuni apostrofi: «Valle d?Aosta».
                re.sub(r"(?<=\w)\?(?=\w)", "'", first["Nome_zona"]),
                {risk: _level(first[column]) for column, risk in RISKS.items()},
                {risk: _level(second[column]) for column, risk in RISKS.items()},
                rings,
            )
            for first, second, rings in zip(today, tomorrow, shapes, strict=True)
        )
        return Bulletin(datetime.strptime(stamp, "%Y%m%d_%H%M"), zones)
    except (KeyError, IndexError, struct.error, zipfile.BadZipFile, RuntimeError) as exc:
        raise ValueError("bollettino non valido") from exc


# --- Ricerca della zona -------------------------------------------------------


def _inside(rings: tuple[np.ndarray, ...], lat: float, lon: float) -> bool:
    """Pari o dispari: vale anche per isole e buchi."""
    crossings = 0
    for ring in rings:
        (x1, y1), (x2, y2) = ring[:-1].T, ring[1:].T
        across = (y1 > lat) != (y2 > lat)
        x1, y1, x2, y2 = x1[across], y1[across], x2[across], y2[across]
        crossings += np.count_nonzero(lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1))
    return crossings % 2 == 1


def _border_km(rings: tuple[np.ndarray, ...], lat: float, lon: float) -> float:
    scale = np.array([_KM_PER_DEGREE * np.cos(np.radians(lat)), _KM_PER_DEGREE])
    nearest = np.inf
    for ring in rings:
        points = (ring - (lon, lat)) * scale
        start, along = points[:-1], np.diff(points, axis=0)
        length = np.maximum((along**2).sum(axis=1), 1e-12)
        where = np.clip(-(start * along).sum(axis=1) / length, 0, 1)
        distance = np.hypot(*(start + along * where[:, None]).T)
        nearest = min(nearest, distance.min(initial=np.inf))
    return float(nearest)


def _find_zone(zones: tuple[Zone, ...], lat: float, lon: float) -> Zone | None:
    for zone in zones:
        if _inside(zone.rings, lat, lon):
            return zone
    distances = [_border_km(zone.rings, lat, lon) for zone in zones]
    index = int(np.argmin(distances))
    return zones[index] if distances[index] <= COAST_KM else None


# --- Scarico ------------------------------------------------------------------


class AlertSource:
    """Scarica l'archivio, di alcuni MB, solo quando è cambiato."""

    def __init__(self) -> None:
        self._etag: str | None = None
        self._bulletin: Bulletin | None = None

    async def fetch(self, client: httpx.AsyncClient) -> Bulletin:
        async with asyncio.timeout(TIMEOUT_S):
            response = await client.head(
                URL,
                headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
                timeout=httpx.Timeout(TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
                follow_redirects=False,
            )
        response.raise_for_status()
        etag = response.headers.get("etag")
        if self._bulletin is None or etag is None or etag != self._etag:
            _, data = await fetch_bytes(client, URL)
            self._bulletin = await asyncio.to_thread(parse_bulletin, data)
            self._etag = etag
        return self._bulletin
