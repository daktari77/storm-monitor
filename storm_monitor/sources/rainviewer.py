"""Radar di riserva ed estero: RainViewer. Le tile le chiede il browser."""

import json
import re
from datetime import UTC, datetime

import httpx

from storm_monitor.feeds import fetch_bytes

URL = "https://api.rainviewer.com/public/weather-maps.json"
INTERVAL_S = 600
MAX_ZOOM = 7
# Un'ora a passi di 10 minuti: meno tile da chiedere, con il limite di 100 al minuto.
FRAMES = 7
# Misura 256, schema di colori 2 («Universal Blue»), opzioni 1_1.
_TILE = "/256/{z}/{x}/{y}/2/1_1.png"
_HOST = re.compile(r"https://(?:[a-z0-9-]+\.)*rainviewer\.com")
_PATH = re.compile(r"(?:/[A-Za-z0-9_-]+)+")


def parse_rainviewer(data: object) -> list[tuple[datetime, str]]:
    """Ora e modello di indirizzo delle tile di ogni fotogramma, in ordine di tempo."""
    try:
        host = data["host"]
        past = list(data["radar"]["past"])
    except (KeyError, TypeError):
        raise ValueError("elenco RainViewer incompleto") from None
    if not isinstance(host, str) or not _HOST.fullmatch(host):
        raise ValueError("server delle tile non ammesso")
    frames = {}
    for entry in past:
        try:
            path = entry["path"]
            when = datetime.fromtimestamp(int(entry["time"]), UTC)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        if isinstance(path, str) and _PATH.fullmatch(path):
            frames[when] = f"{host}{path}{_TILE}"
    if not frames:
        raise ValueError("nessun fotogramma RainViewer")
    return sorted(frames.items())


async def fetch_rainviewer(client: httpx.AsyncClient) -> list[tuple[datetime, str]]:
    _, body = await fetch_bytes(client, URL)
    return parse_rainviewer(json.loads(body))
