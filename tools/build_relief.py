"""Genera il rilievo della mappa in storm_monitor/static/basemap/relief/.

Le quote vengono da ETOPO 2022 della NOAA, di pubblico dominio
(https://www.ncei.noaa.gov/products/etopo-global-relief-model). Si lancia a mano,
dopo build_basemap.py, perché il mare trasparente segue land.geojson:

    .venv/bin/python tools/build_relief.py [--source CARTELLA]

Con --source legge i GeoTIFF già scaricati invece di prenderli dalla rete.
"""

import argparse
import json
import math
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import numpy as np
from PIL import Image, ImageDraw

BASE_URL = "https://www.ngdc.noaa.gov/mgg/global/relief/ETOPO2022/data/15s/15s_surface_elev_gtif/"
FILE_NAME = "ETOPO_2022_v1_15s_{}_surface.tif"
# Dall'alto in basso e da ovest a est; il nome indica l'angolo di nord-ovest.
SOURCES = (("N60W015", "N60E000", "N60E015"), ("N45W015", "N45E000", "N45E015"))
SOURCE_WEST, SOURCE_NORTH = -15.0, 60.0
SOURCE_SIZE = 3600
PIXELS_PER_DEGREE = 240

BASEMAP = Path(__file__).resolve().parent.parent / "storm_monitor" / "static" / "basemap"

# Ovest, sud, est, nord: la stessa area dettagliata di build_basemap.py.
BOUNDS = (-10.0, 30.0, 30.0, 60.0)
# Al livello 8 un pixel vale circa 430 m a 45° N, come i dati di partenza.
ZOOMS = range(2, 9)
TILE = 256

# Quota minima in metri e tinta. La prima è uguale a --map-land, così la costa non mostra giunte.
# Verde salvia in pianura, poi ocra, bruni e sabbia: un test controlla che la pioggia del radar si distingua su ognuna.
BANDS = (
    (0, "#2c4238"),
    (200, "#3d5140"),
    (500, "#56604a"),
    (1000, "#6f6d5c"),
    (2000, "#8f8a7e"),
    (3000, "#d0ccc2"),
)
# Limiti e forza dell'ombreggiatura: 1 è il terreno in piano.
SHADE = (0.8, 1.2)
SHADE_STRENGTH = 0.35

EARTH_M = 2 * math.pi * 6378137
MASK_SCALE = 4
QUALITY = 80
# Un core resta libero per il monitor, se gira sullo stesso Raspberry.
WORKERS = 3


def _mercator_y(lat: float) -> float:
    """Da 0 al bordo nord a 1 al bordo sud della mappa."""
    return (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2


def tile_range(zoom: int) -> tuple[range, range]:
    """Colonne e righe dei riquadri che toccano BOUNDS, non solo sul bordo."""
    west, south, east, north = BOUNDS
    size = 2**zoom
    return (
        range(math.floor((west + 180) / 360 * size), math.ceil((east + 180) / 360 * size)),
        range(math.floor(_mercator_y(north) * size), math.ceil(_mercator_y(south) * size)),
    )


def _latitudes(zoom: int, rows: np.ndarray) -> np.ndarray:
    """Latitudine, in radianti, del centro delle righe di pixel."""
    y = (rows + 0.5) / (TILE * 2**zoom)
    return np.arctan(np.sinh(np.pi * (1 - 2 * y)))


def colorize(elevation: np.ndarray, shade: np.ndarray) -> np.ndarray:
    colors = np.array([list(bytes.fromhex(color[1:])) for _, color in BANDS], dtype=np.float32)
    # La terra sotto il livello del mare resta nella prima fascia.
    band = np.digitize(elevation, [limit for limit, _ in BANDS[1:]])
    return np.clip(colors[band] * shade[..., None], 0, 255).round().astype(np.uint8)


def hillshade(elevation: np.ndarray, pixel_m: np.ndarray, zoom: int) -> np.ndarray:
    """Luce da nord-ovest a 45°; ai livelli bassi il rilievo è esagerato, o sparirebbe."""
    exaggeration = 1.5 * 2 ** ((8 - zoom) / 2)
    down, right = np.gradient(elevation)
    down = down * exaggeration / pixel_m
    right = right * exaggeration / pixel_m
    # Verso la luce: ovest, nord e alto. In piano la luce vale quanto la componente in alto.
    horizontal, up = 0.5, math.sqrt(0.5)
    light = (horizontal * (right + down) + up) / np.sqrt(1 + right**2 + down**2)
    return np.clip(1 + SHADE_STRENGTH * (light / up - 1), *SHADE)


def project_land(land: dict) -> list[list[np.ndarray]]:
    """Poligoni della terra in coordinate Web Mercator tra 0 e 1, un anello per riga."""
    return [
        [np.array([((lon + 180) / 360, _mercator_y(lat)) for lon, lat in ring]) for ring in polygon]
        for feature in land["features"]
        for polygon in feature["geometry"]["coordinates"]
    ]


def land_mask(polygons: list[list[np.ndarray]], zoom: int, columns: range, y: int) -> np.ndarray:
    """Opacità di una riga di riquadri: 255 sulla terra, 0 sul mare, sfumata lungo la costa."""
    side = TILE * MASK_SCALE
    size = (side * len(columns), side)
    image = Image.new("L", size)
    draw = ImageDraw.Draw(image)
    for polygon in polygons:
        for i, ring in enumerate(polygon):
            points = (ring * 2**zoom - (columns.start, y)) * side
            if (points.max(axis=0) < 0).any() or (points.min(axis=0) > size).any():
                continue
            draw.polygon(points.ravel().tolist(), fill=0 if i else 255)
    return np.asarray(image.reduce(MASK_SCALE))


def _download(name: str, folder: Path) -> None:
    file_name = FILE_NAME.format(name)
    with httpx.stream("GET", BASE_URL + file_name, timeout=120) as response:
        response.raise_for_status()
        with (folder / file_name).open("wb") as file:
            for chunk in response.iter_bytes():
                file.write(chunk)


def _read(name: str, folder: Path) -> np.ndarray:
    with Image.open(folder / FILE_NAME.format(name)) as image:
        if image.size != (SOURCE_SIZE, SOURCE_SIZE):
            raise ValueError(f"{name}: dimensioni inattese {image.size}")
        return np.asarray(image, dtype=np.float32)


def load_elevation(source: Path | None) -> np.ndarray:
    if source:
        return np.block([[_read(name, source) for name in row] for row in SOURCES])
    with tempfile.TemporaryDirectory() as folder:
        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(lambda name: _download(name, Path(folder)), sum(SOURCES, ())))
        return load_elevation(Path(folder))


def project(elevation: np.ndarray, zoom: int) -> np.ndarray:
    """Quote sui pixel Web Mercator di tutti i riquadri del livello, per interpolazione."""
    columns, rows = tile_range(zoom)
    x = np.arange(columns.start * TILE, columns.stop * TILE)
    y = np.arange(rows.start * TILE, rows.stop * TILE)
    lon = (x + 0.5) / (TILE * 2**zoom) * 360 - 180
    lat = np.degrees(_latitudes(zoom, y))
    # Fuori dai dati si ripete il bordo: lì i riquadri escono dall'area dettagliata.
    across = np.clip((lon - SOURCE_WEST) * PIXELS_PER_DEGREE - 0.5, 0, elevation.shape[1] - 1.001)
    down = np.clip((SOURCE_NORTH - lat) * PIXELS_PER_DEGREE - 0.5, 0, elevation.shape[0] - 1.001)
    left, top = across.astype(int), down.astype(int)
    fx = (across - left).astype(np.float32)
    fy = (down - top).astype(np.float32)[:, None]

    def row(index: np.ndarray) -> np.ndarray:
        lines = elevation[index]
        return lines[:, left] * (1 - fx) + lines[:, left + 1] * fx

    return row(top) * (1 - fy) + row(top + 1) * fy


def halve(elevation: np.ndarray, zoom: int) -> np.ndarray:
    """Dal livello `zoom` a quello sotto: media 2×2, allineata ai riquadri più grandi."""
    columns, rows = tile_range(zoom)
    parents, parent_rows = tile_range(zoom - 1)
    pad = [
        ((rows.start - 2 * parent_rows.start) * TILE, (2 * parent_rows.stop - rows.stop) * TILE),
        ((columns.start - 2 * parents.start) * TILE, (2 * parents.stop - columns.stop) * TILE),
    ]
    padded = np.pad(elevation, pad, mode="edge")
    height, width = padded.shape
    return padded.reshape(height // 2, 2, width // 2, 2).mean(axis=(1, 3))


def write_tiles(
    elevation: np.ndarray, polygons: list[list[np.ndarray]], zoom: int, folder: Path
) -> None:
    columns, rows = tile_range(zoom)
    y = np.arange(rows.start * TILE, rows.stop * TILE)
    pixel_m = (EARTH_M * np.cos(_latitudes(zoom, y)) / (TILE * 2**zoom)).astype(np.float32)
    # Sull'intero livello, così tra un riquadro e l'altro non restano giunte.
    shade = hillshade(elevation, pixel_m[:, None], zoom)

    def write_row(y: int) -> None:
        top = (y - rows.start) * TILE
        area = np.s_[top : top + TILE]
        mask = land_mask(polygons, zoom, columns, y)
        pixels = np.dstack([colorize(elevation[area], shade[area]), mask])
        for i, x in enumerate(columns):
            path = folder / str(zoom) / str(x) / f"{y}.webp"
            path.parent.mkdir(parents=True, exist_ok=True)
            tile = np.ascontiguousarray(pixels[:, i * TILE : (i + 1) * TILE])
            Image.fromarray(tile).save(path, "WEBP", quality=QUALITY)

    with ThreadPoolExecutor(WORKERS) as pool:
        list(pool.map(write_row, rows))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, help="cartella con i GeoTIFF già scaricati")
    options = parser.parse_args()

    land = project_land(json.loads((BASEMAP / "land.geojson").read_text(encoding="utf-8")))
    output = BASEMAP / "relief"
    # Il rilievo vecchio sparisce solo quando quello nuovo è completo.
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".relief-") as temporary:
        folder = Path(temporary) / "relief"
        zoom = ZOOMS[-1]
        elevation = project(load_elevation(options.source), zoom)
        while True:
            write_tiles(elevation, land, zoom, folder)
            print(f"Livello {zoom} scritto", flush=True)
            if zoom == ZOOMS[0]:
                break
            elevation = halve(elevation, zoom)
            zoom -= 1
        if output.exists():
            shutil.rmtree(output)
        folder.rename(output)
    tiles = list(output.rglob("*.webp"))
    size = sum(path.stat().st_size for path in tiles)
    print(f"{len(tiles)} riquadri, {size / 1e6:.1f} MB in {output}")


if __name__ == "__main__":
    main()
