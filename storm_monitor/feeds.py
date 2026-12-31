"""Ciclo di aggiornamento e stato di ogni fonte di dati."""

import asyncio
import contextlib
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Self

import httpx

USER_AGENT = "storm-monitor/1.0"
TIMEOUT_S = 15
# Vale per la connessione e di nuovo per il TLS: insieme finiscono prima del tempo totale,
# così una rete che non risponde si distingue da una fonte lenta.
CONNECT_TIMEOUT_S = 7
MAX_BYTES = 10 * 1024 * 1024
MAX_BACKOFF_S = 900
OFFLINE_RETRY_S = 10
_MAX_REDIRECTS = 5

_log = logging.getLogger(__name__)


class ResponseTooLarge(ValueError):
    """La risposta supera MAX_BYTES."""


async def fetch_bytes(
    client: httpx.AsyncClient,
    url: str,
    params: dict[str, str] | None = None,
    *,
    json_body: object | None = None,
    form: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    follow_redirects: bool = True,
) -> tuple[int, bytes]:
    """Scarica un indirizzo e rende stato e corpo.

    Vale un tempo massimo complessivo, il corpo è limitato mentre arriva e le
    redirezioni sono seguite solo verso https. Ogni stato non 2xx è un errore.
    Con `json_body` o `form` la richiesta è una POST, che non segue redirezioni.
    Con `headers` riservati va escluso `follow_redirects`: li riceverebbe ogni tappa.
    """
    method = "GET" if json_body is None and form is None else "POST"
    async with asyncio.timeout(TIMEOUT_S):
        request_url = httpx.URL(url)
        if params:
            request_url = request_url.copy_merge_params(params)
        for _ in range(_MAX_REDIRECTS + 1):
            async with client.stream(
                method,
                request_url,
                json=json_body,
                data=form,
                headers={"User-Agent": USER_AGENT, **(headers or {})},
                timeout=httpx.Timeout(TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
                follow_redirects=False,
            ) as response:
                if response.has_redirect_location:
                    if method != "GET" or not follow_redirects:
                        raise httpx.UnsupportedProtocol("redirezione non ammessa")
                    request_url = request_url.join(response.headers["location"])
                    if request_url.scheme != "https":
                        raise httpx.UnsupportedProtocol("redirezione non sicura")
                    continue
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise ResponseTooLarge
                return response.status_code, bytes(body)
        raise httpx.TooManyRedirects("troppe redirezioni")


def _describe(exc: Exception) -> str:
    """Messaggio breve per l'interfaccia: mai indirizzi o contenuti ricevuti."""
    if isinstance(exc, TimeoutError | httpx.TimeoutException):
        return "tempo scaduto"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"risposta HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.HTTPError):
        return "errore di rete"
    if isinstance(exc, ResponseTooLarge):
        return "risposta troppo grande"
    if isinstance(exc, ValueError):
        return "risposta non valida"
    return "errore interno"


def plausible_date(when: datetime) -> datetime:
    """Rifiuta gli anni assurdi: vicino ai limiti di `datetime` ogni conto fallisce."""
    if not 2000 <= when.year < 2100:
        raise ValueError("data non plausibile")
    return when


# Differenza ammessa fra l'orologio della fonte e il nostro.
CLOCK_TOLERANCE = timedelta(minutes=10)


@dataclass(frozen=True)
class Dated[T]:
    """Un dato con la sua ora e il periodo in cui vale come attuale."""

    value: T
    at: datetime
    since: datetime
    until: datetime

    @classmethod
    def measured(cls, value: T, at: datetime, max_age: timedelta) -> Self:
        """Una misura: è attuale finché non supera l'età massima."""
        return cls(value, at, at, at + max_age)

    def is_old(self, now: datetime) -> bool:
        """Vero fuori dal periodo; anche un'ora futura non è credibile."""
        return not self.since - CLOCK_TOLERANCE <= now <= self.until


class Feed[T]:
    """Una fonte: ultimo valore valido, ora di ricezione ed eventuale errore."""

    def __init__(
        self,
        name: str,
        interval_s: int,
        fetch: Callable[[httpx.AsyncClient], Awaitable[T | Dated[T]]],
        *,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        clock_ok: Callable[[], bool] = lambda: False,
    ) -> None:
        self.name = name
        self.interval_s = interval_s
        self.value: T | None = None
        self.updated_at: datetime | None = None
        self.error: str | None = None
        self._wake = asyncio.Event()
        self._fetch = fetch
        self._clock = clock
        self._now = now
        # Senza un'ora di sistema affidabile l'età propria del dato non si giudica.
        self._clock_ok = clock_ok
        self._dated: Dated[T] | None = None
        self._unjudged: Dated[T] | None = None
        # L'età si misura col tempo monotonico: l'ora di sistema può saltare.
        self._updated_mono: float | None = None
        self._failures = 0
        self._unreachable = False

    @property
    def stale(self) -> bool:
        """Vero se mai aggiornata, ferma da più di tre intervalli o con un dato vecchio."""
        if self._updated_mono is None:
            return True
        if self._dated and self._clock_ok() and self._is_old(self._dated):
            return True
        return self._clock() - self._updated_mono > 3 * self.interval_s

    def _is_old(self, dated: Dated[T]) -> bool:
        """Giudizio che non solleva mai: lo stato va inviato anche se una fonte è guasta."""
        try:
            return dated.is_old(self._now())
        except Exception as exc:  # noqa: BLE001
            # Si ripete a ogni invio: un solo avviso per dato.
            if self._unjudged is not dated:
                self._unjudged = dated
                _log.warning("Fonte %s: età non valutabile (%s)", self.name, type(exc).__name__)
            return True

    @property
    def data_at(self) -> datetime | None:
        """Ora propria del dato, se la fonte la dichiara."""
        return self._dated and self._dated.at

    async def refresh(self, client: httpx.AsyncClient) -> bool:
        """Interroga la fonte; in caso di errore resta l'ultimo valore valido."""
        try:
            value = await self._fetch(client)
        except Exception as exc:  # noqa: BLE001 - CancelledError si propaga comunque
            self._failures += 1
            self._unreachable = isinstance(exc, httpx.ConnectError | httpx.ConnectTimeout)
            self.error = _describe(exc)
            # Solo il tipo: il testo dell'eccezione può contenere l'indirizzo.
            _log.warning("Fonte %s: %s (%s)", self.name, self.error, type(exc).__name__)
            return False
        self._dated = value if isinstance(value, Dated) else None
        self.value = self._dated.value if self._dated else value
        self.updated_at = self._now()
        self._updated_mono = self._clock()
        self.error = None
        self._failures = 0
        return True

    def next_delay_s(self) -> float:
        """Intervallo normale; dopo gli errori raddoppia a ogni tentativo, fino a 900 s.

        Senza connessione (Wi-Fi non ancora pronto all'accensione) si parte da pochi
        secondi: la fonte non ha ricevuto nulla e la mappa non resta vuota a lungo.
        """
        if not self._failures:
            return self.interval_s
        first = min(self.interval_s, OFFLINE_RETRY_S) if self._unreachable else self.interval_s
        # L'esponente è limitato per non far crescere il numero senza fine.
        return min(first * 2 ** min(self._failures - 1, 10), MAX_BACKOFF_S)

    def wake(self) -> None:
        """Fa interrogare subito la fonte, per esempio se è cambiata la posizione."""
        self._wake.set()

    async def run(self, client: httpx.AsyncClient, on_change: Callable[[], object]) -> None:
        """Aggiorna la fonte finché il task non viene annullato."""
        while True:
            # Prima della richiesta: una sveglia arrivata durante lo scarico vale ancora.
            self._wake.clear()
            await self.refresh(client)
            try:
                result = on_change()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:  # noqa: BLE001 - il ciclo non deve fermarsi
                # Solo il tipo: il testo può contenere coordinate o indirizzi.
                _log.error(
                    "Fonte %s: errore nella notifica del cambiamento (%s)",
                    self.name,
                    type(exc).__name__,
                )
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.next_delay_s()):
                    await self._wake.wait()


class GridFeed[T](Feed[T]):
    """Dopo un errore non insiste: ogni tentativo può costare una richiesta per punto."""

    def next_delay_s(self) -> float:
        # Senza connessione la richiesta non è partita e si può riprovare presto.
        return super().next_delay_s() if self._unreachable else self.interval_s
