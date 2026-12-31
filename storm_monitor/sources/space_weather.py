"""Meteo spaziale da NOAA SWPC: quattro fonti indipendenti."""

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from storm_monitor.feeds import Dated, fetch_bytes, plausible_date

BASE_URL = "https://services.swpc.noaa.gov/"
WWV_INTERVAL_S = 30 * 60
XRAY_INTERVAL_S = 5 * 60
KP_FORECAST_INTERVAL_S = 3 * 60 * 60
SSN_INTERVAL_S = 24 * 60 * 60

# Età oltre la quale una misura non è più attuale.
WWV_MAX_AGE = timedelta(hours=9)
XRAY_MAX_AGE = timedelta(minutes=30)
SSN_MAX_AGE = timedelta(days=3)
KP_SLOT = timedelta(hours=3)
KP_ESTIMATED = timedelta(days=1)
# SWPC prevede tre giorni: una fascia più lontana è un errore.
KP_HORIZON = timedelta(days=4)

XRAY_BAND = "0.1-0.8nm"
# Flusso in W/m² da cui parte ogni classe.
_XRAY_CLASSES = (("A", 1e-8), ("B", 1e-7), ("C", 1e-6), ("M", 1e-5), ("X", 1e-4))

_SFI_A = re.compile(r"Solar flux\s+(\d+)\s+and estimated planetary A-index\s+(\d+)")
_ISSUED = re.compile(
    r"^:Issued:\s+(\d{4})\s+(\w{3})\s+(\d{1,2})\s+(\d{2})(\d{2})\s+UTC", re.MULTILINE
)
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_K = re.compile(r"K-index at\s+\d{4}\s+UTC on\s+\d{1,2}\s+\w+\s+was\s+(\d+(?:\.\d+)?)")


@dataclass(frozen=True)
class SpaceWeather:
    """Quadro d'insieme; le parti non disponibili valgono None."""

    sfi: int | None
    a_index: int | None
    k_index: float | None
    ssn: int | None
    xray_class: str | None
    kp_forecast: list[tuple[datetime, float]]


def build_space_weather(
    wwv: dict | None,
    xray: str | None,
    kp_forecast: list[tuple[datetime, float]] | None,
    ssn: int | None,
) -> SpaceWeather:
    """Combina gli ultimi valori delle quattro fonti."""
    wwv = wwv or {}
    return SpaceWeather(
        sfi=wwv.get("sfi"),
        a_index=wwv.get("a_index"),
        k_index=wwv.get("k_index"),
        ssn=ssn,
        xray_class=xray,
        kp_forecast=kp_forecast or [],
    )


def parse_wwv(text: str) -> Dated[dict]:
    """Estrae SFI, indice A e indice K dal bollettino wwv.txt."""
    sfi_a, k, issued = _SFI_A.search(text), _K.search(text), _ISSUED.search(text)
    if not sfi_a or not k or not issued:
        raise ValueError("bollettino wwv incompleto")
    year, month, *rest = issued.groups()
    at = plausible_date(datetime(int(year), _MONTHS.index(month) + 1, *map(int, rest), tzinfo=UTC))
    values = {"sfi": int(sfi_a[1]), "a_index": int(sfi_a[2]), "k_index": float(k[1])}
    return Dated.measured(values, at, WWV_MAX_AGE)


def xray_class(flux: float) -> str:
    """Classe del brillamento, per esempio «M3.2»; la X non ha limite superiore."""
    if not (math.isfinite(flux) and flux > 0):
        raise ValueError("flusso non valido")
    for letter, base in _XRAY_CLASSES:
        level = round(flux / base, 1)
        # Se l'arrotondamento arriva a 10 si passa alla classe successiva.
        if level < 10 or letter == "X":
            break
    return f"{letter}{level:.1f}"


def _rows(data: object) -> list:
    if not isinstance(data, list):
        raise ValueError("elenco atteso")  # noqa: TRY004 - risposta errata: sempre ValueError
    return data


def _utc(text: str) -> datetime:
    """Data ISO; SWPC sottintende UTC quando il fuso manca."""
    when = plausible_date(datetime.fromisoformat(text))
    return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)


def parse_xray(data: object) -> Dated[str]:
    """Classe della misura valida più recente nella banda 0.1-0.8 nm."""
    valid = []
    for row in _rows(data):
        try:
            if row["energy"] == XRAY_BAND:
                valid.append((_utc(row["time_tag"]), xray_class(row["flux"])))
        except (KeyError, TypeError, ValueError):
            continue
    if not valid:
        raise ValueError("nessuna misura X valida")
    at, value = max(valid, key=lambda item: item[0])
    return Dated.measured(value, at, XRAY_MAX_AGE)


def parse_kp_forecast(data: object) -> Dated[list[tuple[datetime, float]]]:
    """Solo i valori previsti, in ordine di tempo.

    L'ora è l'inizio della previsione, che vale finché una fascia prevista arriva al presente.
    """
    valid = []
    for row in _rows(data):
        try:
            when, kp, kind = _utc(row["time_tag"]), float(row["kp"]), row["observed"]
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(kp):
            valid.append((when, kp, kind))
    if not valid:
        raise ValueError("nessuna riga Kp valida")
    forecast = sorted((when, kp) for when, kp, kind in valid if kind == "predicted")
    if not forecast:
        newest = max(when for when, _, _ in valid)
        # Periodo vuoto: una risposta senza previsioni non è mai attuale.
        return Dated(forecast, newest, datetime.max.replace(tzinfo=UTC), newest)
    start = forecast[0][0]
    end = max(when for when, _ in forecast if when <= start + KP_HORIZON) + KP_SLOT
    # Prima della prima fascia prevista ci possono essere quelle stimate del giorno in corso.
    return Dated(forecast, start, start - KP_ESTIMATED, end)


def parse_ssn(data: object) -> Dated[int]:
    """Numero di macchie della data più recente."""
    valid = []
    for row in _rows(data):
        try:
            valid.append((_utc(row["Obsdate"]), int(row["swpc_ssn"])))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    if not valid:
        raise ValueError("nessun SSN valido")
    at, value = max(valid)
    return Dated.measured(value, at, SSN_MAX_AGE)


async def _get(client: httpx.AsyncClient, path: str) -> bytes:
    _, body = await fetch_bytes(client, BASE_URL + path)
    return body


async def fetch_wwv(client: httpx.AsyncClient) -> Dated[dict]:
    return parse_wwv((await _get(client, "text/wwv.txt")).decode("utf-8"))


async def fetch_xray(client: httpx.AsyncClient) -> Dated[str]:
    return parse_xray(json.loads(await _get(client, "json/goes/primary/xrays-6-hour.json")))


async def fetch_kp_forecast(client: httpx.AsyncClient) -> Dated[list[tuple[datetime, float]]]:
    body = await _get(client, "products/noaa-planetary-k-index-forecast.json")
    return parse_kp_forecast(json.loads(body))


async def fetch_ssn(client: httpx.AsyncClient) -> Dated[int]:
    body = await _get(client, "json/solar-cycle/swpc_observed_ssn.json")
    return parse_ssn(json.loads(body))
