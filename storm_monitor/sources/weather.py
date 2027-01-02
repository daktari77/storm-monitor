"""Pressione, rischio di temporali e raffiche: stime dei modelli, da Open-Meteo."""

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import httpx

from storm_monitor.feeds import Dated, fetch_bytes, plausible_date

URL = "https://api.open-meteo.com/v1/forecast"
INTERVAL_S = 600
MAX_AGE = timedelta(hours=1)
TREND_HOURS = 3
# Sotto 1 hPa in 3 ore c'è anche la normale oscillazione del giorno.
STEADY_HPA = 1.0
OUTLOOK_HOURS = 12
FORECAST_HOURS = 24
# Codici WMO 95-99: temporale. Alcuni modelli non li danno: vale anche la pioggia con
# aria instabile. L'instabilità da sola scatterebbe un giorno d'estate su due.
STORM_CODE = 95
STORM_CAPE = 500
STORM_RAIN_MM = 0.5
GUST_KMH = 50
INSTANT_KEYS = ("temperature_2m", "wind_speed_10m", "wind_direction_10m")

type Place = tuple[float, float]


@dataclass(frozen=True)
class Pressure:
    hpa: float
    change_hpa: float
    trend: str


@dataclass(frozen=True)
class Hour:
    """Un'ora di previsione; `gust_kmh` vale 0 se manca.

    Pioggia e raffiche riguardano tutta l'ora, temperatura e vento il suo inizio.
    """

    start: datetime
    storm: bool
    gust_kmh: int
    rain_mm: float | None = None
    temperature_c: float | None = None
    wind_kmh: float | None = None
    wind_deg: float | None = None

    @property
    def end(self) -> datetime:
        return self.start + timedelta(hours=1)


@dataclass(frozen=True)
class Outlook:
    """Prossime 12 ore; None dove non c'è nulla da segnalare.

    `gust_kmh` è la raffica prevista a `gust_from`; `peak_*` c'è solo se dopo aumentano.
    """

    storm_from: datetime | None = None
    gust_from: datetime | None = None
    gust_kmh: int | None = None
    peak_from: datetime | None = None
    peak_kmh: int | None = None


@dataclass(frozen=True)
class Weather:
    pressure: Pressure
    hours: tuple[Hour, ...]

    def outlook(self, now: datetime) -> Outlook:
        """Rischi visti da `now`: le ore finite dopo lo scaricamento non contano più."""
        limit = now + timedelta(hours=OUTLOOK_HOURS)
        ahead = [hour for hour in self.hours if hour.end > now and hour.start < limit]
        storm = next((hour for hour in ahead if hour.storm), None)
        windy = [hour for hour in ahead if hour.gust_kmh >= GUST_KMH]
        if not windy:
            return Outlook(storm and storm.start)
        first, peak = windy[0], max(windy, key=lambda hour: hour.gust_kmh)
        rises = peak.gust_kmh > first.gust_kmh
        return Outlook(
            storm and storm.start,
            first.start,
            first.gust_kmh,
            peak.start if rises else None,
            peak.gust_kmh if rises else None,
        )

    def forecast(self, now: datetime) -> tuple[Hour, ...]:
        """Le prossime 24 ore, a partire da quella in corso."""
        return tuple(hour for hour in self.hours if hour.end > now)[:FORECAST_HOURS]


def parse_weather(data: object) -> Dated[Weather]:
    measured = _parse_pressure(data)
    return replace(measured, value=Weather(measured.value, _parse_hours(data)))


def _parse_hours(data: object) -> tuple[Hour, ...]:
    try:
        hourly = data["hourly"]
        keys = ("time", "weather_code", "cape", "precipitation", "wind_gusts_10m")
        rows = list(zip(*(hourly[key] for key in keys), strict=True))
        if not any(gust is not None for *_, gust in rows):
            raise ValueError("previsioni mancanti")
        # Valori istantanei: per l'ora che comincia alle 13 valgono quelli delle 13.
        instant = dict(
            zip(
                hourly["time"],
                zip(*(hourly[key] for key in INSTANT_KEYS), strict=True),
                strict=True,
            )
        )
        hours = []
        for end_s, code, cape, rain, gust in rows:
            unstable = (cape or 0) >= STORM_CAPE and (rain or 0) >= STORM_RAIN_MM
            hours.append(
                Hour(
                    # Pioggia e raffiche riguardano l'ora che finisce a `end_s`.
                    start=datetime.fromtimestamp(end_s, UTC) - timedelta(hours=1),
                    storm=(code or 0) >= STORM_CODE or unstable,
                    gust_kmh=math.floor(gust or 0),
                    rain_mm=rain,
                    **dict(
                        zip(
                            ("temperature_c", "wind_kmh", "wind_deg"),
                            instant.get(end_s - 3600, (None, None, None)),
                            strict=True,
                        )
                    ),
                )
            )
    except (KeyError, TypeError, AttributeError, OverflowError, OSError) as exc:
        raise ValueError("previsioni non valide") from exc
    return tuple(sorted(hours, key=lambda hour: hour.start))


def _parse_pressure(data: object) -> Dated[Pressure]:
    """Confronta l'ultimo valore con quello di 3 ore prima."""
    try:
        series = data["minutely_15"]
        values = dict(zip(series["time"], series["pressure_msl"], strict=True))
        last = max(values)
        now, before = float(values[last]), float(values[last - TREND_HOURS * 3600])
        at = plausible_date(datetime.fromtimestamp(last, UTC))
    except (KeyError, TypeError, AttributeError, OverflowError, OSError) as exc:
        raise ValueError("pressione non valida") from exc
    if not all(math.isfinite(value) and 850 <= value <= 1100 for value in (now, before)):
        raise ValueError("pressione fuori dai limiti")
    change = round(now - before, 1)
    trend = "steady" if abs(change) < STEADY_HPA else "rising" if change > 0 else "falling"
    return Dated.measured(Pressure(now, change, trend), at, MAX_AGE)


class PlaceSource[T]:
    """Chiede a Open-Meteo i dati per la posizione attuale, che può cambiare."""

    url: str
    params: ClassVar[dict[str, str]]
    parse: Callable[[object], Dated[T]]

    def __init__(self, place: Callable[[], Place | None]) -> None:
        self._place = place
        self._fetched_for: Place | None = None

    async def fetch(self, client: httpx.AsyncClient) -> Dated[T] | None:
        place = self._place()
        if place is None:
            return None
        params = {"latitude": str(place[0]), "longitude": str(place[1]), **self.params}
        _, body = await fetch_bytes(client, self.url, params)
        value = self.parse(json.loads(body))
        self._fetched_for = place
        return value

    def is_current(self) -> bool:
        """Falso se nel frattempo la posizione è cambiata."""
        return self._fetched_for is not None and self._fetched_for == self._place()


class WeatherSource(PlaceSource[Weather]):
    url = URL
    params: ClassVar = {
        "minutely_15": "pressure_msl",
        "past_minutely_15": str(TREND_HOURS * 4),
        "forecast_minutely_15": "1",
        "hourly": ",".join(("weather_code,cape,precipitation,wind_gusts_10m", *INSTANT_KEYS)),
        "forecast_hours": str(FORECAST_HOURS + 3),
        "wind_speed_unit": "kmh",
        "timeformat": "unixtime",
    }
    parse = staticmethod(parse_weather)
