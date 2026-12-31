"""Vento a 10 metri su una griglia attorno all'Italia, da Open-Meteo in una sola richiesta."""

import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from storm_monitor.feeds import Dated, fetch_bytes, plausible_date
from storm_monitor.sources.weather import WeatherSource

# Ogni punto può valere una richiesta: 121 all'ora sono 2904 al giorno, che con la mappa
# dell'aria restano sotto le 10000 del piano gratuito. La pagina sfuma fra un punto e l'altro.
INTERVAL_S = 3600
MAX_AGE = timedelta(hours=3)
LATS = tuple(round(36 + 1.19 * step, 2) for step in range(11))
LONS = tuple(round(6 + 1.3 * step, 1) for step in range(11))
BOUNDS = (LATS[0], LONS[0], LATS[-1], LONS[-1])
MAX_KMH = 400


@dataclass(frozen=True)
class Wind:
    """Velocità in km/h verso est e verso nord, da sud a nord e da ovest a est."""

    vectors: list[tuple[float, float] | None]
    time: datetime


def _vector(speed: object, origin: object) -> tuple[float, float] | None:
    if speed is None or origin is None:
        return None
    speed, origin = float(speed), float(origin)
    if not (0 <= speed <= MAX_KMH and 0 <= origin <= 360):
        raise ValueError("vento fuori dai limiti")
    # La direzione dei bollettini è quella da cui il vento viene.
    angle = math.radians(origin + 180)
    return round(speed * math.sin(angle), 1), round(speed * math.cos(angle), 1)


def parse_wind(data: object) -> Wind:
    if not isinstance(data, list) or len(data) != len(LATS) * len(LONS):
        raise ValueError("griglia del vento incompleta")
    try:
        current = [point["current"] for point in data]
        vectors = [_vector(i["wind_speed_10m"], i["wind_direction_10m"]) for i in current]
        # Se i punti non concordano vale l'ora più vecchia.
        at = plausible_date(datetime.fromtimestamp(min(i["time"] for i in current), UTC))
    except (KeyError, TypeError, OverflowError, OSError) as exc:
        raise ValueError("griglia del vento non valida") from exc
    if not any(vectors):
        raise ValueError("griglia del vento vuota")
    return Wind(vectors, at)


async def fetch_wind(client: httpx.AsyncClient) -> Dated[Wind]:
    points = [(lat, lon) for lat in LATS for lon in LONS]
    params = {
        "latitude": ",".join(str(lat) for lat, _ in points),
        "longitude": ",".join(str(lon) for _, lon in points),
        "current": "wind_speed_10m,wind_direction_10m",
        "wind_speed_unit": "kmh",
        "timeformat": "unixtime",
    }
    _, body = await fetch_bytes(client, WeatherSource.url, params)
    wind = parse_wind(json.loads(body))
    return Dated.measured(wind, wind.time, MAX_AGE)
