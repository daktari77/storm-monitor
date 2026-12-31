import importlib.util
import json
import math
import re
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from storm_monitor import app as app_module
from storm_monitor.sources.radar_dpc import SCALE

STATIC = Path(app_module.__file__).parent / "static"
SCRIPT = Path(__file__).resolve().parent.parent / "tools" / "build_relief.py"

spec = importlib.util.spec_from_file_location("build_relief", SCRIPT)
relief = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relief)


def mask_at(land, lat, lon):
    x, y = tile_at(8, lat, lon)
    return relief.land_mask(land, 8, range(x, x + 1), y)


def tile_at(zoom, lat, lon):
    """Riquadro Web Mercator che contiene il punto."""
    size = 2**zoom
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2
    return int((lon + 180) / 360 * size), int(y * size)


def rgb(color):
    return np.array(list(bytes.fromhex(color[1:])), dtype=float)


def lab(color):
    """Da sRGB a CIELAB, bianco D65."""
    c = color / 255
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    matrix = [[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]]
    xyz = np.array(matrix) @ c / [0.9505, 1, 1.089]
    x, y, z = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.array([116 * y - 16, 500 * (x - y), 200 * (y - z)])


def test_bands_follow_the_elevation():
    heights = np.array([[-5, 0, 199, 200, 999, 1000, 2999, 3000, 4800]], dtype=np.float32)
    colored = relief.colorize(heights, np.ones_like(heights))
    colors = [tuple(bytes.fromhex(color[1:])) for _, color in relief.BANDS]
    assert [tuple(map(int, p)) for p in colored[0]] == [
        colors[i] for i in (0, 0, 0, 1, 2, 3, 4, 5, 5)
    ]


def test_flat_ground_has_no_shade_and_slopes_stay_in_range():
    pixel = np.full((64, 1), 430.0)
    assert np.allclose(relief.hillshade(np.full((64, 64), 700.0), pixel, 8), 1.0)
    rows, columns = np.mgrid[0:64, 0:64]
    # Luce da nord-ovest: la parete che guarda a nord-ovest è più chiara di quella opposta.
    rising = relief.hillshade((rows + columns) * 100.0, pixel, 8)
    falling = relief.hillshade(-(rows + columns) * 100.0, pixel, 8)
    assert rising.mean() > 1 > falling.mean()
    assert min(rising.min(), falling.min()) >= relief.SHADE[0]
    assert max(rising.max(), falling.max()) <= relief.SHADE[1]


def test_sea_is_transparent_and_land_is_opaque():
    data = json.loads((STATIC / "basemap/land.geojson").read_text(encoding="utf-8"))
    land = relief.project_land(data)
    # Mare a ovest della Sardegna, poi Ungheria.
    assert mask_at(land, 40.0, 6.5).max() == 0
    assert mask_at(land, 47.0, 20.0).min() == 255


@pytest.mark.parametrize("shade", [0.8, 1.0, 1.2])
def test_rain_stands_out_on_every_band(shade):
    for _, band in relief.BANDS:
        ground = np.clip(rgb(band) * shade, 0, 255)
        for _, rain in SCALE:
            mixed = 0.75 * rgb(rain) + 0.25 * ground  # OPACITY di radar.js
            assert np.linalg.norm(lab(mixed) - lab(ground)) >= 20


def test_tiles_are_complete_and_small():
    folder = STATIC / "basemap/relief"
    expected = {
        f"{zoom}/{x}/{y}.webp"
        for zoom in relief.ZOOMS
        for x in relief.tile_range(zoom)[0]
        for y in relief.tile_range(zoom)[1]
    }
    files = {path.relative_to(folder).as_posix(): path for path in folder.rglob("*.webp")}
    assert set(files) == expected
    assert sum(path.stat().st_size for path in files.values()) < 12_000_000


def pixel_at(zoom, lat, lon):
    """Colore e opacità del rilievo incluso nell'app in un punto."""
    size = 2**zoom
    x = (lon + 180) / 360 * size
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * size
    path = STATIC / f"basemap/relief/{zoom}/{int(x)}/{int(y)}.webp"
    with Image.open(path) as tile:
        return tile.convert("RGBA").getpixel((int(x % 1 * 256), int(y % 1 * 256)))


def nearest_band(color):
    """Fascia più vicina, con qualunque ombreggiatura ammessa."""
    shades = np.linspace(*relief.SHADE, 21)[:, None]
    return min(
        range(len(relief.BANDS)),
        key=lambda i: np.linalg.norm(rgb(relief.BANDS[i][1]) * shades - color, axis=1).min(),
    )


@pytest.mark.parametrize("zoom", [6, 8])
def test_tiles_show_known_places(zoom):
    assert pixel_at(zoom, 40.0, 12.0)[3] == 0  # Tirreno
    places = {"Milano": (45.46, 9.19), "Madrid": (40.42, -3.70), "Monte Bianco": (45.833, 6.865)}
    colors = {name: pixel_at(zoom, *place) for name, place in places.items()}
    assert {color[3] for color in colors.values()} == {255}
    assert nearest_band(colors["Milano"][:3]) == 0
    assert nearest_band(colors["Madrid"][:3]) == 2
    assert nearest_band(colors["Monte Bianco"][:3]) >= 3


def test_legend_matches_the_tiles():
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    key = re.search(r'<p class="relief-key">(.*?)</p>', page, re.DOTALL)[1]
    shown = re.findall(r'<i style="background: var\((--relief-\d)\)"></i>(\d+)', key)
    css = (STATIC / "css/theme.css").read_text(encoding="utf-8")
    tokens = dict(re.findall(r"(--relief-\d): (#\w{6});", css))
    assert [(tokens[name], int(limit)) for name, limit in shown] == [
        (color, limit) for limit, color in relief.BANDS
    ]


def test_flat_land_matches_the_first_band():
    css = (STATIC / "css/theme.css").read_text(encoding="utf-8")
    assert f"--map-land: {relief.BANDS[0][1]};" in css


def test_night_dims_the_relief():
    css = (STATIC / "css/app.css").read_text(encoding="utf-8")
    assert "body.night .leaflet-relief-pane, body.night .relief-key i { opacity: 0.3; }" in css
