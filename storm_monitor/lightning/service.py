"""Allarme fulmini: collega fonte, macchina a stati, suono, telefono e salvataggio.

Tutto avviene nel ciclo asyncio. Suono, invio e scrittura su disco procedono per
conto proprio: un loro guasto o ritardo non trattiene mai lo stato mostrato.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from datetime import time as day_time
from pathlib import Path

from storm_monitor.geo import destination
from storm_monitor.lightning.alarm import AlarmMachine, Event, LastStrike, Level, Strike
from storm_monitor.lightning.source import LightningSource
from storm_monitor.notify import (
    CLEARED_TEXT,
    LOST_TEXT,
    STILL_ACTIVE_TEXT,
    TEST_TEXT,
    TelegramNotifier,
    alarm_text,
    attention_text,
    drill_text,
)
from storm_monitor.settings import Settings, SettingsStore, is_night, write_atomic
from storm_monitor.sound import AlarmSchedule, SoundName, SoundPlayer

TICK_S = 1
MAP_STRIKES = 500
SAVE_RETRY_S = 30
# Alla chiusura non si aspetta oltre un disco che non risponde.
SAVE_TIMEOUT_S = 5
DRILL_S = 30
DRILL_KM = 10
DRILL_BEARING = 315
FIRST_RESTART_DELAY_S = 1
MAX_RESTART_DELAY_S = 300

_log = logging.getLogger(__name__)


class DrillRefused(Exception):
    """La prova non può partire; il testo dice perché."""


class NotificationRefused(Exception):
    """Il messaggio di prova non può partire; il testo dice perché."""


def _new_id() -> str:
    return uuid.uuid4().hex


@dataclass
class _Alert:
    """Dal primo fulmine entro la soglia di attenzione fino al ritorno al sereno."""

    # Vero se il telefono ha ricevuto un avviso di attenzione o di allarme: solo allora
    # gli spetta il «cessato». Sopravvive ai riavvii.
    informed: bool = False


@dataclass
class _Alarm:
    """Un allarme in corso: quando suona e se è stato silenziato."""

    schedule: AlarmSchedule
    silenced: bool = False
    # Distingue un allarme dal successivo, per la pagina e per i messaggi.
    id: str = field(default_factory=_new_id)
    # Vero se il telefono ha ricevuto il messaggio di inizio; sopravvive ai riavvii.
    delivered: bool = False
    # Vero finché il messaggio di inizio è in coda o in corso di invio.
    announcing: bool = False
    # Vero se l'allarme viene da prima di un riavvio.
    restored: bool = False


@dataclass
class _Drill:
    machine: AlarmMachine
    until: float
    silenced: bool = False
    id: str = field(default_factory=_new_id)


@dataclass(frozen=True)
class _Message:
    text: str
    wanted: Callable[[], bool]
    alarm: _Alarm | None = None
    alert: _Alert | None = None
    done: Callable[[bool], Awaitable[None]] | None = None


class AlarmService:
    def __init__(
        self,
        settings: SettingsStore,
        source: LightningSource,
        sound: SoundPlayer,
        notifier: TelegramNotifier,
        state_path: Path,
        *,
        clock: Callable[[], float] = time.monotonic,
        local_time: Callable[[], day_time] = lambda: datetime.now().time(),
        on_change: Callable[[], None] = lambda: None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = settings
        self._source = source
        self._sound = sound
        self._notifier = notifier
        self._path = state_path
        self._clock = clock
        self._local_time = local_time
        self._on_change = on_change
        self._sleep = sleep

        now = clock()
        current = settings.current
        self._machine = AlarmMachine(current.attention_km, current.alarm_km, delay_s=source.delay_s)
        self._configured: tuple | None = None
        self._alert: _Alert | None = None
        self._alarm: _Alarm | None = None
        self._drill: _Drill | None = None

        self._source_ok = False
        self._outage = 0
        # Cambia a ogni evento vero: prove e messaggi di prova in attesa decadono.
        self._real_events = 0
        self._outbox: asyncio.Queue[_Message] = asyncio.Queue()
        self._test_pending = False
        self._notifying = current.notifications

        self._strikes_changed = False
        self._published: tuple = ()
        self._unsaved: str | None = None
        self._saving: asyncio.Task | None = None
        self._save_at = now

        self._sync_settings(now)
        self._restore(now)
        self._recorded = self._record()

    # --- Avvio ----------------------------------------------------------------

    async def run(self) -> None:
        """Tiene in funzione l'allarme finché il task non viene annullato."""
        try:
            await asyncio.gather(self._run_ticks(), self._run_source(), self._run_outbox())
        finally:
            await self._sound.close()
            if self._saving is not None:
                await asyncio.wait({self._saving}, timeout=SAVE_TIMEOUT_S)

    async def _run_ticks(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as error:  # noqa: BLE001
                # Un errore non deve fermare la sorveglianza: si riprova al prossimo secondo.
                _log.error("Errore nel controllo dell'allarme (%s)", type(error).__name__)
            await self._sleep(TICK_S)

    async def _run_source(self) -> None:
        """Riavvia la fonte ogni volta che termina, con attesa crescente."""
        delay = FIRST_RESTART_DELAY_S
        while True:
            started = self._clock()
            # Un task a parte: anche un annullamento interno alla fonte è solo un guasto.
            task = asyncio.create_task(self._run_once())
            try:
                await asyncio.wait({task})
            finally:
                task.cancel()
            error = None if task.cancelled() else task.exception()
            _log.warning(
                "Fonte dei fulmini terminata (%s)", type(error).__name__ if error else "fine"
            )
            self._on_status(False)
            if self._clock() - started >= MAX_RESTART_DELAY_S:
                delay = FIRST_RESTART_DELAY_S
            await self._sleep(delay)
            delay = min(delay * 2, MAX_RESTART_DELAY_S)

    async def _run_once(self) -> None:
        await self._source.run(self._on_strike, self._on_status)

    # --- Fonte e tempo --------------------------------------------------------

    def _on_strike(self, strike: Strike) -> None:
        now = self._clock()
        self._sync_settings(now)
        self._strikes_changed = True
        self._handle(self._machine.on_strike(strike, now), now)

    def _on_status(self, ok: bool) -> None:
        self._machine.set_source(ok, self._clock())
        if ok and not self._source_ok:
            self._outage += 1
        self._source_ok = ok

    def tick(self) -> None:
        """Fa avanzare tempo, suono e prova; pubblica al più una volta al secondo."""
        now = self._clock()
        self._sync_settings(now)
        self._handle(self._machine.tick(now), now)
        if self._drill is not None and now >= self._drill.until:
            # Un allarme vero avrebbe già chiuso la prova: il suono in coda è il suo.
            self._drill = None
            self._sound.stop("alarm")
        self._sync_notifications(now)
        self._sound_alarm(now)
        if self._unsaved is not None and now >= self._save_at:
            self._save()

        visible = self._visible(now)
        if self._strikes_changed or visible != self._published:
            self._strikes_changed = False
            self._published = visible
            self._on_change()

    def settings_changed(self) -> None:
        """Applica subito le nuove impostazioni, senza aspettare il prossimo secondo."""
        self.tick()

    def _sync_settings(self, now: float) -> None:
        current = self._store.current
        wanted = (_qth(current), current.attention_km, current.alarm_km)
        if wanted != self._configured:
            self._machine.configure(*wanted, now)
            self._configured = wanted

    def _visible(self, now: float) -> tuple:
        """Ciò che, cambiando, va mostrato anche senza nuovi fulmini."""
        snapshot = self._machine.snapshot(now)
        return (
            snapshot.level,
            snapshot.display,
            snapshot.source_ok,
            self._source.covered_until,
            self._drill is not None,
            self._sound.error,
            self._sound_problem(),
            tuple(self._notifications().values()),
        )

    # --- Eventi ---------------------------------------------------------------

    def _handle(self, events: list[Event], now: float) -> None:
        if events:
            self._real_events += 1
            if self._drill is not None:
                self._drill = None
                self._sound.stop("alarm")
        for event in events:
            if event is Event.ATTENTION_STARTED:
                self._start_attention(now)
            elif event is Event.ATTENTION_CLEARED:
                self._clear_alert()
            elif event is Event.ALARM_STARTED:
                self._start_alarm(now)
            elif event is Event.ALARM_CLEARED:
                # Resta l'attenzione: dire «cessato» farebbe ricollegare le antenne troppo presto.
                self._alarm = None
                self._sound.stop("alarm")
            elif event is Event.DATA_LOST:
                self._play("data_lost")
                outage = self._outage
                self._send(LOST_TEXT, lambda outage=outage: self._outage == outage)
        self._save_if_changed()
        if events:
            self._on_change()

    def _start_attention(self, now: float) -> None:
        self._alert = alert = _Alert()
        self._play("attention")
        last = self._last_strike(now, Level.ATTENTION, _qth(self._store.current))
        text = attention_text(
            last.distance_km if last else None, last.bearing_deg if last else None
        )
        # Superata da un allarme, l'attenzione direbbe il contrario: di andare alle antenne.
        self._send(text, lambda: self._alert is alert and self._alarm is None)

    def _start_alarm(self, now: float) -> None:
        if self._alert is None:
            self._alert = _Alert()
        self._sound.stop("attention")
        self._alarm = alarm = _Alarm(AlarmSchedule(now))
        self._sound_alarm(now)
        self._announce(alarm, now)

    def _clear_alert(self) -> None:
        alert, self._alert = self._alert, None
        # «Cessato» segue solo un avviso arrivato sul telefono, e mai durante un'allerta nuova.
        self._send(
            CLEARED_TEXT, lambda: alert is not None and alert.informed and self._alert is None
        )

    def _sound_alarm(self, now: float) -> None:
        # Il turno si consuma anche in silenzio: dopo «Silenzia» non resta nulla in sospeso.
        if self._alarm is not None and self._alarm.schedule.due(now) and not self._alarm.silenced:
            self._play("alarm")

    def _play(self, name: SoundName) -> None:
        if self._night_mute():
            return
        try:
            self._sound.play(name, self._store.current.volume)
        except Exception as error:  # noqa: BLE001
            _log.error("Suono non avviato (%s)", type(error).__name__)

    def _night_mute(self) -> bool:
        settings = self._store.current
        return not settings.night_sound and is_night(settings, self._local_time())

    def _sound_problem(self) -> str | None:
        """Perché l'allarme o la prova in corso non suona; None se suona o è silenziato."""
        target = self._drill or self._alarm
        if target is None or target.silenced:
            return None
        if self._sound.error:
            return "unavailable"
        return "off" if self._store.current.volume == 0 or self._night_mute() else None

    # --- Comandi --------------------------------------------------------------

    def silence(self, alarm_id: str | None = None) -> bool:
        """Ferma il suono dell'allarme, o della prova, fino al suo termine.

        Con `alarm_id` vale solo per quell'allarme: un tocco arrivato in ritardo
        non silenzia quello che nel frattempo lo ha sostituito.
        """
        target = self._drill or self._alarm
        if target is None or alarm_id not in (None, target.id):
            return False
        target.silenced = True
        self._sound.stop("alarm")
        self._save_if_changed()
        self._on_change()
        return True

    async def test(self) -> None:
        """Simula per 30 secondi un fulmine vicino, senza toccare lo stato reale."""
        self.tick()
        now = self._clock()
        settings = self._store.current
        qth = _qth(settings)
        if self._machine.level is not Level.NONE:
            raise DrillRefused("Prova non possibile: attenzione o allarme in corso")
        if qth is None:
            raise DrillRefused("Prova non possibile: posizione non impostata")
        if self._drill is not None:
            raise DrillRefused("Prova già in corso")

        machine = AlarmMachine(settings.attention_km, settings.alarm_km)
        machine.configure(qth, settings.attention_km, settings.alarm_km, now)
        km = DRILL_KM if settings.alarm_km > DRILL_KM else settings.alarm_km * 0.8
        machine.on_strike(Strike(*destination(*qth, DRILL_BEARING, km)), now)
        self._drill = drill = _Drill(machine, now + DRILL_S)
        self._play("alarm")
        snapshot = machine.snapshot(now)
        self._send(
            drill_text(snapshot.last_distance_km, snapshot.last_bearing_deg),
            self._until_real_event(),
        )
        _log.info("Prova dell'allarme avviata (%s)", drill.id)
        self._on_change()

    def test_notification(self) -> None:
        """Mette in coda un messaggio di prova; l'esito compare nello stato."""
        if not self._store.current.notifications:
            raise NotificationRefused("Prima accendi le notifiche")
        if self._test_pending:
            raise NotificationRefused("Messaggio di prova già in corso di invio")
        self._test_pending = True
        self._send(TEST_TEXT, self._until_real_event())

    # --- Telefono -------------------------------------------------------------

    def send_notice(self, text: str, done: Callable[[bool], Awaitable[None]]) -> bool:
        """Mette in coda un avviso meno urgente dei fulmini; `done` ne riceve l'esito.

        Un evento vero lo fa decadere. Rende False se le notifiche sono spente.
        """
        if not (self._store.current.notifications and self._notifier.configured):
            return False
        self._outbox.put_nowait(_Message(text, self._until_real_event(), done=done))
        return True

    def _until_real_event(self) -> Callable[[], bool]:
        """Una prova non deve mai trattenere in coda un avviso vero."""
        events = self._real_events
        return lambda: self._real_events == events

    def _announce(self, alarm: _Alarm, now: float) -> None:
        """Avvisa il telefono dell'allarme, con l'ultima distanza se è nota."""
        last = self._last_strike(now, Level.ALARM, _qth(self._store.current))
        if last is not None:
            text = alarm_text(last.distance_km, last.bearing_deg)
        else:
            text = STILL_ACTIVE_TEXT if alarm.restored else alarm_text(None, None)
        self._send(text, lambda: self._alarm is alarm, alarm)

    def _sync_notifications(self, now: float) -> None:
        """Alla riaccensione delle notifiche avvisa di un allarme non ancora arrivato."""
        on = self._store.current.notifications
        turned_on, self._notifying = on and not self._notifying, on
        alarm = self._alarm
        if turned_on and alarm is not None and not (alarm.delivered or alarm.announcing):
            self._announce(alarm, now)

    def _send(self, text: str, wanted: Callable[[], bool], alarm: _Alarm | None = None) -> None:
        if self._store.current.notifications:
            if alarm is not None:
                alarm.announcing = True
            self._outbox.put_nowait(_Message(text, wanted, alarm, self._alert))

    async def _run_outbox(self) -> None:
        """Invia i messaggi nell'ordine; quelli superati si scartano."""
        while True:
            message = await self._outbox.get()

            def wanted(message: _Message = message) -> bool:
                return self._store.current.notifications and message.wanted()

            try:
                delivered = wanted() and await self._notifier.send(message.text, wanted)
            except Exception as error:  # noqa: BLE001
                # Solo il tipo: il testo potrebbe contenere il token.
                _log.error("Errore nell'invio della notifica (%s)", type(error).__name__)
                delivered = False
            if message.alarm is not None:
                message.alarm.announcing = False
                message.alarm.delivered |= delivered
            if message.alert is not None:
                message.alert.informed |= delivered
            if message.done is not None:
                try:
                    await message.done(delivered)
                except Exception as error:  # noqa: BLE001
                    _log.error("Esito dell'avviso non registrato (%s)", type(error).__name__)
            self._save_if_changed()
            if message.text == TEST_TEXT:
                self._test_pending = False

    def _notifications(self) -> dict:
        return {
            "configured": self._notifier.configured,
            "sending": self._notifier.sending,
            "last_error": self._notifier.last_error,
            "last_sent_at": self._notifier.last_sent_at,
        }

    # --- Salvataggio ----------------------------------------------------------

    def _record(self) -> str:
        alarm = self._alarm
        return json.dumps(
            {
                "level": int(self._machine.level),
                "silenced": alarm is not None and alarm.silenced,
                "delivered": alarm is not None and alarm.delivered,
                "informed": self._alert is not None and self._alert.informed,
            }
        )

    def _save_if_changed(self) -> None:
        record = self._record()
        if record != self._recorded:
            self._recorded = self._unsaved = record
            self._save()

    def _save(self) -> None:
        if self._saving is None or self._saving.done():
            self._saving = asyncio.create_task(self._write())

    async def _write(self) -> None:
        """Scrive l'ultimo stato; se fallisce ci riprova il tick più tardi."""
        while self._unsaved is not None:
            record, self._unsaved = self._unsaved, None
            try:
                await asyncio.to_thread(write_atomic, self._path, record)
            except Exception as error:  # noqa: BLE001
                _log.error("Stato dell'allarme non salvato (%s)", type(error).__name__)
                self._save_at = self._clock() + SAVE_RETRY_S
                if self._unsaved is None:
                    self._unsaved = record
                return

    def _restore(self, now: float) -> None:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            level, silenced = data["level"], data["silenced"]
            if type(level) is not int or type(silenced) is not bool:
                raise ValueError
            level = Level(level)
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
            _log.warning("Stato dell'allarme illeggibile (%s)", type(error).__name__)
            return
        self._machine.restore(level, now)
        # I file delle versioni precedenti non dicono se i messaggi erano arrivati.
        delivered = data.get("delivered") is True
        if level is not Level.NONE:
            self._alert = _Alert(informed=delivered or data.get("informed") is True)
        if level is Level.ALARM:
            self._alarm = alarm = _Alarm(
                AlarmSchedule(now), silenced, delivered=delivered, restored=True
            )
            if not delivered:
                self._announce(alarm, now)

    # --- Stato per la pagina --------------------------------------------------

    def _last_strike(
        self, now: float, level: Level, qth: tuple[float, float] | None
    ) -> LastStrike | None:
        """Ultimo fulmine che riguarda il livello attuale."""
        settings = self._store.current
        last = None
        if level is Level.ALARM:
            last = self._machine.last_strike(now, settings.alarm_km, qth)
        return last or self._machine.last_strike(now, settings.attention_km, qth)

    def state(self, *, precise: bool = True) -> dict:
        """Stato per la pagina.

        Senza `precise` distanza e direzione, e la scelta del fulmine, partono dalla
        posizione arrotondata: con quelle esatte si potrebbe ricavare il QTH.
        """
        now = self._clock()
        snapshot = self._machine.snapshot(now)
        qth = _qth(self._store.current)
        if qth is not None and not precise:
            qth = approximate(qth)
        alarm = self._alarm
        # Uno in più del massimo dice se l'elenco è tagliato.
        strikes = self._machine.recent_strikes(now, MAP_STRIKES + 1, near=qth)
        return {
            "display": snapshot.display,
            "level": snapshot.level,
            "source_ok": snapshot.source_ok,
            "observing_left_s": snapshot.observing_left_s,
            "data_until": self._data_until(),
            "trend": self._machine.trend(now) if snapshot.level else None,
            "count": self._machine.count(now),
            **_last_fields(self._last_strike(now, snapshot.level, qth)),
            "id": alarm.id if alarm else None,
            "silenced": alarm is not None and alarm.silenced,
            "drill": self._drill is not None,
            "drill_alarm": self._drill_state(now),
            "strikes": [
                {"lat": round(s.lat, 3), "lon": round(s.lon, 3), "age": int(s.age_s)}
                for s in strikes[:MAP_STRIKES]
            ],
            "strikes_cut": len(strikes) > MAP_STRIKES,
            "sound": {"error": self._sound.error, "problem": self._sound_problem()},
            "notifications": self._notifications(),
        }

    def _data_until(self) -> str | None:
        """Fine dell'ultimo dato completo; senza fonte non c'è un'ora da mostrare."""
        until = self._source.covered_until if self._source_ok else None
        return until and until.isoformat()

    def _drill_state(self, now: float) -> dict | None:
        """Dati della prova: distanza e direzione sono fisse, non rivelano la posizione."""
        if self._drill is None:
            return None
        last = self._drill.machine.last_strike(now, self._store.current.attention_km)
        return {"id": self._drill.id, "silenced": self._drill.silenced, **_last_fields(last)}


def approximate(qth: tuple[float, float]) -> tuple[float, float]:
    """Posizione mostrata in LAN, arrotondata a un decimo di grado."""
    return round(qth[0], 1), round(qth[1], 1)


def _qth(settings: Settings) -> tuple[float, float] | None:
    if settings.qth_lat is None or settings.qth_lon is None:
        return None
    return settings.qth_lat, settings.qth_lon


def _last_fields(last: LastStrike | None) -> dict:
    return {
        "last_distance_km": round(last.distance_km, 3) if last else None,
        "last_bearing_deg": round(last.bearing_deg, 1) if last else None,
        "last_age_s": int(last.age_s) if last else None,
    }
