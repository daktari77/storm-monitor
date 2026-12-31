"""Genera la mappa di base in storm_monitor/static/basemap/ dai dati Natural Earth.

Natural Earth è di pubblico dominio (https://www.naturalearthdata.com/). Si lancia a
mano, una volta sola: i file generati fanno parte del repository.

    .venv/bin/python tools/build_basemap.py [--source CARTELLA]

Con --source legge i GeoJSON già scaricati invece di prenderli dalla rete.
"""

import argparse
import json
from itertools import pairwise
from pathlib import Path

import httpx

VERSION = "v5.1.2"
BASE_URL = f"https://raw.githubusercontent.com/nvkelso/natural-earth-vector/{VERSION}/geojson/"
OUTPUT = Path(__file__).resolve().parent.parent / "storm_monitor" / "static" / "basemap"

# Ovest, sud, est, nord dell'area di dettaglio.
BOUNDS = (-10.0, 30.0, 30.0, 60.0)
# Scostamento massimo dalla linea originale, in gradi (circa 400 m).
DETAIL_TOLERANCE = 0.004
WORLD_TOLERANCE = 0.05
# Le isole sotto quest'area, in gradi quadrati (circa 1 km²), non si vedrebbero.
MIN_ISLAND_AREA = 1e-4

type Point = tuple[float, float]
type Line = list[Point]


def simplify(line: Line, tolerance: float) -> Line:
    """Riduce i punti con l'algoritmo di Douglas-Peucker; gli estremi restano."""
    if len(line) < 3:
        return line
    keep = {0, len(line) - 1}
    pending = [(0, len(line) - 1)]
    while pending:
        first, last = pending.pop()
        (ax, ay), (bx, by) = line[first], line[last]
        dx, dy = bx - ax, by - ay
        length2 = dx * dx + dy * dy
        worst, index = 0.0, None
        for i in range(first + 1, last):
            px, py = line[i][0] - ax, line[i][1] - ay
            t = min(1.0, max(0.0, (px * dx + py * dy) / length2)) if length2 else 0.0
            distance2 = (px - t * dx) ** 2 + (py - t * dy) ** 2
            if distance2 > worst:
                worst, index = distance2, i
        if index is not None and worst > tolerance * tolerance:
            keep.add(index)
            pending += [(first, index), (index, last)]
    return [line[i] for i in sorted(keep)]


def clip_line(line: Line, bounds: tuple[float, float, float, float]) -> list[Line]:
    """Taglia una linea sul riquadro; può restituire più pezzi (Liang-Barsky)."""
    west, south, east, north = bounds
    pieces: list[Line] = []
    current: Line = []
    for (x0, y0), (x1, y1) in pairwise(line):
        dx, dy = x1 - x0, y1 - y0
        start, end = 0.0, 1.0
        for p, q in ((-dx, x0 - west), (dx, east - x0), (-dy, y0 - south), (dy, north - y0)):
            if p == 0:
                if q < 0:
                    start, end = 1.0, 0.0
            elif p < 0:
                start = max(start, q / p)
            else:
                end = min(end, q / p)
        if start >= end:
            if current:
                pieces.append(current)
            current = []
            continue
        enter = (x0 + start * dx, y0 + start * dy)
        leave = (x0 + end * dx, y0 + end * dy)
        if start > 0 and current:
            pieces.append(current)
            current = []
        current = [*(current or [enter]), leave]
        if end < 1:
            pieces.append(current)
            current = []
    if current:
        pieces.append(current)
    return pieces


def clip_ring(ring: Line, bounds: tuple[float, float, float, float]) -> Line:
    """Taglia un anello sul riquadro (Sutherland-Hodgman); vuoto se resta fuori."""
    west, south, east, north = bounds
    points = ring[:-1]
    for axis, limit, sign in ((0, west, 1), (0, east, -1), (1, south, 1), (1, north, -1)):
        result: Line = []
        for i, point in enumerate(points):
            previous = points[i - 1]
            inside = sign * (point[axis] - limit) >= 0
            if inside != (sign * (previous[axis] - limit) >= 0):
                t = (limit - previous[axis]) / (point[axis] - previous[axis])
                crossing = [previous[k] + t * (point[k] - previous[k]) for k in (0, 1)]
                crossing[axis] = limit
                result.append((crossing[0], crossing[1]))
            if inside:
                result.append(point)
        points = result
        if not points:
            return []
    return [*points, points[0]]


def _area(ring: Line) -> float:
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in pairwise(ring))) / 2


def _round(line: Line) -> Line:
    points = [(round(x, 3), round(y, 3)) for x, y in line]
    return [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]


def _points(coordinates: list) -> Line:
    return [(float(p[0]), float(p[1])) for p in coordinates]


def _lines(data: dict) -> list[tuple[dict, Line]]:
    result = []
    for feature in data["features"]:
        geometry = feature["geometry"]
        if geometry is None:
            continue
        parts = geometry["coordinates"]
        if geometry["type"] == "LineString":
            parts = [parts]
        result += [(feature["properties"], _points(part)) for part in parts]
    return result


def _polygons(data: dict) -> list[list[Line]]:
    result = []
    for feature in data["features"]:
        geometry = feature["geometry"]
        parts = geometry["coordinates"]
        if geometry["type"] == "Polygon":
            parts = [parts]
        result += [[_points(ring) for ring in polygon] for polygon in parts]
    return result


def _feature(kind: str, geometry_type: str, coordinates: list) -> dict:
    return {
        "type": "Feature",
        "properties": {"kind": kind},
        "geometry": {"type": geometry_type, "coordinates": coordinates},
    }


def build_land(land: dict) -> tuple[dict, dict]:
    """Terre emerse da riempire e costa da tracciare, senza i bordi del riquadro."""
    polygons, coast = [], []
    for polygon in _polygons(land):
        rings = []
        for i, ring in enumerate(polygon):
            clipped = clip_ring(ring, BOUNDS)
            clipped = _round(simplify(clipped, DETAIL_TOLERANCE)) if clipped else []
            if len(clipped) < 4 or _area(clipped) < MIN_ISLAND_AREA:
                if i == 0:
                    break
                continue
            rings.append(clipped)
            for piece in clip_line(ring, BOUNDS):
                line = _round(simplify(piece, DETAIL_TOLERANCE))
                if len(line) > 1:
                    coast.append(line)
        if rings:
            polygons.append(rings)
    return (
        _feature("land", "MultiPolygon", polygons),
        _feature("coast", "MultiLineString", coast),
    )


def build_lines(borders: dict, provinces: dict) -> list[dict]:
    """Confini di stato, di regione e di provincia dentro il riquadro."""
    groups: dict[str, list[Line]] = {"border": [], "region": [], "province": []}
    for _, line in _lines(borders):
        groups["border"] += clip_line(line, BOUNDS)
    for properties, line in _lines(provinces):
        kind = "region" if properties["FEATURECLA"] == "Admin-1 region boundary" else "province"
        groups[kind] += clip_line(line, BOUNDS)
    features = []
    for kind, lines in groups.items():
        reduced = [_round(simplify(line, DETAIL_TOLERANCE)) for line in lines]
        features.append(_feature(kind, "MultiLineString", [r for r in reduced if len(r) > 1]))
    return features


def build_cities(places: dict) -> list[dict]:
    """Città con nome italiano e popolazione, dalla più popolosa."""
    west, south, east, north = BOUNDS
    cities = []
    for feature in places["features"]:
        lon, lat = feature["geometry"]["coordinates"][:2]
        if not (west <= lon <= east and south <= lat <= north):
            continue
        properties = feature["properties"]
        cities.append(
            {
                "type": "Feature",
                "properties": {
                    "name": properties["NAME_IT"] or properties["NAME"],
                    "population": max(int(properties["POP_MAX"]), 0),
                },
                "geometry": {"type": "Point", "coordinates": [round(lon, 3), round(lat, 3)]},
            }
        )
    return sorted(cities, key=lambda c: -c["properties"]["population"])


def build_world(land: dict, borders: dict) -> list[dict]:
    """Terre e confini del mondo, a bassa risoluzione."""
    polygons = [
        [_round(simplify(ring, WORLD_TOLERANCE)) for ring in polygon] for polygon in _polygons(land)
    ]
    lines = [_round(simplify(line, WORLD_TOLERANCE)) for _, line in _lines(borders)]
    return [
        _feature("land", "MultiPolygon", polygons),
        _feature("border", "MultiLineString", lines),
    ]


def _load(name: str, source: Path | None) -> dict:
    if source:
        return json.loads((source / f"{name}.geojson").read_text(encoding="utf-8"))
    response = httpx.get(f"{BASE_URL}{name}.geojson", timeout=120)
    response.raise_for_status()
    return response.json()


def _write(name: str, features: list[dict]) -> None:
    data = {"type": "FeatureCollection", "features": features}
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    path = OUTPUT / name
    path.write_text(text + "\n", encoding="utf-8")
    print(f"{path.name}: {path.stat().st_size / 1024:.0f} kB")


def main() -> None:
    parser = argparse.ArgumentParser(description="Genera la mappa di base da Natural Earth.")
    parser.add_argument("--source", type=Path, help="cartella con i GeoJSON già scaricati")
    source = parser.parse_args().source
    OUTPUT.mkdir(parents=True, exist_ok=True)

    land, coast = build_land(_load("ne_10m_land", source))
    _write("land.geojson", [land])
    borders = _load("ne_10m_admin_0_boundary_lines_land", source)
    provinces = _load("ne_10m_admin_1_states_provinces_lines", source)
    _write("lines.geojson", [coast, *build_lines(borders, provinces)])
    _write("cities.geojson", build_cities(_load("ne_10m_populated_places", source)))
    _write(
        "world.geojson",
        build_world(
            _load("ne_110m_land", source), _load("ne_110m_admin_0_boundary_lines_land", source)
        ),
    )


if __name__ == "__main__":
    main()
