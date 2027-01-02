"""Fulmini dal satellite Meteosat (MTG, Lightning Imager), dal Data Store di EUMETSAT.

Ogni prodotto copre 10 minuti e arriva poco dopo la loro fine: un fulmine si
conosce con 1-12 minuti di ritardo. La fonte è attiva solo finché i prodotti,
senza buchi, arrivano a meno di `delay_s` da adesso.
"""

import asyncio
import io
import json
import logging
import math
import re
import time
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import h5py
import httpx
import numpy as np

from storm_monitor.feeds import fetch_bytes, plausible_date
from storm_monitor.lightning.alarm import Strike
from storm_monitor.settings import write_atomic

COLLECTION = "EO:EUM:DAT:0691"
TOKEN_URL = "https://user.eumetsat.int/cas/oauth2.0/accessToken"
CLIENT_ID = "api-public-auth-code"
SEARCH_URL = "https://api.eumetsat.int/data/search-products/2.0.0/os"
PRODUCT_URL = (
    f"https://api.eumetsat.int/data/download/2.0.0/collections/{quote(COLLECTION, safe='')}"
    "/products/"
)
POLL_S = 60
# Ritardo massimo normale: 10 minuti di prodotto, pubblicazione, attesa e margine.
MAX_DELAY = timedelta(minutes=15)
# All'avvio si recuperano i prodotti recenti: un temporale può essere già in corso.
LOOK_BACK = timedelta(minutes=60)
# Oltre questo anticipo dei dati è sbagliata l'ora di sistema, e con lei ogni età.
CLOCK_MARGIN = timedelta(minutes=1)
JOIN_MARGIN = timedelta(seconds=1)
MAX_BODY_BYTES = 50 * 1024 * 1024
STRIKES_PER_TURN = 500
# Europa e Mediterraneo (lat, lon): il disco intero riempirebbe memoria e mappa di
# fulmini africani, a scapito di quelli utili.
AREA = ((25, 65), (-20, 45))
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
_FILL_SHORT = -32767

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Product:
    id: str
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Flash:
    lat: float
    lon: float
    at: datetime


def read_refresh_token(path: Path | None) -> str | None:
    """Permesso salvato da `deploy/eumetsat_setup.py`; None se manca o non è valido."""
    if path is None:
        return None
    try:
        token = json.loads(path.read_text(encoding="utf-8"))["refresh_token"]
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    return token if _is_token(token) else None


def _is_token(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[!-~]+", value) is not None


def parse_products(body: bytes) -> list[Product]:
    """Prodotti trovati dalla ricerca, dal più vecchio."""
    products = []
    try:
        for feature in json.loads(body)["features"]:
            start, end = (
                plausible_date(datetime.fromisoformat(text)).astimezone(UTC)
                for text in feature["properties"]["date"].split("/")
            )
            if not isinstance(feature["id"], str) or not start < end:
                raise ValueError("prodotto non valido")
            products.append(Product(feature["id"], start, end))
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("elenco dei prodotti non valido") from exc
    return sorted(products, key=lambda product: product.start)


def parse_flashes(body: bytes, product: Product) -> list[Flash]:
    """Fulmini di un prodotto. Il disco terrestre senza fulmini è un guasto, non un dato."""
    flashes = []
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            for entry in archive.infolist():
                if "CHK-BODY" not in entry.filename or not entry.filename.endswith(".nc"):
                    continue
                if entry.file_size > MAX_BODY_BYTES:
                    raise ValueError("file troppo grande")
                flashes += _read_body(archive.read(entry), product)
    except (zipfile.BadZipFile, KeyError, OSError, RuntimeError, TypeError) as exc:
        raise ValueError("prodotto illeggibile") from exc
    if not flashes:
        raise ValueError("prodotto senza fulmini")
    return flashes


def _read_body(body: bytes, product: Product) -> list[Flash]:
    with h5py.File(io.BytesIO(body), "r") as file:
        units = file["flash_time"].attrs["units"]
        units = units.decode() if isinstance(units, bytes) else str(units)
        if not units.startswith("seconds since 2000-01-01"):
            raise ValueError("unità di tempo non prevista")
        times = np.asarray(file["flash_time"][()], dtype=float)
        lat, lon = _degrees(file["latitude"]), _degrees(file["longitude"])
    if not times.ndim == 1 or not times.shape == lat.shape == lon.shape:
        raise ValueError("dimensioni diverse")
    first = (product.start - _EPOCH).total_seconds() - 60
    last = (product.end - _EPOCH).total_seconds() + 60
    # I confronti scartano anche NaN e valori di riempimento.
    good = (times >= first) & (times <= last) & (abs(lat) <= 90) & (abs(lon) <= 180)
    return [
        Flash(float(a), float(b), _EPOCH + timedelta(seconds=float(t)))
        for a, b, t in zip(lat[good], lon[good], times[good], strict=True)
    ]


def _degrees(data: h5py.Dataset) -> np.ndarray:
    raw = data[()]

    def attribute(name: str, default: float) -> float:
        return float(np.ravel(data.attrs.get(name, default))[0])

    degrees = raw * attribute("scale_factor", 1) + attribute("add_offset", 0)
    return np.where(raw == attribute("_FillValue", _FILL_SHORT), np.nan, degrees)


class EumetsatSource:
    delay_s = MAX_DELAY.total_seconds()

    def __init__(
        self,
        permit: Path | None,
        client: httpx.AsyncClient,
        *,
        watched: Callable[[], tuple[float, float, float] | None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._path = permit
        self._client = client
        # Posizione e raggio in km da sorvegliare, dalle impostazioni.
        self._watched = watched
        self._clock = clock
        self._now = now
        self._sleep = sleep
        self._token: str | None = None
        self._token_until = 0.0
        # Permesso rinnovato e non ancora scritto su disco: quello sul disco può non valere più.
        self._unsaved: str | None = None
        # Prodotti già letti; restano dopo un riavvio di `run`, per non contarli due volte.
        self._done: dict[str, Product] = {}
        self._covered: datetime | None = None
        self._problem: str | None = None

    @property
    def covered_until(self) -> datetime | None:
        return self._covered

    async def run(
        self, on_strike: Callable[[Strike], None], on_status: Callable[[bool], None]
    ) -> None:
        self._covered = None
        while True:
            problem = None
            try:
                # Oltre il ritardo ammesso lo stato va comunque aggiornato.
                async with asyncio.timeout(2 * POLL_S):
                    await self._poll(on_strike)
            except Exception as error:  # noqa: BLE001
                problem = _describe(error)
            ok = self._advance()
            watched = self._watched()
            if watched is not None and not _covers(*watched):
                # Lì i fulmini vengono scartati: «sereno» sarebbe falso.
                ok, problem = False, "posizione fuori dall'area coperta"
            on_status(ok)
            if problem != self._problem:
                self._problem = problem
                _log.warning("Fulmini EUMETSAT: %s", problem or "di nuovo regolari")
            await self._sleep(POLL_S)

    async def _poll(self, on_strike: Callable[[Strike], None]) -> None:
        token = await self._get_token()
        now = self._now()
        since = (now - LOOK_BACK).strftime("%Y-%m-%dT%H:%M:%SZ")
        _, body = await fetch_bytes(
            self._client,
            SEARCH_URL,
            {"format": "json", "pi": COLLECTION, "dtstart": since, "c": "20"},
        )
        products = parse_products(body)
        self._done = {
            id_: product for id_, product in self._done.items() if product.end > now - 2 * LOOK_BACK
        }
        failure = None
        for product in products:
            if product.id in self._done or product.end > now + CLOCK_MARGIN:
                continue
            try:
                flashes = await self._download(product, token)
            except Exception as error:
                if _status(error) in (401, 403):
                    raise  # accesso rifiutato: insistere sugli altri è inutile
                # Un prodotto guasto non trattiene i successivi; si ritenta al prossimo giro.
                failure = error
                continue
            self._done[product.id] = product
            near = [flash for flash in flashes if _inside(AREA, flash.lat, flash.lon)]
            await self._deliver(near, on_strike)
        if failure is not None:
            raise failure

    async def _deliver(self, flashes: list[Flash], on_strike: Callable[[Strike], None]) -> None:
        for count, flash in enumerate(flashes, 1):
            age_s = (self._now() - flash.at).total_seconds()
            on_strike(Strike(flash.lat, flash.lon, max(0.0, age_s)))
            if count % STRIKES_PER_TURN == 0:
                # Decine di migliaia di fulmini non devono fermare suono e pagina.
                await asyncio.sleep(0)

    async def _download(self, product: Product, token: str) -> list[Flash]:
        try:
            # Senza redirezioni: la chiave di accesso non deve raggiungere altri siti.
            _, body = await fetch_bytes(
                self._client,
                PRODUCT_URL + quote(product.id, safe=""),
                headers={"Authorization": f"Bearer {token}"},
                follow_redirects=False,
            )
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 401:
                self._token = None
            raise
        return await asyncio.to_thread(parse_flashes, body, product)

    async def _get_token(self) -> str:
        if self._token is None or self._clock() >= self._token_until:
            permit = self._unsaved or read_refresh_token(self._path)
            if permit is None:
                raise _NotConfigured
            self._token, lifetime, self._unsaved = await renew(self._client, permit)
            self._token_until = self._clock() + lifetime - 60
        if self._unsaved is not None:
            # Ogni rinnovo sostituisce il permesso: va scritto prima di ogni altra attesa.
            try:
                write_atomic(self._path, json.dumps({"refresh_token": self._unsaved}))
                self._unsaved = None
            except OSError as error:
                _log.warning("Permesso EUMETSAT non salvato: %s", type(error).__name__)
        return self._token

    def _advance(self) -> bool:
        """Vero se i dati, senza buchi, arrivano abbastanza vicino ad adesso."""
        now = self._now()
        products = sorted(self._done.values(), key=lambda product: product.start)
        if self._covered is None:
            self._covered = max((product.end for product in products), default=None)
        else:
            for product in products:
                if product.start <= self._covered + JOIN_MARGIN:
                    self._covered = max(self._covered, product.end)
        if self._covered is None or not -CLOCK_MARGIN <= now - self._covered <= MAX_DELAY:
            # Dopo un buco si riparte dai dati più nuovi, con una nuova osservazione.
            self._covered = None
            return False
        return True


def _inside(area: tuple, lat: float, lon: float) -> bool:
    (south, north), (west, east) = area
    return south <= lat <= north and west <= lon <= east


def _covers(lat: float, lon: float, km: float) -> bool:
    """Vero se tutto il cerchio sta nell'area, con un piccolo margine."""
    north_south = km / 110
    widest = min(abs(lat) + north_south, 89)
    east_west = north_south / math.cos(math.radians(widest))
    return _inside(AREA, lat - north_south, lon - east_west) and _inside(
        AREA, lat + north_south, lon + east_west
    )


class _NotConfigured(Exception):
    pass


async def renew(client: httpx.AsyncClient, permit: str) -> tuple[str, float, str]:
    """Rende chiave temporanea, durata in secondi e nuovo permesso di 30 giorni."""
    _, body = await fetch_bytes(
        client,
        TOKEN_URL,
        form={"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": permit},
    )
    try:
        data = json.loads(body)
        token, permit = data["access_token"], data["refresh_token"]
        lifetime = float(data["expires_in"])
    except (KeyError, TypeError) as exc:
        raise ValueError("risposta di accesso non valida") from exc
    if not _is_token(token) or not _is_token(permit):
        raise ValueError("risposta di accesso non valida")
    return token, lifetime, permit


def _status(error: Exception) -> int | None:
    return error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None


def _describe(error: Exception) -> str:
    """Motivo breve per il registro: mai chiavi, indirizzi o contenuti ricevuti."""
    if isinstance(error, _NotConfigured):
        return "accesso non configurato"
    if isinstance(error, httpx.HTTPStatusError):
        if error.request.url.path.endswith("/accessToken") and _status(error) in (400, 401):
            return "accesso scaduto o rifiutato, ripetere eumetsat_setup.py"
        return f"risposta HTTP {_status(error)}"
    return type(error).__name__
