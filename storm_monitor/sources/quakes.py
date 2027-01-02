"""Terremoti da INGV (Italia) e USGS (resto del mondo)."""

import json
import math
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

import httpx

from storm_monitor.feeds import fetch_bytes
from storm_monitor.geo import bearing_deg, distance_km

INGV_URL = "https://webservices.ingv.it/fdsnws/event/1/query"
USGS_URL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_day.geojson"
INGV_INTERVAL_S = 120
USGS_INTERVAL_S = 300

MAX_AGE = timedelta(hours=24)
# Riquadro italiano, bordi compresi: dentro vale INGV, fuori USGS.
ITALY_LAT = (35.0, 48.0)
ITALY_LON = (6.0, 19.0)
ITALY_MIN_MAGNITUDE = 2.0
WORLD_MIN_MAGNITUDE = 5.0
# Terremoti da segnalare con un avviso.
STRONG_MAGNITUDE = 4.0
STRONG_KM = 300
STRONG_AGE = timedelta(hours=1)


@dataclass(frozen=True)
class Quake:
    """Un terremoto; `place` è testo semplice ricevuto dalla fonte."""

    id: str
    time: datetime
    lat: float
    lon: float
    depth_km: float | None
    magnitude: float
    place: str


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise ValueError("numero mancante")  # noqa: TRY004 - risposta errata: sempre ValueError
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("numero non finito")
    return number


def _quake(
    id: object, when: datetime, lat: object, lon: object, depth: object, mag: object, place: object
) -> Quake:
    if not isinstance(id, str) or not id:
        raise ValueError("identificativo mancante")
    lat, lon = _number(lat), _number(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("coordinate fuori dai limiti")
    return Quake(
        id=id,
        time=when,
        lat=lat,
        lon=lon,
        depth_km=None if depth in (None, "") else _number(depth),
        magnitude=_number(mag),
        place=place.strip() if isinstance(place, str) else "",
    )


def parse_ingv(text: str) -> list[Quake]:
    """Legge il formato «text» di FDSN: campi separati da «|»."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines or not lines[0].startswith("#EventID"):
        raise ValueError("intestazione INGV assente")
    quakes = []
    for line in lines[1:]:
        fields = line.split("|")
        try:
            when = datetime.fromisoformat(fields[1])
            # INGV indica l'ora UTC senza fuso.
            when = when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)
            quakes.append(
                _quake(fields[0], when, fields[2], fields[3], fields[4], fields[10], fields[12])
            )
        except (ValueError, IndexError):
            continue
    if len(lines) > 1 and not quakes:
        raise ValueError("nessuna riga INGV leggibile")
    return quakes


def parse_usgs(data: object) -> list[Quake]:
    """Legge il GeoJSON di USGS."""
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        raise ValueError("risposta USGS non riconosciuta")
    features = data.get("features")
    if not isinstance(features, list):
        raise ValueError("elenco USGS assente")  # noqa: TRY004 - risposta errata: sempre ValueError
    quakes = []
    for feature in features:
        try:
            properties = feature["properties"]
            lon, lat, depth = feature["geometry"]["coordinates"]
            when = datetime.fromtimestamp(_number(properties["time"]) / 1000, UTC)
            quakes.append(
                _quake(
                    feature["id"], when, lat, lon, depth, properties["mag"], properties.get("place")
                )
            )
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
    if features and not quakes:
        raise ValueError("nessun evento USGS leggibile")
    return quakes


def _in_italy(quake: Quake) -> bool:
    return ITALY_LAT[0] <= quake.lat <= ITALY_LAT[1] and ITALY_LON[0] <= quake.lon <= ITALY_LON[1]


def merge_quakes(ingv: list[Quake], usgs: list[Quake], now: datetime) -> list[Quake]:
    """Unisce le due fonti per area, ultime 24 ore, dal più recente.

    La divisione per area evita i doppioni tra le due fonti.
    """
    chosen = [q for q in ingv if _in_italy(q) and q.magnitude >= ITALY_MIN_MAGNITUDE]
    chosen += [q for q in usgs if not _in_italy(q) and q.magnitude >= WORLD_MIN_MAGNITUDE]
    recent = [q for q in chosen if now - q.time <= MAX_AGE]
    return sorted(recent, key=lambda q: q.time, reverse=True)


def locate(quakes: list[Quake], place: tuple[float, float] | None) -> list[dict]:
    """Terremoti con distanza e direzione dal luogo; None se il luogo manca."""
    return [
        {
            **asdict(q),
            "distance_km": place and distance_km(*place, q.lat, q.lon),
            "bearing_deg": place and bearing_deg(*place, q.lat, q.lon),
        }
        for q in quakes
    ]


def filter_quakes(located: list[dict], min_magnitude: float, within_km: int) -> list[dict]:
    """Solo quelli richiesti; `within_km` a 0, o senza posizione, vale qualunque distanza."""
    return [
        q
        for q in located
        if q["magnitude"] >= min_magnitude
        and (not within_km or q["distance_km"] is None or q["distance_km"] <= within_km)
    ]


def strong_quake(located: list[dict], now: datetime) -> dict | None:
    """Il più forte tra quelli recenti e vicini; non dipende dal filtro scelto."""
    near = [
        q
        for q in located
        if q["magnitude"] >= STRONG_MAGNITUDE
        and q["distance_km"] is not None
        and q["distance_km"] <= STRONG_KM
        and now - q["time"] <= STRONG_AGE
    ]
    return max(near, key=lambda q: q["magnitude"], default=None)


async def fetch_ingv(client: httpx.AsyncClient) -> list[Quake]:
    """Eventi INGV delle ultime 24 ore da magnitudo 2."""
    start = datetime.now(UTC) - MAX_AGE
    params = {"format": "text", "minmag": "2", "starttime": start.strftime("%Y-%m-%dT%H:%M:%S")}
    status, body = await fetch_bytes(client, INGV_URL, params)
    # FDSN risponde 204 quando nel periodo non ci sono eventi.
    if status == 204:
        return []
    return parse_ingv(body.decode("utf-8"))


async def fetch_usgs(client: httpx.AsyncClient) -> list[Quake]:
    """Eventi USGS di magnitudo almeno 4.5 nell'ultimo giorno."""
    _, body = await fetch_bytes(client, USGS_URL)
    return parse_usgs(json.loads(body))
