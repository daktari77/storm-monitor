"""Calcoli geografici: locator Maidenhead, distanza e direzione."""

import math
import re

EARTH_RADIUS_KM = 6371.0
_LOCATOR_RE = re.compile(r"[A-R]{2}[0-9]{2}(?:[A-X]{2})?")
_COMPASS_IT = ("N", "NE", "E", "SE", "S", "SO", "O", "NO")


def _letter_index(letter: str) -> int:
    return ord(letter) - ord("A")


def locator_to_latlon(locator: str) -> tuple[float, float]:
    """Restituisce il centro del quadrato Maidenhead di 4 o 6 caratteri.

    Accetta maiuscole e minuscole. Solleva ValueError se il locator non è valido.
    """
    if not isinstance(locator, str) or not locator.isascii():
        raise ValueError(f"locator non valido: {locator!r}")
    code = locator.upper()
    if not _LOCATOR_RE.fullmatch(code):
        raise ValueError(f"locator non valido: {locator!r}")

    lon = -180.0 + _letter_index(code[0]) * 20 + int(code[2]) * 2
    lat = -90.0 + _letter_index(code[1]) * 10 + int(code[3])
    if len(code) == 4:
        return lat + 0.5, lon + 1.0

    lon += _letter_index(code[4]) * 5 / 60 + 2.5 / 60
    lat += _letter_index(code[5]) * 2.5 / 60 + 1.25 / 60
    return lat, lon


def latlon_to_locator(lat: float, lon: float) -> str:
    """Restituisce il locator Maidenhead a 6 caratteri del punto dato.

    La longitudine 180 coincide con -180. La latitudine 90 cade nell'ultimo
    quadrato a nord, così i caratteri restano sempre validi.
    """
    lon_units = (lon + 180.0) % 360.0
    lat_units = min(max(lat + 90.0, 0.0), 180.0 - 1e-9)

    field_lon = int(lon_units // 20)
    field_lat = int(lat_units // 10)
    rest_lon = lon_units - field_lon * 20
    rest_lat = lat_units - field_lat * 10

    square_lon = int(rest_lon // 2)
    square_lat = int(rest_lat)
    rest_lon -= square_lon * 2
    rest_lat -= square_lat

    sub_lon = min(int(rest_lon * 12), 23)
    sub_lat = min(int(rest_lat * 24), 23)

    return (
        chr(ord("A") + field_lon)
        + chr(ord("A") + field_lat)
        + str(square_lon)
        + str(square_lat)
        + chr(ord("a") + sub_lon)
        + chr(ord("a") + sub_lat)
    )


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distanza in km lungo la superficie terrestre (formula dell'haversine)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Rotta iniziale in gradi da nord, nell'intervallo [0, 360)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_lambda = math.radians(lon2 - lon1)
    x = math.sin(d_lambda) * math.cos(phi2)
    y = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(d_lambda)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def compass_it(deg: float) -> str:
    """Nome italiano della direzione cardinale più vicina (8 settori da 45 gradi)."""
    sector = int(((deg % 360.0) + 22.5) // 45) % 8
    return _COMPASS_IT[sector]


def destination(lat: float, lon: float, bearing: float, km: float) -> tuple[float, float]:
    """Punto raggiunto partendo da (lat, lon) nella direzione e alla distanza date."""
    phi, theta, delta = math.radians(lat), math.radians(bearing), km / EARTH_RADIUS_KM
    sin_phi2 = math.sin(phi) * math.cos(delta) + math.cos(phi) * math.sin(delta) * math.cos(theta)
    phi2 = math.asin(max(-1.0, min(1.0, sin_phi2)))
    d_lambda = math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(phi),
        math.cos(delta) - math.sin(phi) * math.sin(phi2),
    )
    return math.degrees(phi2), (lon + math.degrees(d_lambda) + 180.0) % 360.0 - 180.0
