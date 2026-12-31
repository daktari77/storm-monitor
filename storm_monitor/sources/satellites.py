"""Satelliti: elementi orbitali da CelesTrak e frequenze da SatNOGS.

Entrambe le fonti chiedono poche richieste: l'ultimo dato e l'ora dell'ultima
richiesta stanno su disco, così i limiti valgono anche dopo un riavvio e i passaggi
si calcolano anche senza rete.
"""

import asyncio
import json
import logging
import math
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from storm_monitor.feeds import Feed, fetch_bytes, plausible_date
from storm_monitor.settings import write_atomic

ELEMENTS_URL = "https://celestrak.org/NORAD/elements/gp.php"
TRANSMITTERS_URL = "https://db.satnogs.org/api/transmitters/"
INTERVAL_S = 24 * 60 * 60
# CelesTrak aggiorna ogni 2 ore e blocca chi chiede più spesso, errori compresi.
RETRY_S = 2 * 60 * 60
POLL_S = 60
# Tra le richieste delle frequenze di due satelliti.
SPACING_S = 10
# Scarto oltre il quale l'ora salvata va riscritta, dopo un salto dell'ora di sistema.
CLOCK_JUMP_S = 60

_NUMBERS = (
    "MEAN_MOTION",
    "ECCENTRICITY",
    "INCLINATION",
    "RA_OF_ASC_NODE",
    "ARG_OF_PERICENTER",
    "MEAN_ANOMALY",
    "BSTAR",
    "MEAN_MOTION_DOT",
    "MEAN_MOTION_DDOT",
)
# Bande dei 2 metri e dei 70 centimetri.
_AMATEUR_HZ = ((144_000_000, 146_000_000), (430_000_000, 440_000_000))

_log = logging.getLogger(__name__)


# --- Lettura delle risposte ---------------------------------------------------


def _parse_elements(row: dict) -> dict:
    name = row["OBJECT_NAME"].strip()
    epoch = plausible_date(datetime.fromisoformat(row["EPOCH"]))
    if epoch.tzinfo is not None:
        epoch = epoch.astimezone(UTC)
    numbers = {field: float(row[field]) for field in _NUMBERS}
    norad_id = int(row["NORAD_CAT_ID"])
    if not name or norad_id <= 0 or not all(map(math.isfinite, numbers.values())):
        raise ValueError("elementi non validi")
    return {
        "OBJECT_NAME": name,
        "OBJECT_ID": str(row.get("OBJECT_ID") or ""),
        # Skyfield vuole sempre i decimali.
        "EPOCH": epoch.strftime("%Y-%m-%dT%H:%M:%S.%f"),
        "NORAD_CAT_ID": norad_id,
        "CLASSIFICATION_TYPE": "U",
        "EPHEMERIS_TYPE": 0,
        "ELEMENT_SET_NO": 999,
        "REV_AT_EPOCH": 0,
        **numbers,
    }


def parse_omm(data: object) -> dict[int, dict]:
    """Elementi OMM per numero NORAD; le righe non valide si saltano."""
    if not isinstance(data, list):
        raise ValueError("elenco atteso")  # noqa: TRY004 - risposta errata: sempre ValueError
    elements = {}
    for row in data:
        try:
            item = _parse_elements(row)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
        elements[item["NORAD_CAT_ID"]] = item
    if not elements:
        raise ValueError("nessun satellite valido")
    return elements


@dataclass(frozen=True)
class Transmitter:
    """Una trasmissione di un satellite; ciò che non si conosce vale None."""

    description: str
    uplink_hz: int | None
    downlink_hz: int | None
    mode: str | None


def _hertz(value: object) -> int | None:
    return value if isinstance(value, int) and value > 0 else None


def _usefulness(transmitter: Transmitter) -> tuple[bool, bool]:
    """Ordine di presentazione: prima le bande radioamatoriali, poi chi ha una salita."""
    downlink = transmitter.downlink_hz or 0
    amateur = any(low <= downlink <= high for low, high in _AMATEUR_HZ)
    return not amateur, transmitter.uplink_hz is None


def parse_transmitters(data: object) -> list[Transmitter]:
    """Trasmissioni attive, prima quelle utili a un radioamatore."""
    if not isinstance(data, list):
        raise ValueError("elenco atteso")  # noqa: TRY004 - risposta errata: sempre ValueError
    found = [
        Transmitter(
            description=str(row.get("description") or ""),
            uplink_hz=_hertz(row.get("uplink_low")),
            downlink_hz=_hertz(row.get("downlink_low")),
            mode=str(row["mode"]) if row.get("mode") else None,
        )
        for row in data
        if isinstance(row, dict) and row.get("alive") is True and row.get("status") == "active"
    ]
    return sorted(found, key=_usefulness)


# --- Limiti e dati su disco ---------------------------------------------------


class _LastRequest:
    """Ora ed esito dell'ultima richiesta, senza fidarsi dell'ora di sistema.

    Il Raspberry non ha un orologio a batteria. Per una richiesta fatta da questo
    processo conta il tempo monotonico; per una letta dal disco l'ora di sistema, e
    se risulta nel futuro il tempo passato da quando è stata letta.
    """

    def __init__(self, clock: Callable[[], float], now: Callable[[], datetime]) -> None:
        self._clock, self._now = clock, now
        self._at: datetime | None = None
        self._seen = 0.0
        self._own = False
        self.succeeded = False

    def load(self, at: datetime, succeeded: bool) -> None:
        self._at, self._seen = at, self._clock()
        self._own, self.succeeded = False, succeeded

    def mark(self) -> None:
        """Registra una richiesta che sta per partire, per ora senza esito."""
        self.load(self._now(), False)
        self._own = True

    def elapsed_s(self) -> float:
        if self._at is None:
            return math.inf
        since_seen = self._clock() - self._seen
        if self._own:
            return since_seen
        return max((self._now() - self._at).total_seconds(), since_seen)

    def wait_s(self) -> float:
        """Secondi che mancano alla prossima richiesta ammessa."""
        # Nel futuro: quanto tempo sia passato non si sa, si aspetta solo il minimo.
        unknown = self._at is not None and not self._own and self._at > self._now()
        interval = INTERVAL_S if self.succeeded and not unknown else RETRY_S
        return max(0.0, interval - self.elapsed_s())

    def correct(self) -> bool:
        """Riallinea l'ora registrata dopo un salto di quella di sistema."""
        if not self._own:
            return False
        at = self._now() - timedelta(seconds=self.elapsed_s())
        if abs((at - self._at).total_seconds()) <= CLOCK_JUMP_S:
            return False
        self._at = at
        return True

    def dump(self) -> dict:
        return {"attempt_at": self._at.isoformat(), "succeeded": self.succeeded}

    def restore(self, saved: dict) -> None:
        self.load(_saved_time(saved["attempt_at"]), saved["succeeded"] is True)


def _saved_time(text: str) -> datetime:
    when = datetime.fromisoformat(text)
    if when.tzinfo is None:
        raise ValueError("ora senza fuso")
    return when


class _CachedFeed[T](Feed[T]):
    """Fonte che ricorda su disco l'ultimo dato e l'ultima richiesta."""

    def __init__(
        self,
        name: str,
        path: Path,
        *,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        super().__init__(name, INTERVAL_S, self._download, clock=clock, now=now)
        self._path = path

    async def _download(self, client: httpx.AsyncClient) -> T:
        raise NotImplementedError

    def _dump(self) -> dict:
        raise NotImplementedError

    async def _save(self) -> None:
        await asyncio.to_thread(write_atomic, self._path, json.dumps(self._dump()))

    async def _try_save(self) -> None:
        """Salva; se non riesce, il dato resta valido in memoria."""
        try:
            await self._save()
        except OSError as error:
            _log.warning("Fonte %s: dati non salvati (%s)", self.name, type(error).__name__)

    def _received(self, at: datetime) -> None:
        """Riprende un dato salvato in precedenza."""
        if self.updated_at is None or at > self.updated_at:
            self.updated_at = at
            self._updated_mono = self._clock() - max(0.0, (self._now() - at).total_seconds())


class ElementsFeed(_CachedFeed[dict[int, dict]]):
    """Elementi del gruppo radioamatoriale: una richiesta al giorno, mai entro 2 ore."""

    def __init__(self, path: Path, **times: Callable) -> None:
        super().__init__("celestrak", path, **times)
        self._last = _LastRequest(self._clock, self._now)
        self._load()

    def _load(self) -> None:
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
            self._last.restore(saved)
            if saved["elements"]:
                self.value = parse_omm(saved["elements"])
                self._received(_saved_time(saved["updated_at"]))
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
            _log.warning("Elementi orbitali salvati illeggibili (%s)", type(error).__name__)
            # Il file si scrive a ogni richiesta: la sua data vale come ora dell'ultima.
            try:
                written = self._path.stat().st_mtime
            except OSError:
                return
            self._last.load(datetime.fromtimestamp(written, UTC), False)

    def _dump(self) -> dict:
        return {
            **self._last.dump(),
            "updated_at": self.updated_at and self.updated_at.isoformat(),
            "elements": list((self.value or {}).values()),
        }

    async def _download(self, client: httpx.AsyncClient) -> dict[int, dict]:
        self._last.mark()
        # Prima della richiesta: se non si può ricordarla, non si fa.
        await self._save()
        params = {"GROUP": "amateur", "FORMAT": "json"}
        _, body = await fetch_bytes(client, ELEMENTS_URL, params)
        return parse_omm(json.loads(body))

    async def refresh(self, client: httpx.AsyncClient) -> bool:
        """Interroga CelesTrak, se è passato abbastanza tempo dall'ultima volta."""
        if self._last.wait_s() > 0:
            if self._last.correct():
                await self._try_save()
            return False
        if not await super().refresh(client):
            return False
        self._last.succeeded = True
        await self._try_save()
        return True

    def next_delay_s(self) -> float:
        # Controlli frequenti: l'ora di sistema può essere corretta in ogni momento.
        return min(POLL_S, max(1.0, self._last.wait_s()))


class _Followed:
    """Frequenze di un satellite e ultima richiesta che le riguarda."""

    def __init__(self, clock: Callable[[], float], now: Callable[[], datetime]) -> None:
        self.last = _LastRequest(clock, now)
        self.updated_at: datetime | None = None
        self.transmitters: list[Transmitter] = []
        self.error: str | None = None


class TransmittersFeed(_CachedFeed[dict[int, list[Transmitter]]]):
    """Frequenze dei soli satelliti seguiti, chieste una volta al giorno, uno alla volta."""

    def __init__(self, path: Path, followed: Callable[[], Iterable[int]], **times: Callable):
        super().__init__("satnogs", path, **times)
        self._list_followed = followed
        self._entries: dict[int, _Followed] = {}
        self._asking = 0
        self._load()
        self.value = self._collect()

    def _collect(self) -> dict[int, list[Transmitter]]:
        return {norad_id: entry.transmitters for norad_id, entry in self._entries.items()}

    def _load(self) -> None:
        try:
            for norad_id, saved in json.loads(self._path.read_text(encoding="utf-8")).items():
                entry = _Followed(self._clock, self._now)
                entry.last.restore(saved)
                entry.transmitters = [Transmitter(**item) for item in saved["transmitters"]]
                if saved["updated_at"]:
                    entry.updated_at = _saved_time(saved["updated_at"])
                    self._received(entry.updated_at)
                self._entries[int(norad_id)] = entry
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            _log.warning("Frequenze salvate illeggibili (%s)", type(error).__name__)

    def _dump(self) -> dict:
        return {
            norad_id: {
                **entry.last.dump(),
                "updated_at": entry.updated_at and entry.updated_at.isoformat(),
                "transmitters": [asdict(item) for item in entry.transmitters],
            }
            for norad_id, entry in self._entries.items()
        }

    def _due(self) -> int | None:
        """Primo satellite seguito da interrogare; None se per ora nessuno."""
        for norad_id in self._list_followed():
            entry = self._entries.get(norad_id)
            if entry is None or entry.last.wait_s() == 0:
                return norad_id
        return None

    def _forget(self) -> None:
        """Toglie chi non è più seguito, quando la sua richiesta non conta più per i limiti."""
        followed = set(self._list_followed())
        for norad_id in [n for n in self._entries if n not in followed]:
            if self._entries[norad_id].last.wait_s() == 0:
                del self._entries[norad_id]

    async def _download(self, client: httpx.AsyncClient) -> dict[int, list[Transmitter]]:
        entry = self._entries.setdefault(self._asking, _Followed(self._clock, self._now))
        entry.last.mark()
        await self._save()
        params = {"format": "json", "satellite__norad_cat_id": str(self._asking)}
        _, body = await fetch_bytes(client, TRANSMITTERS_URL, params)
        entry.transmitters = parse_transmitters(json.loads(body))
        return self._collect()

    async def refresh(self, client: httpx.AsyncClient) -> bool:
        """Interroga SatNOGS per un solo satellite, se ce n'è uno da aggiornare."""
        self._forget()
        due = self._due()
        updated = False
        if due is not None:
            self._asking = due
            updated = await super().refresh(client)
            entry = self._entries[due]
            entry.error = self.error
            if updated:
                entry.last.succeeded = True
                entry.updated_at = self.updated_at
        # `any` si fermerebbe al primo: vanno corretti tutti.
        corrected = [entry.last.correct() for entry in self._entries.values()]
        if updated or any(corrected):
            await self._try_save()
        # Resta visibile l'errore di qualunque satellite seguito.
        entries = [self._entries.get(norad_id) for norad_id in self._list_followed()]
        self.error = next((entry.error for entry in entries if entry and entry.error), None)
        return updated

    def next_delay_s(self) -> float:
        return SPACING_S if self._due() is not None else POLL_S
