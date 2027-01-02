"""Aerei in volo attorno alla posizione, da adsb.lol (dati ODbL, senza chiave).

La fonte si interroga solo mentre qualcuno guarda la pagina Aerei.
"""

import asyncio
import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from storm_monitor.feeds import Feed, fetch_bytes
from storm_monitor.geo import distance_km

URL = "https://api.adsb.lol/v2/point/{:.2f}/{:.2f}/{}"
INTERVAL_S = 10
RADIUS_NM = 160
# Una posizione più vecchia ingannerebbe: in un minuto un aereo fa 15 km.
MAX_SEEN_S = 60
MAX_AIRCRAFT = 300
_FOOT_M = 0.3048
_KNOT_KMH = 1.852

Place = tuple[float, float]


@dataclass(frozen=True)
class Aircraft:
    """Un aereo in volo; None per ciò che non trasmette."""

    hex: str
    flight: str | None
    registration: str | None
    type: str | None
    lat: float
    lon: float
    altitude_m: int | None
    speed_kmh: int | None
    track: float | None
    climb_ms: float | None
    # Età della posizione quando la fonte ha risposto.
    seen_s: float


def _number(value: object, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and low <= value <= high else None


def _text(value: object) -> str | None:
    return (value.strip()[:12] or None) if isinstance(value, str) else None


def _scaled(value: float | None, factor: float) -> int | None:
    return None if value is None else round(value * factor)


def _parse_one(item: object) -> Aircraft | None:
    """Rende None per chi è a terra, senza posizione o con una posizione vecchia."""
    if not isinstance(item, dict) or item.get("alt_baro") == "ground":
        return None
    code = _text(item.get("hex"))
    lat = _number(item.get("lat"), -90, 90)
    lon = _number(item.get("lon"), -180, 180)
    if code is None or lat is None or lon is None:
        return None
    seen = _number(item.get("seen_pos", 0), 0, MAX_SEEN_S)
    if seen is None:
        return None
    altitude = _number(item.get("alt_baro"), -2000, 100_000)
    if altitude is None:
        altitude = _number(item.get("alt_geom"), -2000, 100_000)
    climb = _number(item.get("baro_rate"), -30_000, 30_000)
    return Aircraft(
        hex=code,
        flight=_text(item.get("flight")),
        registration=_text(item.get("r")),
        type=_text(item.get("t")),
        lat=lat,
        lon=lon,
        altitude_m=_scaled(altitude, _FOOT_M),
        speed_kmh=_scaled(_number(item.get("gs"), 0, 3000), _KNOT_KMH),
        track=_number(item.get("track"), 0, 360),
        climb_ms=None if climb is None else round(climb * _FOOT_M / 60, 1),
        seen_s=seen,
    )


def parse_aircraft(data: object, place: Place) -> list[Aircraft]:
    """Gli aerei validi, dal più vicino a `place`; oltre MAX_AIRCRAFT si perdono i più lontani."""
    items = data.get("ac") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("elenco degli aerei non valido")  # noqa: TRY004
    found = {}
    for item in items:
        aircraft = _parse_one(item)
        if aircraft:
            found[aircraft.hex] = aircraft
    nearest = sorted(found.values(), key=lambda plane: distance_km(*place, plane.lat, plane.lon))
    return nearest[:MAX_AIRCRAFT]


class AircraftSource:
    """Aerei attorno alla posizione, chiesti al più una volta ogni INTERVAL_S per tutti."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        place: Callable[[], Place | None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._place = place
        self._clock = clock
        self._lock = asyncio.Lock()
        self._feed: Feed[list[Aircraft]] | None = None
        self._asked_for: Place | None = None
        self._next = 0.0
        self._read_at = 0.0
        self._woken = False

    def _new_feed(self, place: Place) -> Feed[list[Aircraft]]:
        async def fetch(client: httpx.AsyncClient) -> list[Aircraft]:
            _, body = await fetch_bytes(client, URL.format(*place, RADIUS_NM))
            return parse_aircraft(json.loads(body), place)

        return Feed("aircraft", INTERVAL_S, fetch, clock=self._clock)

    def wake(self) -> None:
        """Dopo un errore toglie l'attesa: la prossima richiesta della pagina va alla fonte."""
        if self._feed and self._feed.error:
            self._woken = True

    async def view(self) -> dict:
        """Risposta per la pagina: aerei, ora dei dati ed eventuale errore."""
        async with self._lock:
            place = self._place()
            if place is None:
                return {"status": "no_qth", "updated_at": None, "age_s": None, "aircraft": []}
            if place != self._asked_for:
                # Gli aerei di un altro luogo non servono più.
                self._feed, self._asked_for, self._next = self._new_feed(place), place, 0.0
            feed = self._feed
            if self._woken or self._clock() >= self._next:
                # Prima della richiesta: una sveglia arrivata nel frattempo vale ancora.
                self._woken = False
                if await feed.refresh(self._client):
                    self._read_at = self._clock()
                # Un margine: la pagina chiede con lo stesso ritmo.
                self._next = self._clock() + feed.next_delay_s() - 1
            old = feed.stale
            return {
                "status": "error" if old else "ready",
                "updated_at": feed.updated_at,
                # Con `seen_s` dice alla pagina da quanto ogni aereo ha superato la posizione.
                "age_s": None if old else round(self._clock() - self._read_at, 1),
                "aircraft": [] if old else feed.value,
            }
