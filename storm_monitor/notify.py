"""Notifiche sul telefono tramite un bot Telegram.

Il token sta nell'indirizzo di ogni richiesta e le eccezioni di httpx contengono
l'indirizzo: qui non si registra né si mostra mai il testo di un'eccezione.
"""

import asyncio
import json
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import httpx

from storm_monitor.geo import compass_it

RETRY_FOR_S = 600
TIMEOUT_S = 15
FIRST_DELAY_S = 2
MAX_DELAY_S = 30
_PERMANENT = {
    400: "richiesta rifiutata, controllare chat_id",
    401: "token non valido",
    403: "bot bloccato o senza permesso",
    404: "bot non trovato, controllare il token",
}
_TOKEN = re.compile(r"[0-9]+:[A-Za-z0-9_-]+")
_CHAT_ID = re.compile(r"-?[0-9]+|@[A-Za-z0-9_]+")
NOT_CONFIGURED = "notifiche non configurate"

CLEARED_TEXT = "Cessato allarme: nessun fulmine entro la soglia di attenzione da 30 minuti."
LOST_TEXT = "Dati fulmini interrotti durante un'allerta. Assenza di avvisi non significa sereno."
# Dopo un riavvio la distanza non è più nota.
STILL_ACTIVE_TEXT = "⚡ ALLARME ancora attivo dopo un riavvio. Non toccare antenne e cavi."
TEST_TEXT = "PROVA: messaggio di prova del monitor. Le notifiche funzionano."

_log = logging.getLogger(__name__)
# A livello INFO httpx registra l'indirizzo completo, quindi il token.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)


# --- Testi --------------------------------------------------------------------


def _where(distance_km: float | None, bearing_deg: float | None) -> str:
    """Solo distanza e direzione, mai la posizione."""
    if distance_km is None or bearing_deg is None:
        return "vicino"
    rounded = math.floor(distance_km + 0.5)
    distance = "meno di 1 km" if distance_km < 1 else f"{rounded} km"
    return f"a {distance}, direzione {compass_it(bearing_deg)}"


def attention_text(distance_km: float | None, bearing_deg: float | None) -> str:
    """Messaggio di inizio attenzione: è il momento utile per staccare le antenne."""
    where = _where(distance_km, bearing_deg)
    return f"ATTENZIONE: fulmine {where}. Stacca ora le antenne, se il temporale è ancora lontano."


def alarm_text(distance_km: float | None, bearing_deg: float | None) -> str:
    """Messaggio di inizio allarme: con i fulmini vicini le antenne non si toccano più."""
    return f"⚡ ALLARME: fulmine {_where(distance_km, bearing_deg)}. Non toccare antenne e cavi."


_LEVELS_IT = {"yellow": "gialla", "orange": "arancione", "red": "rossa"}
_RISKS_IT = {"storms": "temporali", "hydraulic": "idraulico", "hydrogeological": "idrogeologico"}


def weather_alert_text(alert: dict) -> str:
    """Allerta della Protezione Civile; la zona direbbe dove si trova la stazione."""
    days = []
    for key, name in (("today", "Oggi"), ("tomorrow", "Domani")):
        risks = [
            f"{_RISKS_IT[risk]} {_LEVELS_IT[level]}"
            for risk, level in (alert[key] or {}).items()
            if level in _LEVELS_IT
        ]
        if risks:
            days.append(f"{name}: {', '.join(risks)}.")
    title = f"Allerta meteo {_LEVELS_IT[alert['level']].upper()} nella tua zona."
    issued = datetime.fromisoformat(alert["issued"])
    source = f"Bollettino della Protezione Civile del {issued:%d/%m, ore %H:%M}."
    return " ".join((title, *days, source))


def drill_text(distance_km: float | None, bearing_deg: float | None) -> str:
    return f"PROVA, nessun fulmine reale. {alarm_text(distance_km, bearing_deg)}"


# --- Invio --------------------------------------------------------------------


@dataclass(frozen=True)
class _Credentials:
    token: str = field(repr=False)
    chat_id: int | str = field(repr=False)


@dataclass(frozen=True)
class _Failure:
    error: str
    permanent: bool = False
    retry_after_s: float = 0


def _read_credentials(path: Path | None) -> _Credentials | None:
    """Credenziali dal file JSON; None se manca, non si legge o non è valido."""
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        token, chat_id = data["token"], data["chat_id"]
        if type(chat_id) not in (int, str) or not _CHAT_ID.fullmatch(str(chat_id)):
            return None
        return _Credentials(token, chat_id) if _TOKEN.fullmatch(token) else None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


class TelegramNotifier:
    """Invia un messaggio alla volta e ricorda l'esito dell'ultimo."""

    def __init__(
        self,
        credentials: Path | None,
        client: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._path = credentials
        self._client = client
        self._clock = clock
        self._sleep = sleep
        # Prima di questo istante Telegram ha chiesto di non inviare.
        self._not_before = -math.inf
        self.configured = _read_credentials(credentials) is not None
        self.sending = False
        self.last_error: str | None = None
        self.last_sent_at: datetime | None = None

    async def send(self, text: str, wanted: Callable[[], bool] = lambda: True) -> bool:
        """Invia il testo, riprovando per 10 minuti al massimo.

        Rinuncia appena `wanted` diventa falso. Restituisce vero solo se Telegram
        ha accettato il messaggio; non solleva mai eccezioni per un invio fallito.
        """
        self.sending = True
        try:
            return await self._send(text, wanted)
        finally:
            self.sending = False

    async def _send(self, text: str, wanted: Callable[[], bool]) -> bool:
        # Riletto ogni volta: il file si può aggiungere senza riavviare.
        credentials = await asyncio.to_thread(_read_credentials, self._path)
        self.configured = credentials is not None
        if credentials is None:
            self.last_error = NOT_CONFIGURED
            return False

        deadline = self._clock() + RETRY_FOR_S
        resume_at = self._not_before
        delay = FIRST_DELAY_S
        while True:
            if resume_at >= deadline:
                error = self.last_error or "troppe richieste"
                self.last_error = f"{error}, invio abbandonato"
                return False
            # Attese brevi, per accorgersi presto che il messaggio non serve più.
            while wanted() and (left := resume_at - self._clock()) > 0:
                await self._sleep(min(left, 1))
            if not wanted():
                return False

            failure = await self._attempt(credentials, text, deadline - self._clock())
            if failure is None:
                self.last_error = None
                self.last_sent_at = datetime.now(UTC)
                return True
            self.last_error = failure.error
            _log.warning("Notifica non inviata: %s", failure.error)
            if failure.permanent:
                return False
            now = self._clock()
            if failure.retry_after_s:
                self._not_before = now + failure.retry_after_s
            resume_at = now + max(delay, failure.retry_after_s)
            delay = min(delay * 2, MAX_DELAY_S)

    async def _attempt(
        self, credentials: _Credentials, text: str, left_s: float
    ) -> _Failure | None:
        """Una sola richiesta; None se Telegram ha accettato il messaggio."""
        try:
            async with asyncio.timeout(min(TIMEOUT_S, left_s)):
                response = await self._client.post(
                    f"https://api.telegram.org/bot{credentials.token}/sendMessage",
                    json={"chat_id": credentials.chat_id, "text": text},
                    timeout=TIMEOUT_S,
                    follow_redirects=False,
                )
        except (TimeoutError, httpx.TimeoutException):
            return _Failure("tempo scaduto")
        except httpx.HTTPError:
            return _Failure("errore di rete")
        except Exception as exc:  # noqa: BLE001 - il testo può contenere l'indirizzo
            return _Failure(f"errore interno ({type(exc).__name__})")

        status = response.status_code
        if status in _PERMANENT:
            return _Failure(f"{_PERMANENT[status]} (HTTP {status})", permanent=True)
        try:
            body = response.json()
        except (ValueError, RecursionError):
            body = None
        body = body if isinstance(body, dict) else {}
        if status == 429:
            return _Failure("troppe richieste", retry_after_s=_retry_after(body))
        if status != 200:
            return _Failure(f"risposta HTTP {status}")
        return None if body.get("ok") is True else _Failure("risposta non valida")


def _retry_after(body: dict) -> float:
    parameters = body.get("parameters")
    value = parameters.get("retry_after") if isinstance(parameters, dict) else None
    return value if type(value) is int and value > 0 else 0
