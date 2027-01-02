"""Alba e tramonto, con le formule del NOAA: scarto di circa un minuto fino a 72° di latitudine."""

import math
from datetime import UTC, date, datetime, timedelta

# Centro del Sole sotto l'orizzonte all'alba: rifrazione e raggio apparente.
_HORIZON_DEG = -0.833
_J2000 = datetime(2000, 1, 1, 12, tzinfo=UTC)


def _sun(when: datetime) -> tuple[float, float]:
    """Declinazione in radianti ed equazione del tempo in minuti."""
    t = (when - _J2000) / timedelta(days=36525)
    mean_long = math.radians((280.46646 + t * (36000.76983 + t * 0.0003032)) % 360)
    anomaly = math.radians(357.52911 + t * (35999.05029 - 0.0001537 * t))
    eccentricity = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    center = (
        math.sin(anomaly) * (1.914602 - t * (0.004817 + 0.000014 * t))
        + math.sin(2 * anomaly) * (0.019993 - 0.000101 * t)
        + math.sin(3 * anomaly) * 0.000289
    )
    node = math.radians(125.04 - 1934.136 * t)
    longitude = mean_long + math.radians(center - 0.00569 - 0.00478 * math.sin(node))
    tilt = math.radians(23.439291 - 0.0130042 * t + 0.00256 * math.cos(node))
    y = math.tan(tilt / 2) ** 2
    equation = (
        y * math.sin(2 * mean_long)
        - 2 * eccentricity * math.sin(anomaly)
        + 4 * eccentricity * y * math.sin(anomaly) * math.cos(2 * mean_long)
        - 0.5 * y * y * math.sin(4 * mean_long)
        - 1.25 * eccentricity**2 * math.sin(2 * anomaly)
    )
    return math.asin(math.sin(tilt) * math.sin(longitude)), 4 * math.degrees(equation)


def sun_times(lat: float, lon: float, day: date) -> dict:
    """Alba e tramonto del giorno indicato; None entrambi se il Sole non sorge o non tramonta."""
    midday = datetime(day.year, day.month, day.day, 12, tzinfo=UTC) - timedelta(minutes=4 * lon)
    times = []
    for side in (-1, 1):
        when = midday
        # Il Sole si sposta durante il giorno: si ricalcola all'ora trovata.
        for _ in range(3):
            declination, equation = _sun(when)
            phi = math.radians(lat)
            cosine = (
                math.sin(math.radians(_HORIZON_DEG)) - math.sin(phi) * math.sin(declination)
            ) / (math.cos(phi) * math.cos(declination))
            if abs(cosine) > 1:
                return {"rise": None, "set": None}
            minutes = side * 4 * math.degrees(math.acos(cosine)) - equation
            when = midday + timedelta(minutes=minutes)
        times.append(when)
    return {"rise": times[0], "set": times[1]}
