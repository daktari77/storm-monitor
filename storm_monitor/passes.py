"""Passaggi dei satelliti: calcolo con Skyfield e ricalcolo periodico."""

import asyncio
import contextlib
import functools
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np
from skyfield.api import EarthSatellite, Timescale, load, wgs84

from storm_monitor.settings import ISS_NORAD_ID

TRACK_STEP_S = 10
TRACK_MIN_POINTS = 20
OLD_ELEMENTS = timedelta(days=7)
RECOMPUTE_S = 10 * 60
# Un'orbita della ISS dura 93 minuti: la traccia basta fino al ricalcolo successivo.
GROUND_TRACK_MINUTES = 106
POLL_S = 30
# Uno scarto maggiore tra ora di sistema e tempo trascorso vale come salto dell'ora.
CLOCK_JUMP_S = 5

_RISE, _CULMINATION, _SET = 0, 1, 2

_log = logging.getLogger(__name__)


# --- Calcolo ------------------------------------------------------------------


@dataclass(frozen=True)
class Pass:
    """Un passaggio completo, dal sorgere al tramonto; gli angoli sono in gradi."""

    norad_id: int
    name: str
    rise: datetime
    culmination: datetime
    set: datetime
    max_elevation: float
    rise_azimuth: float
    set_azimuth: float
    # Ora, azimut, elevazione e velocità di allontanamento in km/s, per il Doppler.
    track: list[tuple[datetime, float, float, float]]


@functools.cache
def _timescale() -> Timescale:
    # Tabelle incluse nel pacchetto: nessun download.
    return load.timescale(builtin=True)


def _satellite(elements: dict) -> EarthSatellite:
    return EarthSatellite.from_omm(_timescale(), elements)


def _track_times(rise: datetime, end: datetime) -> list[datetime]:
    """Istanti dal sorgere al tramonto, estremi compresi, distanti al più TRACK_STEP_S."""
    duration = end - rise
    steps = max(TRACK_MIN_POINTS - 1, math.ceil(duration.total_seconds() / TRACK_STEP_S))
    return [rise + duration * i / steps for i in range(steps + 1)]


def _satellite_passes(
    norad_id: int,
    elements: dict,
    lat: float,
    lon: float,
    start: datetime,
    hours: float,
    min_elevation: float,
) -> list[Pass]:
    ts = _timescale()
    satellite = _satellite(elements)
    place = wgs84.latlon(lat, lon)
    end = start + timedelta(hours=hours)
    # Un'orbita in più prima e dopo: così anche il passaggio in corso all'inizio e
    # quello che comincia alla fine hanno il loro vero sorgere e tramonto.
    orbit = timedelta(days=1 / float(elements["MEAN_MOTION"]))
    window = ts.from_datetime(start - orbit), ts.from_datetime(end + orbit)
    samples = ts.linspace(*window, num=48)
    if not np.isfinite(satellite.at(samples).position.km).all():
        raise ValueError("orbita non valida o satellite decaduto")

    found = []
    rise, top = None, None
    times, events = satellite.find_events(place, *window, altitude_degrees=0)
    for when, event in zip(times.utc_datetime(), events, strict=True):
        if event == _RISE:
            rise, top = when, None
        elif rise is None:
            continue  # Già sopra l'orizzonte all'inizio della ricerca.
        elif event == _CULMINATION:
            elevation = _angles(satellite, place, when)[1]
            # Un'orbita alta può culminare più volte nello stesso passaggio.
            if top is None or elevation > top[0]:
                top = (elevation, when)
        elif event == _SET:
            if top and top[0] >= min_elevation and when > start and rise < end:
                found.append((rise, top, when))
            rise = None

    result = []
    for rise, (elevation, culmination), end_time in found:
        moments = _track_times(rise, end_time)
        seen = (satellite - place).at(ts.from_datetimes(moments))
        altitudes, azimuths, _ = seen.altaz()
        distance, velocity = seen.position.km, seen.velocity.km_per_s
        receding = (distance * velocity).sum(axis=0) / np.linalg.norm(distance, axis=0)
        track = [
            (when, float(az), float(el), float(speed))
            for when, az, el, speed in zip(
                moments, azimuths.degrees, altitudes.degrees, receding, strict=True
            )
        ]
        if not all(math.isfinite(el) for _, _, el, _ in track):
            raise ValueError("satellite decaduto")
        result.append(
            Pass(
                norad_id=norad_id,
                name=elements["OBJECT_NAME"],
                rise=rise,
                culmination=culmination,
                set=end_time,
                max_elevation=elevation,
                rise_azimuth=track[0][1],
                set_azimuth=track[-1][1],
                track=track,
            )
        )
    return result


def next_passes(
    elements: dict[int, dict],
    lat: float,
    lon: float,
    start: datetime,
    hours: float = 24,
    min_elevation: float = 10,
) -> list[Pass]:
    """Passaggi dei satelliti indicati (numero NORAD: elementi OMM), in ordine di sorgere.

    Comprende quello in corso a `start`. `min_elevation` riguarda la culminazione;
    sorgere e tramonto sono a 0°. Chi non sorge o non tramonta non ha passaggi; un
    satellite con elementi inutilizzabili si salta.
    """
    passes = []
    for norad_id, item in elements.items():
        try:
            with np.errstate(invalid="ignore"):
                passes += _satellite_passes(norad_id, item, lat, lon, start, hours, min_elevation)
        except Exception as exc:  # noqa: BLE001 - un satellite non deve fermare gli altri
            # Solo il tipo: il testo dell'eccezione può contenere la posizione.
            _log.warning("Satellite %s: passaggi non calcolati (%s)", norad_id, type(exc).__name__)
    return sorted(passes, key=lambda item: item.rise)


def _angles(satellite: EarthSatellite, place: object, when: datetime) -> tuple[float, float]:
    elevation, azimuth, _ = (satellite - place).at(_timescale().from_datetime(when)).altaz()
    return float(azimuth.degrees), float(elevation.degrees)


def look_angle(elements: dict, lat: float, lon: float, when: datetime) -> tuple[float, float]:
    """Azimut ed elevazione di un satellite, in gradi."""
    return _angles(_satellite(elements), wgs84.latlon(lat, lon), when)


def subpoint(elements: dict, when: datetime) -> tuple[float, float]:
    """Latitudine e longitudine del punto della Terra sotto il satellite."""
    position = _satellite(elements).at(_timescale().from_datetime(when))
    lat, lon = wgs84.latlon_of(position)
    return float(lat.degrees), float(lon.degrees)


def ground_track(elements: dict, start: datetime) -> list[dict]:
    """Punti della Terra sotto il satellite, uno al minuto: {time, lat, lon}."""
    times = [start + timedelta(minutes=i) for i in range(GROUND_TRACK_MINUTES + 1)]
    position = _satellite(elements).at(_timescale().from_datetimes(times))
    if not np.isfinite(position.position.km).all():
        raise ValueError("satellite decaduto")
    lat, lon = wgs84.latlon_of(position)
    return [
        {"time": when, "lat": round(float(a), 2), "lon": round(float(b), 2)}
        for when, a, b in zip(times, lat.degrees, lon.degrees, strict=True)
    ]


def _iss_track(elements: dict[int, dict], start: datetime) -> list[dict]:
    """Traccia della ISS; vuota se gli elementi mancano o non sono utilizzabili."""
    if ISS_NORAD_ID not in elements:
        return []
    try:
        return ground_track(elements[ISS_NORAD_ID], start)
    except Exception as exc:  # noqa: BLE001 - i passaggi valgono anche senza traccia
        _log.warning("Traccia della ISS non calcolata (%s)", type(exc).__name__)
        return []


def elements_are_old(elements: dict, when: datetime) -> bool:
    """Vero se l'epoca degli elementi risale a più di sette giorni prima."""
    try:
        epoch = datetime.fromisoformat(elements["EPOCH"]).replace(tzinfo=UTC)
    except ValueError:
        # Un'epoca illeggibile non deve fermare la risposta.
        return True
    return when - epoch > OLD_ELEMENTS


# --- Ricalcolo ----------------------------------------------------------------


@dataclass(frozen=True)
class PassInputs:
    """Da cosa dipende un calcolo: posizioni (nessuna senza QTH) ed elementi dei satelliti."""

    places: tuple[tuple[float, float], ...]
    elements: dict[int, dict]


class PassPlanner:
    """Tiene aggiornati i passaggi, calcolandoli in un thread, uno alla volta."""

    def __init__(
        self,
        inputs: Callable[[], PassInputs | None],
        on_change: Callable[[], object],
        *,
        compute: Callable[[dict, float, float, datetime], list[Pass]] = next_passes,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._inputs = inputs
        self._on_change = on_change
        self._compute = compute
        self._clock = clock
        self._now = now
        self._wake = asyncio.Event()
        self._done: PassInputs | None = None
        self._done_at = 0.0
        self._start = now()
        self._passes: dict[tuple[float, float], list[Pass]] = {}
        # Traccia a terra della ISS per la pagina Radio: non dipende dalla posizione.
        self.iss_track: list[dict] = []
        # Cambia a ogni risultato; parte dall'ora perché non si ripeta dopo un riavvio.
        self.version = int(self._start.timestamp() * 1000)

    def passes_at(self, place: tuple[float, float]) -> list[Pass] | None:
        """Ultimi passaggi calcolati per una posizione; None se non ci sono ancora."""
        return self._passes.get(place)

    @property
    def computed(self) -> frozenset[int]:
        """Satelliti compresi nell'ultimo calcolo."""
        return frozenset(self._done.elements) if self._done else frozenset()

    def wake(self) -> None:
        """Fa controllare subito se posizione, scelta o elementi sono cambiati."""
        self._wake.set()

    def _is_due(self, inputs: PassInputs) -> bool:
        elapsed = self._clock() - self._done_at
        jump = (self._now() - self._start).total_seconds() - elapsed
        return inputs != self._done or elapsed >= RECOMPUTE_S or abs(jump) > CLOCK_JUMP_S

    async def step(self) -> bool:
        """Ricalcola se serve; vero se ha pubblicato un nuovo risultato."""
        inputs = self._inputs()
        if inputs is None or not self._is_due(inputs):
            return False
        begun, start = self._clock(), self._now()
        try:
            passes = {
                place: await asyncio.to_thread(self._compute, inputs.elements, *place, start)
                for place in inputs.places
            }
            iss_track = await asyncio.to_thread(_iss_track, inputs.elements, start)
        except Exception as exc:  # noqa: BLE001 - il ciclo non deve fermarsi
            _log.error("Passaggi non calcolati (%s)", type(exc).__name__)
            return False
        if self._inputs() != inputs:
            return False  # Nel frattempo è cambiato qualcosa: il risultato non vale più.
        self._done, self._done_at, self._start = inputs, begun, start
        self._passes, self.iss_track = passes, iss_track
        self.version += 1
        self._on_change()
        return True

    async def run(self) -> None:
        """Ricalcola finché il task non viene annullato."""
        while True:
            self._wake.clear()
            await self.step()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(POLL_S):
                    await self._wake.wait()
