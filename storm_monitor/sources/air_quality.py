"""Qualità dell'aria: stima oraria del modello europeo CAMS, da Open-Meteo."""

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import ClassVar

from storm_monitor.feeds import Dated, plausible_date
from storm_monitor.sources.weather import PlaceSource

INTERVAL_S = 1800
# Il valore porta l'ora in cui comincia: a fine ora ha già 60 minuti.
MAX_AGE = timedelta(hours=3)
# Limite superiore di ogni fascia dell'indice europeo; oltre l'ultima è «extreme».
LEVELS = ((20, "good"), (40, "fair"), (60, "moderate"), (80, "poor"), (100, "very_poor"))
_POLLUTANTS = ("pm2_5", "pm10", "nitrogen_dioxide", "ozone")


@dataclass(frozen=True)
class AirQuality:
    """Indice europeo e concentrazioni in µg/m³, None se mancano."""

    aqi: int
    level: str
    pm2_5: float | None
    pm10: float | None
    nitrogen_dioxide: float | None
    ozone: float | None
    time: datetime


def level_of(aqi: int) -> str:
    return next((name for limit, name in LEVELS if aqi <= limit), "extreme")


def _amount(value: object) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not (math.isfinite(number) and 0 <= number <= 10_000):
        raise ValueError("concentrazione fuori dai limiti")
    return number


def parse_air(data: object) -> Dated[AirQuality]:
    try:
        current = data["current"]
        index = float(current["european_aqi"])
        at = plausible_date(datetime.fromtimestamp(current["time"], UTC))
        amounts = [_amount(current.get(key)) for key in _POLLUTANTS]
    except (KeyError, TypeError, AttributeError, OverflowError, OSError) as exc:
        raise ValueError("qualità dell'aria non valida") from exc
    if not (math.isfinite(index) and 0 <= index <= 2000):
        raise ValueError("indice dell'aria fuori dai limiti")
    aqi = round(index)
    return Dated.measured(AirQuality(aqi, level_of(aqi), *amounts, at), at, MAX_AGE)


class AirSource(PlaceSource[AirQuality]):
    url = "https://air-quality-api.open-meteo.com/v1/air-quality"
    params: ClassVar = {"current": ",".join(("european_aqi", *_POLLUTANTS)), "timeformat": "unixtime"}
    parse = staticmethod(parse_air)
