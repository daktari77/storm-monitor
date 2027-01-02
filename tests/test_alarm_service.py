"""Test del servizio di allarme: orologio, suono, telefono e fonte sono finti."""

import asyncio
import json
import logging
import threading
from datetime import UTC, datetime
from datetime import time as local_time
from pathlib import Path

import pytest

from storm_monitor.geo import destination, distance_km
from storm_monitor.lightning import service as service_module
from storm_monitor.lightning.alarm import Level, Strike
from storm_monitor.lightning.service import AlarmService, DrillRefused, approximate
from storm_monitor.notify import CLEARED_TEXT, LOST_TEXT
from storm_monitor.settings import SettingsStore

ATTENTION = (
    "ATTENZIONE: fulmine a 40 km, direzione NO. "
    "Stacca ora le antenne, se il temporale è ancora lontano."
)
QTH = (41.8958, 12.4583)
NEAR, MID, FAR = (destination(*QTH, 315, km) for km in (12.4, 40, 200))


class FakeSource:
    delay_s = 0
    covered_until = None

    async def run(self, on_strike, on_status):
        self.strike, self.status = on_strike, on_status
        await asyncio.Event().wait()


class FakeSound:
    def __init__(self):
        self.error = None
        self.played = []
        self.stopped = []

    def play(self, name, volume):
        self.played.append((name, volume))

    def stop(self, name):
        self.stopped.append(name)

    async def close(self):
        pass


class FakeNotifier:
    """Consegna subito, oppure tiene in sospeso finché `blocked` è vero."""

    def __init__(self):
        self.configured = True
        self.sending = False
        self.last_error = None
        self.last_sent_at = None
        self.blocked = False
        self.sent = []

    async def send(self, text, wanted=lambda: True):
        while self.blocked:
            if not wanted():
                return False
            await asyncio.sleep(0)
        if not wanted():
            return False
        self.sent.append(text)
        return True


class Rig:
    """Servizio con tempo comandato dal test: `advance` esegue un tick al secondo."""

    def __init__(self, folder: Path, **settings):
        self.now = 1000.0
        self.time = local_time(12, 0)
        self.changes = 0
        self.source, self.sound, self.notifier = FakeSource(), FakeSound(), FakeNotifier()
        self.path = folder / "alarm.json"
        self.store = SettingsStore(folder / "settings.json")
        values = {"qth_lat": QTH[0], "qth_lon": QTH[1], "notifications": True, **settings}
        self.store.update(values)
        self.service = AlarmService(
            self.store,
            self.source,
            self.sound,
            self.notifier,
            self.path,
            clock=lambda: self.now,
            local_time=lambda: self.time,
            on_change=self._changed,
        )

    def _changed(self):
        self.changes += 1

    @property
    def state(self):
        return self.service.state()

    async def advance(self, seconds):
        for _ in range(seconds):
            self.now += 1
            self.service.tick()
        await self.settle()

    async def settle(self):
        for _ in range(20):
            await asyncio.sleep(0)

    async def strike(self, where, age_s=0.0):
        self.source.strike(Strike(*where, age_s))
        await self.settle()

    async def saved(self, **expected):
        async with asyncio.timeout(3):
            while not self.path.exists() or json.loads(self.path.read_text()) != expected:
                await asyncio.sleep(0.005)


@pytest.fixture
async def start(tmp_path, monkeypatch):
    """Avvia servizi col solo tick manuale e li ferma alla fine."""
    monkeypatch.setattr(service_module, "TICK_S", 10_000)
    tasks = []

    async def build(online=True, **settings):
        rig = Rig(tmp_path, **settings)
        rig.task = asyncio.create_task(rig.service.run())
        tasks.append(rig.task)
        await rig.settle()
        if online:
            rig.source.status(True)
        return rig

    yield build
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def alarms(rig):
    return [name for name, _ in rig.sound.played if name == "alarm"]


# --- Allarme e suono ----------------------------------------------------------


async def test_alarm_on_screen_sound_and_phone(start):
    rig = await start(volume=70)
    changes = rig.changes
    await rig.strike(NEAR)
    assert rig.changes > changes  # subito, senza aspettare il tick
    state = rig.state
    assert (state["display"], state["level"]) == ("alarm", Level.ALARM)
    assert state["last_distance_km"] == pytest.approx(12.4, abs=0.01)
    assert state["last_bearing_deg"] == pytest.approx(315, abs=1)
    assert rig.sound.played == [("alarm", 70)]
    assert rig.notifier.sent == [
        "⚡ ALLARME: fulmine a 12 km, direzione NO. Non toccare antenne e cavi."
    ]


async def test_alarm_repeats_then_stops_after_ten_minutes(start):
    rig = await start()
    await rig.strike(NEAR)
    await rig.advance(479)
    assert len(alarms(rig)) == 4
    await rig.advance(1000)
    assert len(alarms(rig)) == 5


async def test_silence_lasts_until_cleared(start):
    rig = await start()
    await rig.strike(NEAR)
    rig.service.silence()
    assert rig.state["silenced"] and "alarm" in rig.sound.stopped
    await rig.advance(130)
    await rig.strike(NEAR)
    await rig.advance(130)
    assert len(alarms(rig)) == 1
    assert rig.state["level"] == Level.ALARM
    await rig.advance(1800)
    assert rig.state["level"] == Level.NONE and not rig.state["silenced"]
    await rig.strike(NEAR)
    assert len(alarms(rig)) == 2


async def test_silence_without_alarm_or_for_another_alarm_does_nothing(start):
    rig = await start()
    assert not rig.service.silence()
    await rig.strike(NEAR)
    assert not rig.state["silenced"]
    # Il tocco era per un allarme che nel frattempo è stato sostituito.
    assert not rig.service.silence("un-altro")
    assert not rig.state["silenced"]
    assert rig.service.silence(rig.state["id"])
    assert rig.state["silenced"]


async def test_clear_stops_the_sound(start):
    rig = await start()
    await rig.strike(NEAR)
    rig.sound.stopped.clear()
    await rig.advance(1800)
    assert rig.sound.stopped == ["alarm"]


async def test_attention_sounds_once_and_warns_the_phone(start):
    rig = await start(volume=70)
    await rig.strike(MID)
    await rig.strike(MID)
    await rig.advance(200)
    assert rig.state["display"] == "attention"
    assert rig.sound.played == [("attention", 70)]
    assert rig.notifier.sent == [ATTENTION]


async def test_attention_respects_the_night_choice(start):
    rig = await start(night_sound=False)
    rig.time = local_time(2, 0)
    await rig.strike(MID)
    assert rig.sound.played == [] and rig.notifier.sent == [ATTENTION]


async def test_end_of_attention_is_announced(start):
    rig = await start()
    await rig.strike(MID)
    await rig.advance(1900)
    assert rig.state["display"] == "clear"
    assert rig.notifier.sent == [ATTENTION, CLEARED_TEXT]


async def test_alarm_falling_to_attention_is_not_cleared_yet(start):
    rig = await start()
    await rig.strike(NEAR)
    await rig.advance(600)
    await rig.strike(MID)
    await rig.advance(1300)
    assert rig.state["display"] == "attention"
    assert len(rig.notifier.sent) == 1 and CLEARED_TEXT not in rig.notifier.sent
    assert "attention" not in [name for name, _ in rig.sound.played]
    await rig.advance(600)
    assert rig.state["display"] == "clear" and rig.notifier.sent[1:] == [CLEARED_TEXT]


async def test_pending_attention_message_is_dropped_by_an_alarm(start):
    """Con l'allarme in corso non deve arrivare l'invito ad andare alle antenne."""
    rig = await start()
    rig.notifier.blocked = True
    await rig.strike(MID)
    await rig.strike(NEAR)
    rig.notifier.blocked = False
    await rig.settle()
    assert len(rig.notifier.sent) == 1 and "ALLARME" in rig.notifier.sent[0]


async def test_restored_attention_is_silent_and_then_cleared(start, tmp_path):
    record = {"level": 1, "silenced": False, "delivered": False, "informed": True}
    (tmp_path / "alarm.json").write_text(json.dumps(record))
    rig = await start()
    await rig.advance(10)
    assert rig.sound.played == [] and rig.notifier.sent == []
    await rig.advance(1900)
    assert rig.notifier.sent == [CLEARED_TEXT]


async def test_night_sound_off(start):
    rig = await start(night_sound=False)
    rig.time = local_time(2, 0)
    await rig.strike(NEAR)
    rig.source.status(False)
    await rig.advance(130)
    assert rig.sound.played == []
    assert rig.state["display"] == "alarm"
    assert len(rig.notifier.sent) == 2
    rig.time = local_time(8, 0)
    await rig.advance(120)
    assert len(alarms(rig)) == 1  # finita la notte la ripetizione riprende


async def test_player_failure_does_not_stop_service(start):
    rig = await start()

    def broken(name, volume):
        raise RuntimeError

    rig.sound.play = broken
    rig.sound.error = "aplay non trovato"
    await rig.strike(NEAR)
    await rig.advance(1)
    assert rig.state["sound"] == {"error": "aplay non trovato", "problem": "unavailable"}
    assert rig.state["display"] == "alarm"
    assert len(rig.notifier.sent) == 1
    rig.source.status(False)
    await rig.advance(61)
    assert rig.notifier.sent[-1] == LOST_TEXT


async def test_banner_shows_the_strike_that_supports_the_alarm(start):
    rig = await start()
    await rig.strike(MID)
    await rig.strike(NEAR, age_s=30)
    assert rig.state["last_distance_km"] == pytest.approx(12.4, abs=0.01)
    assert "12 km" in rig.notifier.sent[-1]


async def test_reason_for_a_mute_alarm(start):
    rig = await start(volume=0)
    assert rig.state["sound"]["problem"] is None  # senza allarme non c'è nulla da dire
    await rig.strike(NEAR)
    assert rig.state["sound"]["problem"] == "off"
    rig.store.update({"volume": 50})
    changes = rig.changes
    await rig.advance(1)
    assert rig.state["sound"]["problem"] is None and rig.changes > changes
    rig.sound.error = "aplay bloccato"
    assert rig.state["sound"]["problem"] == "unavailable"
    rig.service.silence()
    assert rig.state["sound"]["problem"] is None  # muto perché silenziato


async def test_reason_for_a_mute_alarm_follows_the_night(start):
    rig = await start(night_sound=False)
    await rig.strike(NEAR)
    assert rig.state["sound"]["problem"] is None
    changes = rig.changes
    rig.time = local_time(23, 0)
    await rig.advance(1)
    assert rig.state["sound"]["problem"] == "off" and rig.changes > changes


async def test_mute_drill_says_so(start):
    rig = await start(volume=0)
    await rig.service.test()
    assert rig.state["sound"]["problem"] == "off"


# --- Dati persi ---------------------------------------------------------------


async def test_data_lost_sounds_once_even_if_silenced(start):
    rig = await start()
    await rig.strike(NEAR)
    rig.service.silence()
    rig.source.status(False)
    await rig.advance(59)
    assert len(rig.sound.played) == 1
    await rig.advance(300)
    assert rig.sound.played[1:] == [("data_lost", 80)]
    assert rig.notifier.sent[1:] == [LOST_TEXT]
    state = rig.state
    assert state["display"] == "alarm" and not state["source_ok"]


async def test_pending_data_lost_message_is_dropped_when_source_is_back(start):
    rig = await start()
    await rig.strike(NEAR)
    rig.notifier.blocked = True
    rig.source.status(False)
    await rig.advance(61)
    rig.source.status(True)
    rig.source.status(False)  # una nuova interruzione non riabilita il vecchio messaggio
    await rig.settle()
    rig.notifier.blocked = False
    await rig.settle()
    assert LOST_TEXT not in rig.notifier.sent


# --- Riavvio ------------------------------------------------------------------


async def stop(rig):
    rig.task.cancel()
    await asyncio.gather(rig.task, return_exceptions=True)


async def test_level_survives_restart(start):
    rig = await start()
    await rig.strike(NEAR)
    await stop(rig)  # il salvataggio in corso viene completato
    assert json.loads(rig.path.read_text()) == {
        "level": 2,
        "silenced": False,
        "delivered": True,
        "informed": True,
    }
    again = await start(online=False)
    assert again.state["level"] == Level.ALARM
    await again.advance(1)
    assert alarms(again) == ["alarm"]
    assert again.notifier.sent == []
    again.source.status(True)
    await again.advance(1800)
    assert again.state["display"] == "clear"
    assert again.notifier.sent == [CLEARED_TEXT]


STILL_ACTIVE = (
    "⚡ ALLARME ancora attivo dopo un riavvio. Non toccare antenne e cavi."
)


async def test_undelivered_alarm_is_sent_after_restart(start):
    rig = await start()
    rig.notifier.blocked = True
    await rig.strike(NEAR)
    await stop(rig)
    assert json.loads(rig.path.read_text())["delivered"] is False
    again = await start()
    assert again.notifier.sent == [STILL_ACTIVE]
    await again.saved(level=2, silenced=False, delivered=True, informed=True)
    await stop(again)
    third = await start()
    assert third.notifier.sent == []
    await third.advance(1800)
    assert third.notifier.sent == [CLEARED_TEXT]


@pytest.mark.parametrize("extra", [{}, {"delivered": None}])
async def test_state_file_without_delivery_is_treated_as_not_delivered(
    start, tmp_path, caplog, extra
):
    data = {"level": 2, "silenced": True, **extra}
    (tmp_path / "alarm.json").write_text(json.dumps(data))
    rig = await start()
    assert not caplog.records
    assert rig.state["display"] == "alarm" and rig.state["silenced"]
    assert rig.notifier.sent == [STILL_ACTIVE]


async def test_undelivered_restored_alarm_is_dropped_when_cleared(start, tmp_path, monkeypatch):
    (tmp_path / "alarm.json").write_text('{"level": 2, "silenced": false, "delivered": false}')
    waiting = []
    real_send = FakeNotifier.send

    async def held(self, text, wanted):
        waiting.append(text)
        self.blocked = len(waiting) == 1
        return await real_send(self, text, wanted)

    monkeypatch.setattr(FakeNotifier, "send", held)
    rig = await start()
    assert waiting == [STILL_ACTIVE]
    await rig.advance(1800)
    rig.notifier.blocked = False
    await rig.settle()
    assert rig.state["display"] == "clear"
    assert rig.notifier.sent == []


async def test_restored_attention_sends_nothing(start, tmp_path):
    (tmp_path / "alarm.json").write_text('{"level": 1, "silenced": false}')
    rig = await start()
    assert rig.notifier.sent == []


async def test_drill_message_does_not_count_as_delivered(start):
    rig = await start(notifications=False)
    await rig.strike(NEAR)
    await rig.advance(1800)
    rig.store.update({"notifications": True})
    await rig.service.test()
    await rig.settle()
    assert len(rig.notifier.sent) == 1
    await rig.advance(31)
    await rig.saved(level=0, silenced=False, delivered=False, informed=False)


async def test_silence_survives_restart(start):
    rig = await start()
    await rig.strike(NEAR)
    rig.service.silence()
    await rig.saved(level=2, silenced=True, delivered=True, informed=True)
    await stop(rig)
    again = await start()
    await again.advance(300)
    assert again.state["silenced"] and alarms(again) == []


async def test_attention_survives_restart(start):
    rig = await start()
    await rig.strike(MID)
    await rig.saved(level=1, silenced=False, delivered=False, informed=True)
    await stop(rig)
    again = await start(online=False)
    assert again.state["display"] == "attention"


@pytest.mark.parametrize(
    "content",
    [
        "",
        "{",
        "[]",
        "null",
        '{"level": 7, "silenced": false}',
        '{"level": true, "silenced": false}',
        '{"level": 2}',
        '{"level": 2, "silenced": "no"}',
        "\udcff",
    ],
)
async def test_corrupt_state_file_starts(start, tmp_path, caplog, content):
    (tmp_path / "alarm.json").write_bytes(content.encode(errors="surrogateescape"))
    rig = await start(online=False)
    assert "illeggibile" in caplog.text
    assert rig.state["display"] == "unavailable"
    rig.source.status(True)
    for _ in range(17):
        await rig.advance(100)
        assert rig.state["display"] == "observing"


async def test_unreadable_state_file_starts(start, tmp_path, caplog):
    (tmp_path / "alarm.json").mkdir()
    rig = await start()
    assert "illeggibile" in caplog.text
    await rig.strike(NEAR)
    assert rig.state["display"] == "alarm"


async def test_first_start_has_no_warning(start, caplog):
    caplog.set_level(logging.WARNING)
    await start()
    assert not caplog.records


async def test_saved_only_when_level_silence_or_delivery_change(start, monkeypatch):
    writes = []
    monkeypatch.setattr(
        service_module, "write_atomic", lambda path, text: writes.append(json.loads(text))
    )

    async def written(count):
        async with asyncio.timeout(3):
            while len(writes) < count:
                await asyncio.sleep(0.005)

    rig = await start()
    rig.notifier.blocked = True
    for _ in range(5):
        await rig.strike(NEAR)
        await rig.advance(10)
    await written(1)
    rig.notifier.blocked = False
    await rig.settle()
    await written(2)
    rig.service.silence()
    rig.service.silence()
    await written(3)
    await rig.advance(1800)
    await asyncio.sleep(0.05)
    assert writes == [
        {"level": 2, "silenced": False, "delivered": False, "informed": False},
        {"level": 2, "silenced": False, "delivered": True, "informed": True},
        {"level": 2, "silenced": True, "delivered": True, "informed": True},
        {"level": 0, "silenced": False, "delivered": False, "informed": False},
    ]


async def test_full_disk_does_not_stop_the_alarm(start, monkeypatch, caplog):
    disk = {"full": True, "attempts": 0}
    real = service_module.write_atomic

    def write(path, text):
        disk["attempts"] += 1
        if disk["full"]:
            raise OSError(28, "No space left on device")
        real(path, text)

    monkeypatch.setattr(service_module, "write_atomic", write)
    rig = await start()
    await rig.strike(NEAR)
    async with asyncio.timeout(3):
        while "non salvato" not in caplog.text:
            await asyncio.sleep(0.005)
    await rig.advance(130)
    assert rig.state["display"] == "alarm" and len(alarms(rig)) == 2
    disk["full"] = False
    await rig.advance(service_module.SAVE_RETRY_S)
    await rig.saved(level=2, silenced=False, delivered=True, informed=True)


async def test_any_save_error_is_retried(start, monkeypatch, caplog):
    real, broken = service_module.write_atomic, True

    def write(path, text):
        if broken:
            raise RuntimeError("guasto imprevisto")
        real(path, text)

    monkeypatch.setattr(service_module, "write_atomic", write)
    rig = await start()
    await rig.strike(NEAR)
    async with asyncio.timeout(3):
        while "non salvato (RuntimeError)" not in caplog.text:
            await asyncio.sleep(0.005)
    broken = False
    await rig.advance(service_module.SAVE_RETRY_S)
    await rig.saved(level=2, silenced=False, delivered=True, informed=True)


async def test_shutdown_does_not_wait_forever_for_the_disk(start, monkeypatch):
    released, started = threading.Event(), threading.Event()

    def write(path, text):
        started.set()
        released.wait(10)

    monkeypatch.setattr(service_module, "write_atomic", write)
    monkeypatch.setattr(service_module, "SAVE_TIMEOUT_S", 0.05)
    rig = await start()
    await rig.strike(NEAR)
    try:
        await asyncio.to_thread(started.wait, 3)
        rig.task.cancel()
        done, _ = await asyncio.wait({rig.task}, timeout=2)
        assert done
    finally:
        released.set()


# --- Notifiche ----------------------------------------------------------------


async def test_cleared_message_follows_the_alarm(start):
    rig = await start()
    await rig.strike(NEAR)
    await rig.advance(1800)
    assert rig.notifier.sent[1:] == [CLEARED_TEXT]


async def test_expired_alarm_message_is_dropped(start):
    rig = await start()
    rig.notifier.blocked = True
    await rig.strike(NEAR)
    assert rig.state["display"] == "alarm" and alarms(rig)  # l'invio non trattiene nulla
    await rig.advance(1800)
    rig.notifier.blocked = False
    await rig.settle()
    assert rig.notifier.sent == []  # né l'allarme né il suo «cessato»


async def test_cleared_message_never_arrives_during_a_new_alarm(start):
    rig = await start()
    await rig.strike(NEAR)
    rig.notifier.blocked = True
    await rig.advance(1800)
    await rig.strike(NEAR)
    rig.notifier.blocked = False
    await rig.settle()
    assert CLEARED_TEXT not in rig.notifier.sent
    assert len(rig.notifier.sent) == 2


async def test_notifications_off(start):
    rig = await start(notifications=False)
    await rig.strike(NEAR)
    await rig.advance(1800)
    assert rig.notifier.sent == [] and alarms(rig)


async def test_turning_notifications_off_drops_pending_messages(start):
    rig = await start()
    rig.notifier.blocked = True
    await rig.strike(NEAR)
    rig.store.update({"notifications": False})
    rig.notifier.blocked = False
    await rig.settle()
    assert rig.notifier.sent == []


async def switch(rig, on):
    """Accende o spegne le notifiche come fa la pagina."""
    rig.store.update({"notifications": on})
    rig.service.settings_changed()
    await rig.settle()


async def test_turning_notifications_on_reports_the_alarm_in_progress(start):
    rig = await start(notifications=False)
    await rig.strike(NEAR)
    await rig.advance(60)
    await switch(rig, True)
    assert len(rig.notifier.sent) == 1 and "a 12 km, direzione NO" in rig.notifier.sent[0]
    await switch(rig, False)
    await switch(rig, True)
    assert len(rig.notifier.sent) == 1  # già arrivato: non si ripete
    await rig.advance(1800)
    assert rig.notifier.sent[1:] == [CLEARED_TEXT]


async def test_notifications_off_and_on_requeue_the_dropped_message_once(start):
    rig = await start()
    rig.notifier.blocked = True
    await rig.strike(NEAR)
    await switch(rig, False)
    await switch(rig, True)
    rig.store.update({"notifications": False})
    rig.service.settings_changed()
    rig.store.update({"notifications": True})  # più in fretta di quanto l'invio se ne accorga
    rig.service.settings_changed()
    rig.notifier.blocked = False
    await rig.settle()
    assert len(rig.notifier.sent) == 1 and "a 12 km" in rig.notifier.sent[0]


async def test_turning_notifications_on_after_a_restart(start, tmp_path):
    (tmp_path / "alarm.json").write_text('{"level": 2, "silenced": false, "delivered": false}')
    rig = await start(notifications=False)
    await switch(rig, True)
    assert rig.notifier.sent == [STILL_ACTIVE]


async def test_turning_notifications_on_without_an_alarm_sends_nothing(start):
    rig = await start(notifications=False)
    await rig.strike(MID)
    await switch(rig, True)
    assert rig.notifier.sent == []


async def test_notifier_crash_does_not_stop_later_messages(start, caplog):
    rig = await start()
    good = rig.notifier.send

    async def crash(text, wanted):
        raise RuntimeError("segreto")

    rig.notifier.send = crash
    await rig.strike(NEAR)
    rig.notifier.send = good
    rig.source.status(False)
    await rig.advance(61)
    assert rig.notifier.sent == [LOST_TEXT]
    assert "segreto" not in caplog.text


async def test_no_coordinates_or_locator_in_messages(start):
    rig = await start()
    await rig.service.test()
    await rig.settle()
    await rig.strike(NEAR)
    rig.source.status(False)
    await rig.advance(61)
    rig.source.status(True)
    await rig.advance(1800)
    assert len(rig.notifier.sent) == 4
    text = " ".join(rig.notifier.sent).lower()
    for secret in ("42", "12.5", "12,5", "jn6", "°", "lat", "lon"):
        assert secret not in text


# --- Impostazioni -------------------------------------------------------------


async def test_changed_threshold_is_applied(start):
    rig = await start()
    await rig.strike(MID)
    rig.store.update({"alarm_km": 45})
    rig.service.settings_changed()
    await rig.settle()
    assert rig.state["display"] == "alarm"
    assert len(alarms(rig)) == 1 and "40 km" in rig.notifier.sent[0]


async def test_qth_change_is_applied_even_without_notice(start):
    rig = await start(qth_lat=10.0, qth_lon=10.0)
    await rig.strike(NEAR)
    assert rig.state["level"] == Level.NONE
    rig.store.update({"qth_lat": QTH[0], "qth_lon": QTH[1]})
    await rig.strike(FAR)
    await rig.advance(1)
    assert rig.state["display"] == "alarm"


# --- Prova --------------------------------------------------------------------


async def test_drill_never_touches_real_state(start):
    rig = await start(online=False)
    before = rig.state
    await rig.service.test()
    await rig.settle()
    state = rig.state
    assert state["drill"] is True
    assert (state["level"], state["display"]) == (before["level"], before["display"])
    assert state["drill_alarm"]["last_distance_km"] == pytest.approx(10, abs=0.01)
    assert len(alarms(rig)) == 1
    assert len(rig.notifier.sent) == 1 and rig.notifier.sent[0].startswith("PROVA")
    await rig.advance(29)
    assert rig.state["drill"]
    await rig.advance(1)
    assert rig.state["drill"] is False and rig.state["drill_alarm"] is None
    await rig.advance(200)
    assert len(rig.sound.played) == 1 and len(rig.notifier.sent) == 1
    assert not rig.path.exists()


@pytest.mark.parametrize("alarm_km", [1, 5, 9, 10, 11, 50])
async def test_drill_strike_is_inside_the_threshold(start, alarm_km):
    rig = await start(alarm_km=alarm_km)
    await rig.service.test()
    distance = rig.state["drill_alarm"]["last_distance_km"]
    assert 0 < distance <= alarm_km and distance <= 10.001


async def test_drill_refused_during_real_alarm(start):
    rig = await start()
    await rig.strike(MID)
    with pytest.raises(DrillRefused):
        await rig.service.test()
    await rig.strike(NEAR)
    with pytest.raises(DrillRefused):
        await rig.service.test()
    assert not rig.state["drill"]


async def test_drill_refused_without_qth_or_twice(start):
    rig = await start(qth_lat=None, qth_lon=None)
    with pytest.raises(DrillRefused):
        await rig.service.test()
    rig.store.update({"qth_lat": QTH[0], "qth_lon": QTH[1]})
    await rig.service.test()
    with pytest.raises(DrillRefused):
        await rig.service.test()


async def test_silence_during_a_drill(start):
    rig = await start()
    await rig.service.test()
    rig.service.silence(rig.state["drill_alarm"]["id"])
    assert rig.state["drill_alarm"]["silenced"] and not rig.state["silenced"]
    assert rig.sound.stopped == ["alarm"]


async def test_real_alarm_takes_over_a_drill(start):
    rig = await start()
    rig.notifier.blocked = True
    await rig.service.test()
    drill_id = rig.state["drill_alarm"]["id"]
    rig.service.silence(drill_id)
    await rig.strike(NEAR)
    state = rig.state
    assert not state["drill"] and state["display"] == "alarm" and not state["silenced"]
    assert len(alarms(rig)) == 2
    # Il tocco su «Silenzia» della prova arriva tardi: l'allarme vero continua a suonare.
    assert not rig.service.silence(drill_id)
    assert not rig.state["silenced"]
    rig.notifier.blocked = False
    await rig.settle()
    assert len(rig.notifier.sent) == 1 and rig.notifier.sent[0].startswith("⚡")


async def test_sound_of_an_expired_drill_is_stopped(start):
    rig = await start()
    await rig.service.test()
    await rig.advance(29)
    assert rig.sound.stopped == []
    await rig.advance(1)
    assert not rig.state["drill"] and rig.sound.stopped == ["alarm"]


async def test_expired_drill_never_stops_a_real_alarm(start):
    rig = await start()
    await rig.service.test()
    await rig.strike(NEAR)
    stopped = len(rig.sound.stopped)
    await rig.advance(40)
    assert len(rig.sound.stopped) == stopped and rig.state["display"] == "alarm"


async def test_real_attention_ends_a_drill(start):
    rig = await start()
    await rig.service.test()
    await rig.strike(MID)
    assert not rig.state["drill"] and rig.state["display"] == "attention"
    assert rig.sound.stopped == ["alarm"]


# --- Fonte --------------------------------------------------------------------


@pytest.mark.parametrize("ending", ["raise", "return", "cancel"])
async def test_ended_source_is_marked_down_and_restarted(tmp_path, monkeypatch, caplog, ending):
    delays = []

    class Ending:
        runs = 0
        delay_s = 0

        async def run(self, on_strike, on_status):
            self.runs += 1
            on_status(True)
            if ending == "raise":
                raise RuntimeError("https://utente:segreto@fonte")
            if ending == "cancel":
                raise asyncio.CancelledError

    monkeypatch.setattr(service_module, "TICK_S", 0.5)
    rig = Rig(tmp_path)
    source = Ending()
    rig.service._source = source

    async def sleep(seconds):
        if seconds == service_module.TICK_S:
            await asyncio.Event().wait()
        delays.append(seconds)
        assert rig.state["display"] == "unavailable"
        if len(delays) == 12:
            await asyncio.Event().wait()

    rig.service._sleep = sleep
    task = asyncio.create_task(rig.service.run())
    async with asyncio.timeout(3):
        while len(delays) < 12:
            await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert source.runs == 12
    assert delays == sorted(delays) and delays[0] < delays[3]
    assert delays[-1] == service_module.MAX_RESTART_DELAY_S
    assert "segreto" not in caplog.text


async def test_failing_tick_does_not_stop_the_loop(tmp_path, monkeypatch):
    monkeypatch.setattr(service_module, "TICK_S", 0.001)
    rig = Rig(tmp_path)
    ticks = 0

    def tick():
        nonlocal ticks
        ticks += 1
        raise RuntimeError

    rig.service.tick = tick
    task = asyncio.create_task(rig.service.run())
    async with asyncio.timeout(3):
        while ticks < 3:
            await asyncio.sleep(0.001)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# --- Stato per la pagina ------------------------------------------------------


async def test_strikes_for_the_map(start):
    rig = await start()
    for _ in range(600):
        rig.source.strike(Strike(*FAR, 60.0))
    await rig.strike(MID)
    strikes = rig.state["strikes"]
    assert len(strikes) == 500
    assert set(strikes[0]) == {"lat", "lon", "age"}
    assert strikes[0]["lat"] == pytest.approx(MID[0], abs=0.001) and strikes[0]["age"] == 0
    await rig.advance(1750)
    assert len(rig.state["strikes"]) == 1


async def test_near_strikes_stay_on_the_map_in_a_large_storm(start):
    rig = await start()
    await rig.strike(NEAR)
    away = destination(*QTH, 90, 800)
    for _ in range(499):
        rig.source.strike(Strike(*away))
    assert len(rig.state["strikes"]) == 500 and rig.state["strikes_cut"] is False
    await rig.advance(5)
    rig.source.strike(Strike(*away))
    state = rig.state
    assert len(state["strikes"]) == 500 and state["strikes_cut"] is True
    assert state["strikes"][0]["lat"] == pytest.approx(NEAR[0], abs=0.001)
    assert state["strikes"][1]["age"] == 0


async def test_lan_selection_of_strikes_uses_the_rounded_position(start, monkeypatch):
    qth = (42.049, 12.549)
    rig = await start(qth_lat=qth[0], qth_lon=qth[1])
    monkeypatch.setattr(service_module, "MAP_STRIKES", 1)
    # A 147 km dal QTH, ma a più di 150 dal punto arrotondato.
    edge = destination(*qth, 45, 147)
    assert distance_km(*approximate(qth), *edge) > 150
    rig.source.strike(Strike(*edge, 60.0))
    rig.source.strike(Strike(*destination(*qth, 45, 800)))
    lat = round(edge[0], 3)
    assert rig.state["strikes"][0]["lat"] == lat
    assert rig.service.state(precise=False)["strikes"][0]["lat"] != lat


async def test_strikes_are_coalesced(start):
    rig = await start()
    await rig.advance(1)
    changes = rig.changes
    for _ in range(200):
        rig.source.strike(Strike(*FAR))
    assert rig.changes == changes
    await rig.advance(1)
    assert rig.changes == changes + 1
    await rig.advance(5)
    assert rig.changes == changes + 1


async def test_source_loss_is_published(start):
    rig = await start()
    await rig.advance(1800)
    assert rig.state["display"] == "clear"
    changes = rig.changes
    rig.source.status(False)
    await rig.advance(1)
    assert rig.changes > changes and rig.state["display"] == "unavailable"


async def test_lan_view_uses_the_rounded_position(start):
    rig = await start()
    await rig.strike(NEAR)
    rounded = (round(QTH[0], 1), round(QTH[1], 1))
    state = rig.service.state(precise=False)
    assert state["last_distance_km"] == pytest.approx(distance_km(*rounded, *NEAR), abs=0.01)
    assert state["last_distance_km"] != rig.state["last_distance_km"]
    assert state["level"] == Level.ALARM


async def test_lan_view_of_a_drill_does_not_reveal_the_position(start):
    rig = await start()
    await rig.service.test()
    state = rig.service.state(precise=False)
    assert state["strikes"] == []
    assert state["drill_alarm"]["last_distance_km"] == 10.0


async def test_data_time_is_shown_only_with_a_working_source(start):
    rig = await start(online=False)
    rig.source.covered_until = datetime(2026, 7, 1, 11, 50, tzinfo=UTC)
    assert rig.state["data_until"] is None
    rig.source.status(True)
    assert rig.state["data_until"] == "2026-07-01T11:50:00+00:00"


async def test_trend_and_count_reach_the_page(start):
    rig = await start()
    assert (rig.state["trend"], rig.state["count"]) == (None, 0)
    for km in (60, 61, 62):
        await rig.strike(destination(*QTH, 315, km), age_s=900)
    for km in (40, 41, 42):
        await rig.strike(destination(*QTH, 315, km))
    assert (rig.state["trend"], rig.state["count"]) == ("closer", 3)


async def test_lightning_overtakes_a_weather_notice(start):
    rig = await start()
    results = []

    async def done(delivered):
        results.append(delivered)

    assert rig.service.send_notice("Allerta meteo", done)
    await rig.settle()
    assert results == [True]

    # In coda quando arriva un fulmine: l'avviso meteo decade.
    assert rig.service.send_notice("Allerta meteo", done)
    rig.source.strike(Strike(*NEAR))
    await rig.settle()
    assert results == [True, False]

    rig.store.update({"notifications": False})
    assert not rig.service.send_notice("Allerta meteo", done)
