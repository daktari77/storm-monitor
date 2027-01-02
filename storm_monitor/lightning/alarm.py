"""Macchina a stati dell'allarme fulmini: logica pura, senza I/O.

L'istante `now` è sempre passato dal chiamante e proviene da `time.monotonic()`.
La regola di sicurezza è che la mancanza di dati non produce mai «sereno» né un
cessato allarme: un livello scade solo dopo un'intera finestra senza fulmini che
lo riguardino e con la fonte osservata senza interruzioni per la stessa durata.
Se la fonte consegna i fulmini in ritardo, tutte le attese si allungano di quel ritardo.
"""

import heapq
import itertools
import math
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum, IntEnum

from storm_monitor.geo import bearing_deg, distance_km

MAX_STRIKES = 20000
# Entro questa distanza i fulmini hanno la precedenza, in memoria e sulla mappa.
NEAR_KM = 150
# La tendenza confronta due intervalli di 10 minuti, ognuno con almeno 3 fulmini.
TREND_BLOCK_S = 600
TREND_STRIKES = 3
TREND_KM = 5

# (istante, progressivo, lat, lon, distanza dal QTH)
type _Entry = tuple[float, int, float, float, float | None]


@dataclass(frozen=True)
class Strike:
    """Fulmine: posizione ed età in secondi al momento della ricezione."""

    lat: float
    lon: float
    age_s: float = 0.0


class Level(IntEnum):
    NONE = 0
    ATTENTION = 1
    ALARM = 2


class Event(Enum):
    ATTENTION_STARTED = "attention_started"
    ATTENTION_CLEARED = "attention_cleared"
    ALARM_STARTED = "alarm_started"
    ALARM_CLEARED = "alarm_cleared"
    DATA_LOST = "data_lost"


_STARTED = {Level.ATTENTION: Event.ATTENTION_STARTED, Level.ALARM: Event.ALARM_STARTED}


@dataclass(frozen=True)
class Snapshot:
    """Stato dell'allarme in un dato istante.

    `display` vale "clear", "observing", "attention", "alarm" o "unavailable".
    """

    level: Level
    display: str
    source_ok: bool
    observing_left_s: int
    last_distance_km: float | None
    last_bearing_deg: float | None
    last_age_s: float | None


@dataclass(frozen=True)
class LastStrike:
    """Ultimo fulmine entro una distanza, visto da un punto."""

    distance_km: float
    bearing_deg: float
    age_s: float


class AlarmMachine:
    def __init__(
        self,
        attention_km: float,
        alarm_km: float,
        window_s: float = 1800,
        lost_after_s: float = 60,
        delay_s: float = 0,
    ):
        self._attention_km = attention_km
        self._alarm_km = alarm_km
        self._shown_s = window_s
        # Un fulmine di `window_s` fa può non essere ancora arrivato.
        self._window_s = window_s + delay_s
        self._lost_after_s = lost_after_s
        self._qth: tuple[float, float] | None = None

        # Ultimo fulmine che sostiene ciascun livello; None se il livello non è attivo.
        self._attention_at: float | None = None
        self._alarm_at: float | None = None
        # Livello alzato da `configure` e non ancora annunciato.
        self._pending = Level.NONE

        self._connected = False
        self._observed_since = 0.0
        self._down_since: float | None = None
        self._lost_warned = False

        # Due heap ordinati per istante: a memoria piena si scarta prima da quello lontano.
        # Senza QTH la distanza manca e tutto è lontano.
        self._near: list[_Entry] = []
        self._far: list[_Entry] = []
        self._seq = itertools.count()

    @property
    def level(self) -> Level:
        """Livello attuale; a differenza di `snapshot` non esamina i fulmini."""
        if self._alarm_at is not None:
            return Level.ALARM
        if self._attention_at is not None:
            return Level.ATTENTION
        return Level.NONE

    def configure(
        self,
        qth: tuple[float, float] | None,
        attention_km: float,
        alarm_km: float,
        now: float,
    ) -> None:
        """Cambia QTH e soglie e rivaluta i fulmini conservati.

        Può alzare il livello, annunciato dal `tick` successivo; non lo abbassa mai.
        """
        self._seen(now)
        self._prune(now)
        if qth != self._qth or attention_km > self._attention_km:
            # Sulla nuova area non si è ancora osservato nulla.
            self._observed_since = now
        self._qth = qth
        self._attention_km = attention_km
        self._alarm_km = alarm_km
        before = self.level
        strikes = [
            (at, seq, lat, lon, self._distance(lat, lon)) for at, seq, lat, lon, _ in self._all()
        ]
        self._near = [entry for entry in strikes if self._is_near(entry[4])]
        self._far = [entry for entry in strikes if not self._is_near(entry[4])]
        heapq.heapify(self._near)
        heapq.heapify(self._far)
        for at, _, _, _, distance in strikes:
            # Un fulmine vecchio quanto la finestra non riattiva un livello appena cessato.
            if at > now - self._window_s:
                self._trigger(distance, at)
        if self.level > before:
            self._pending = self.level

    def set_source(self, ok: bool, now: float) -> list[Event]:
        """Registra lo stato della fonte; `True` ripetuto è solo un segno di vita."""
        self._seen(now)
        if ok and not self._connected:
            self._connected = True
            self._observed_since = now
            self._down_since = None
            self._lost_warned = False
        elif not ok and self._connected:
            self._connected = False
            self._down_since = now
        return []

    def on_strike(self, strike: Strike, now: float) -> list[Event]:
        """Registra un fulmine, anche in ritardo o con la fonte segnata come assente."""
        self._seen(now)
        self._prune(now)
        if not (-90 <= strike.lat <= 90 and -180 <= strike.lon <= 180):
            return []  # anche NaN e infiniti
        if not math.isfinite(strike.age_s) or strike.age_s >= self._window_s:
            return []
        at = now - max(strike.age_s, 0.0)
        distance = self._distance(strike.lat, strike.lon)
        heap = self._near if self._is_near(distance) else self._far
        heapq.heappush(heap, (at, next(self._seq), strike.lat, strike.lon, distance))
        if len(self._near) + len(self._far) > MAX_STRIKES:
            heapq.heappop(self._far or self._near)

        before = self.level
        self._trigger(distance, at)
        if self.level > before:
            self._pending = Level.NONE  # superato dal livello più alto
            return [_STARTED[self.level]]
        return []

    def tick(self, now: float) -> list[Event]:
        """Emette gli avvisi in sospeso e fa scadere i livelli: è l'unico che abbassa."""
        self._seen(now)
        self._prune(now)
        events = []
        if self._pending:
            events.append(_STARTED[self._pending])
            self._pending = Level.NONE

        if not self._connected:
            down_for = now - self._down_since
            if self.level and not self._lost_warned and down_for >= self._lost_after_s:
                self._lost_warned = True
                events.append(Event.DATA_LOST)
        elif now - self._observed_since >= self._window_s:
            if self._expired(self._alarm_at, now):
                self._alarm_at = None
                events.append(Event.ALARM_CLEARED)
            if self._expired(self._attention_at, now):
                self._attention_at = None
                events.append(Event.ATTENTION_CLEARED)
        return events

    def restore(self, level: Level, now: float) -> None:
        """Ripristina un livello salvato, come se l'ultimo fulmine fosse arrivato ora."""
        self._seen(now)
        if level >= Level.ATTENTION:
            self._attention_at = _latest(self._attention_at, now)
        if level >= Level.ALARM:
            self._alarm_at = _latest(self._alarm_at, now)
        if level >= self._pending:
            self._pending = Level.NONE

    def snapshot(self, now: float) -> Snapshot:
        self._seen(now)
        if self._connected:
            left = max(0, math.ceil(self._window_s - (now - self._observed_since)))
        else:
            left = math.ceil(self._window_s)

        level = self.level
        if level is Level.ALARM:
            display = "alarm"
        elif level is Level.ATTENTION:
            display = "attention"
        elif self._qth is None or not self._connected:
            display = "unavailable"
        elif left:
            display = "observing"
        else:
            display = "clear"

        last = self.last_strike(now, self._attention_km)
        return Snapshot(
            level=level,
            display=display,
            source_ok=self._connected,
            observing_left_s=left,
            last_distance_km=None if last is None else last.distance_km,
            last_bearing_deg=None if last is None else last.bearing_deg,
            last_age_s=None if last is None else last.age_s,
        )

    def last_strike(
        self, now: float, within_km: float, qth: tuple[float, float] | None = None
    ) -> LastStrike | None:
        """Fulmine più recente entro la distanza data dal QTH, o da un altro punto."""
        own = qth is None or qth == self._qth
        origin = self._qth if own else qth
        if origin is None:
            return None
        recent = (s for s in self._all() if s[0] >= now - self._window_s)
        if own:
            near = (s for s in recent if s[4] is not None and s[4] <= within_km)
        else:
            near = (s for s in recent if _within(origin, s, within_km))
        last = max(near, default=None)
        if last is None:
            return None
        at, _, lat, lon, _ = last
        return LastStrike(
            distance_km=distance_km(*origin, lat, lon),
            bearing_deg=bearing_deg(*origin, lat, lon),
            age_s=max(0.0, now - at),
        )

    def count(self, now: float) -> int:
        """Fulmini entro la soglia di attenzione nella finestra mostrata, 30 minuti."""
        return sum(
            1
            for at, *_, km in self._near
            if at >= now - self._shown_s and km <= self._attention_km
        )

    def trend(self, now: float) -> str | None:
        """Come si muove il temporale: "closer", "away", "steady"; None se non si può dire.

        Solo un'indicazione: soglie e cessato allarme non ne dipendono. Gli intervalli
        partono dal fulmine più nuovo, perché la fonte li consegna in ritardo.
        """
        last = max((at for at, *_ in self._near), default=None)
        if last is None or now - last > 2 * TREND_BLOCK_S:
            return None
        blocks: tuple[list[float], list[float]] = ([], [])
        for at, *_, km in self._near:
            block = int((last - at) // TREND_BLOCK_S)
            if block < len(blocks):
                blocks[block].append(km)
        if min(map(len, blocks)) < TREND_STRIKES:
            return None
        # Più fulmini vicini, non uno solo: un lampo isolato non fa una tendenza.
        recent, before = (sum(heapq.nsmallest(TREND_STRIKES, block)) for block in blocks)
        change = (recent - before) / TREND_STRIKES
        if abs(change) < TREND_KM:
            return "steady"
        return "closer" if change < 0 else "away"

    def recent_strikes(
        self, now: float, limit: int, near: tuple[float, float] | None = None
    ) -> list[Strike]:
        """I fulmini della finestra, dal più nuovo; l'età è quella attuale.

        Con `near` vengono prima quelli vicini a quel punto, poi gli altri: un
        temporale lontano non deve toglierli dalla mappa.
        """
        if near is None:
            groups = [self._all()]
        elif near == self._qth:
            groups = [self._near, self._far]
        else:
            groups = [[], []]
            radius = self._near_km()
            for entry in self._all():
                groups[0 if _within(near, entry, radius) else 1].append(entry)
        oldest = now - self._shown_s
        chosen = []
        for group in groups:
            recent = (s for s in group if s[0] > oldest)
            chosen += heapq.nlargest(limit - len(chosen), recent)
        return [Strike(lat, lon, max(0.0, now - at)) for at, _, lat, lon, _ in chosen]

    def _all(self) -> Iterator[_Entry]:
        return itertools.chain(self._near, self._far)

    def _near_km(self) -> float:
        return max(NEAR_KM, self._attention_km)

    def _is_near(self, distance: float | None) -> bool:
        return distance is not None and distance <= self._near_km()

    def _seen(self, now: float) -> None:
        """Una fonte mai collegata è assente dal primo istante ricevuto."""
        if not self._connected and self._down_since is None:
            self._down_since = now

    def _distance(self, lat: float, lon: float) -> float | None:
        return None if self._qth is None else distance_km(*self._qth, lat, lon)

    def _trigger(self, distance: float | None, at: float) -> None:
        if distance is None:
            return
        # La soglia di allarme vale anche per l'attenzione.
        if distance <= self._alarm_km:
            self._alarm_at = _latest(self._alarm_at, at)
            self._attention_at = _latest(self._attention_at, at)
        elif distance <= self._attention_km:
            self._attention_at = _latest(self._attention_at, at)

    def _expired(self, at: float | None, now: float) -> bool:
        return at is not None and now - at >= self._window_s

    def _prune(self, now: float) -> None:
        for heap in (self._near, self._far):
            while heap and heap[0][0] < now - self._window_s:
                heapq.heappop(heap)


def _within(origin: tuple[float, float], entry: _Entry, km: float) -> bool:
    """Vero se il fulmine è entro la distanza data da un punto qualsiasi."""
    _, _, lat, lon, _ = entry
    # Il confronto sulla latitudine evita quasi tutti i calcoli completi.
    return abs(lat - origin[0]) <= km / 111 + 0.01 and distance_km(*origin, lat, lon) <= km


def _latest(current: float | None, at: float) -> float:
    """Un fulmine arrivato in ritardo non riporta indietro l'ultimo istante."""
    return at if current is None else max(current, at)
