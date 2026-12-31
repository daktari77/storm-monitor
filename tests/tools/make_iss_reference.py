"""Crea tests/fixtures/iss_reference.json: passaggi della ISS calcolati senza Skyfield.

Uso: .venv/bin/python tests/tools/make_iss_reference.py

La propagazione usa il pacchetto `sgp4`, lo stesso su cui si appoggia Skyfield: su
quel punto il riferimento non è indipendente. Lo sono invece il tempo siderale
(IAU 1982), la rotazione da TEME a coordinate terrestri, la posizione
dell'osservatore sull'ellissoide WGS84, azimut ed elevazione, e la ricerca di
sorgere, culminazione e tramonto (scansione ogni secondo, poi bisezione).
Si trascurano UT1-UTC (meno di 1 s) e il moto dei poli (pochi metri).
"""

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sgp4.api import WGS72, Satrec, jday

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
LAT, LON = 41.5, 13.0  # Centro di JN61, posizione inventata.
START = datetime(2026, 12, 30, tzinfo=UTC)
HOURS = 24
MIN_ELEVATION = 10


def make_satrec(omm: dict) -> Satrec:
    epoch = datetime.fromisoformat(omm["EPOCH"])
    days = (epoch - datetime(1949, 12, 31)).total_seconds() / 86400
    satrec = Satrec()
    satrec.sgp4init(
        WGS72,
        "i",
        omm["NORAD_CAT_ID"],
        days,
        omm["BSTAR"],
        0.0,  # Le derivate del moto medio non entrano in SGP4.
        0.0,
        omm["ECCENTRICITY"],
        math.radians(omm["ARG_OF_PERICENTER"]),
        math.radians(omm["INCLINATION"]),
        math.radians(omm["MEAN_ANOMALY"]),
        omm["MEAN_MOTION"] * 2 * math.pi / 1440,
        math.radians(omm["RA_OF_ASC_NODE"]),
    )
    return satrec


def sidereal_angle(jd: float, fraction: float) -> float:
    """Tempo siderale medio di Greenwich (IAU 1982), in radianti."""
    t = (jd - 2451545.0 + fraction) / 36525
    seconds = 67310.54841 + (876600 * 3600 + 8640184.812866) * t + 0.093104 * t**2 - 6.2e-6 * t**3
    return math.radians(seconds % 86400 / 240)


def observer() -> tuple[float, float, float]:
    """Posizione dell'osservatore in km, a quota zero su WGS84."""
    a, f = 6378.137, 1 / 298.257223563
    e2 = f * (2 - f)
    lat, lon = math.radians(LAT), math.radians(LON)
    n = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    return (
        n * math.cos(lat) * math.cos(lon),
        n * math.cos(lat) * math.sin(lon),
        n * (1 - e2) * math.sin(lat),
    )


def look(satrec: Satrec, when: datetime) -> tuple[float, float]:
    """Azimut ed elevazione in gradi."""
    jd, fraction = jday(
        when.year, when.month, when.day, when.hour, when.minute,
        when.second + when.microsecond / 1e6,
    )  # fmt: skip
    error, (x, y, z), _ = satrec.sgp4(jd, fraction)
    if error:
        raise ValueError(f"errore SGP4 {error}")
    angle = sidereal_angle(jd, fraction)
    east_x = x * math.cos(angle) + y * math.sin(angle)
    east_y = -x * math.sin(angle) + y * math.cos(angle)
    ox, oy, oz = observer()
    dx, dy, dz = east_x - ox, east_y - oy, z - oz
    lat, lon = math.radians(LAT), math.radians(LON)
    east = -math.sin(lon) * dx + math.cos(lon) * dy
    outward = math.cos(lon) * dx + math.sin(lon) * dy
    north = -math.sin(lat) * outward + math.cos(lat) * dz
    up = math.cos(lat) * outward + math.sin(lat) * dz
    return (
        math.degrees(math.atan2(east, north)) % 360,
        math.degrees(math.atan2(up, math.hypot(east, north))),
    )


def crossing(satrec: Satrec, before: datetime, after: datetime) -> datetime:
    """Istante in cui l'elevazione passa per zero, entro un centesimo di secondo."""
    rising = look(satrec, after)[1] > 0
    while after - before > timedelta(milliseconds=10):
        middle = before + (after - before) / 2
        if (look(satrec, middle)[1] > 0) == rising:
            after = middle
        else:
            before = middle
    return after


def find_passes(satrec: Satrec) -> list[dict]:
    second = timedelta(seconds=1)
    found, rise, best = [], None, None
    when, up = START, look(satrec, START)[1] > 0
    if up:
        raise ValueError("la ISS è già sopra l'orizzonte: serve un altro inizio")
    while when < START + timedelta(hours=HOURS) or up:
        when += second
        elevation = look(satrec, when)[1]
        if elevation > 0 and not up:
            rise, best = crossing(satrec, when - second, when), (elevation, when)
        elif elevation > 0:
            best = max(best, (elevation, when))
        elif up:
            end = crossing(satrec, when - second, when)
            if best[0] >= MIN_ELEVATION:
                found.append(
                    {
                        "rise": rise.isoformat(),
                        "culmination": best[1].isoformat(),
                        "set": end.isoformat(),
                        "max_elevation": round(best[0], 3),
                        "rise_azimuth": round(look(satrec, rise)[0], 2),
                        "set_azimuth": round(look(satrec, end)[0], 2),
                    }
                )
        up = elevation > 0
    return found


def main() -> None:
    rows = json.loads((FIXTURES / "celestrak.json").read_text())
    elements = next(row for row in rows if row["NORAD_CAT_ID"] == 25544)
    reference = {
        "origine": "tests/tools/make_iss_reference.py: SGP4 dal pacchetto sgp4 (lo stesso di "
        "Skyfield), trasformazioni e ricerca degli eventi scritte a parte",
        "lat": LAT,
        "lon": LON,
        "start": START.isoformat(),
        "hours": HOURS,
        "min_elevation": MIN_ELEVATION,
        "elements": elements,
        "passes": find_passes(make_satrec(elements)),
    }
    (FIXTURES / "iss_reference.json").write_text(
        json.dumps(reference, indent=2, ensure_ascii=False) + "\n"
    )


if __name__ == "__main__":
    main()
