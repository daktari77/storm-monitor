"""Test della macchina a stati dell'allarme fulmini."""

import math

import pytest

from storm_monitor.geo import destination, distance_km
from storm_monitor.lightning.alarm import (
    MAX_STRIKES,
    AlarmMachine,
    Event,
    Level,
    Strike,
)

QTH = (42.0, 12.5)
NEAR, MID, FAR = (42.09, 12.5), (42.36, 12.5), (43.0, 12.5)   # circa 10, 40, 111 km
VERY_FAR = (45.0, 12.5)   # circa 333 km

def machine(ok=True):
    m = AlarmMachine(50, 20)
    m.configure(QTH, 50, 20, now=0)
    if ok: m.set_source(True, 0)
    return m

def test_never_clear_without_full_observation():
    assert machine(ok=False).snapshot(9999).display == "unavailable"
    m = machine()
    assert m.snapshot(1799).display == "observing"
    assert m.snapshot(1800).display == "clear"

def test_reconnection_restarts_observation():
    m = machine(); m.set_source(False, 2000); m.set_source(True, 2010)
    assert m.snapshot(2011).display == "observing"

def test_levels():
    m = machine()
    assert m.on_strike(Strike(*FAR), 10) == []
    assert m.on_strike(Strike(*MID), 20) == [Event.ATTENTION_STARTED]
    assert m.on_strike(Strike(*NEAR), 30) == [Event.ALARM_STARTED]
    assert m.on_strike(Strike(*NEAR), 40) == []

def test_clear_after_last_near_strike():
    m = machine(); m.on_strike(Strike(*NEAR), 10); m.on_strike(Strike(*NEAR), 1000)
    assert m.tick(2799) == []
    assert m.tick(2800) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]

def test_alarm_falls_back_to_attention():
    m = machine(); m.on_strike(Strike(*NEAR), 0); m.on_strike(Strike(*MID), 1000)
    assert m.tick(1800) == [Event.ALARM_CLEARED]
    assert m.snapshot(1800).display == "attention"

def test_data_loss_never_clears_and_warns_once():
    m = machine(); m.on_strike(Strike(*NEAR), 0); m.set_source(False, 100)
    assert m.tick(159) == [] and m.tick(160) == [Event.DATA_LOST] and m.tick(9999) == []
    s = m.snapshot(9999)
    assert s.level is Level.ALARM and not s.source_ok
    m.set_source(True, 10000)
    assert m.tick(11799) == [] and m.tick(11800) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]

def test_data_loss_when_quiet_is_silent():
    m = machine(); m.set_source(False, 100)
    assert m.tick(500) == []

def test_restore_survives_restart():
    m = AlarmMachine(50, 20); m.configure(QTH, 50, 20, 0); m.restore(Level.ALARM, 0)
    assert m.tick(5000) == [Event.DATA_LOST]
    m.set_source(True, 6000)
    assert m.tick(7799) == [] and m.tick(7800) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]

def test_moving_qth_reevaluates_recent_strikes():
    m = machine(); m.on_strike(Strike(*FAR), 10)
    m.configure(FAR, 50, 20, 20)
    assert m.snapshot(20).level is Level.ALARM

def test_narrowing_threshold_during_alarm_keeps_it():
    m = machine(); m.on_strike(Strike(*NEAR), 10); m.configure(QTH, 60, 5, 20)
    assert m.tick(1819) == [] and m.snapshot(1819).level is Level.ALARM
    assert m.tick(1820) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]

def test_narrowing_only_the_alarm_threshold_keeps_the_observation():
    m = machine(); m.on_strike(Strike(*NEAR), 10); m.configure(QTH, 50, 5, 20)
    assert m.tick(1809) == [] and m.snapshot(1809).level is Level.ALARM
    assert m.tick(1810) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]

def test_late_strike_counts_from_its_real_time():
    m = machine(); m.on_strike(Strike(*NEAR, age_s=600), 1000)
    assert m.tick(2200) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]


# --- Decisioni che chiariscono i casi ambigui ---


def test_boundaries_are_inclusive():
    d = distance_km(*QTH, *MID)
    m = AlarmMachine(d, 20)
    m.configure(QTH, d, 20, 0)
    assert m.on_strike(Strike(*MID), 1) == [Event.ATTENTION_STARTED]
    m.configure(QTH, d, d, 2)
    assert m.snapshot(2).level is Level.ALARM


def test_direct_alarm_emits_only_alarm_started_and_holds_attention():
    m = machine()
    assert m.on_strike(Strike(*NEAR), 10) == [Event.ALARM_STARTED]
    m.on_strike(Strike(*MID), 20)
    assert m.tick(1810) == [Event.ALARM_CLEARED]
    assert m.snapshot(1810).level is Level.ATTENTION
    assert m.tick(1820) == [Event.ATTENTION_CLEARED]
    assert m.snapshot(1820).display == "clear"


def test_attention_lapses_silently():
    m = machine()
    m.on_strike(Strike(*MID), 10)
    assert m.tick(1809) == [] and m.snapshot(1809).level is Level.ATTENTION
    assert m.tick(1810) == [Event.ATTENTION_CLEARED]
    assert m.snapshot(1810).level is Level.NONE


def test_restore_attention_and_no_event():
    m = machine()
    m.restore(Level.ATTENTION, 100)
    assert m.snapshot(100).level is Level.ATTENTION
    assert m.tick(1899) == [] and m.snapshot(1899).display == "attention"
    assert m.tick(1900) == [Event.ATTENTION_CLEARED] and m.snapshot(1900).display == "clear"


def test_restore_alarm_implies_attention():
    m = machine()
    m.restore(Level.ALARM, 100)
    assert m.tick(100) == []
    m.on_strike(Strike(*MID), 500)
    assert m.tick(1900) == [Event.ALARM_CLEARED]
    assert m.snapshot(1900).level is Level.ATTENTION


def test_heartbeat_does_not_restart_observation():
    m = machine()
    m.set_source(True, 1000)
    assert m.snapshot(1800).display == "clear"


def test_alarm_not_cleared_after_short_disconnection():
    m = machine()
    m.on_strike(Strike(*NEAR), 0)
    m.set_source(False, 1700)
    m.set_source(True, 1701)
    assert m.tick(3500) == []
    assert m.tick(3501) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]


def test_data_lost_again_on_a_new_interruption():
    m = machine()
    m.on_strike(Strike(*NEAR), 0)
    m.set_source(False, 100)
    m.set_source(False, 150)
    assert m.tick(160) == [Event.DATA_LOST]
    m.set_source(True, 200)
    m.set_source(False, 300)
    assert m.tick(360) == [Event.DATA_LOST]


def test_strikes_while_source_down_are_processed():
    m = machine(ok=False)
    assert m.on_strike(Strike(*NEAR), 10) == [Event.ALARM_STARTED]
    s = m.snapshot(10)
    assert s.display == "alarm" and not s.source_ok


def test_display_precedence():
    m = machine()
    m.set_source(False, 10)
    assert m.snapshot(20).display == "unavailable"
    m.on_strike(Strike(*MID), 30)
    assert m.snapshot(30).display == "attention"


def test_without_qth():
    m = AlarmMachine(50, 20)
    m.set_source(True, 0)
    assert m.on_strike(Strike(*NEAR), 10) == []
    s = m.snapshot(5000)
    assert s.display == "unavailable" and s.last_distance_km is None
    m.configure(QTH, 50, 20, 100)
    assert m.tick(101) == [Event.ALARM_STARTED]


def test_active_level_is_not_hidden_by_missing_qth():
    m = AlarmMachine(50, 20)
    m.restore(Level.ALARM, 0)
    s = m.snapshot(1)
    assert s.level is Level.ALARM and s.display == "alarm"
    m = machine()
    m.on_strike(Strike(*MID), 10)
    m.configure(None, 50, 20, 20)
    assert m.snapshot(20).display == "attention"


@pytest.mark.parametrize(
    ("strike", "event"),
    [(NEAR, Event.ALARM_STARTED), (MID, Event.ATTENTION_STARTED)],
)
def test_configure_raise_is_announced_once_by_tick(strike, event):
    m = AlarmMachine(50, 20)
    m.configure((0.0, 0.0), 50, 20, 0)
    m.set_source(True, 0)
    m.on_strike(Strike(*strike), 10)
    assert m.configure(QTH, 50, 20, 20) is None
    assert m.tick(21) == [event]
    assert m.tick(22) == []


def test_strike_after_configure_raise_does_not_duplicate_events():
    m = machine()
    m.on_strike(Strike(*FAR), 10)
    m.configure(FAR, 50, 20, 20)
    assert m.on_strike(Strike(*FAR), 21) == []
    assert m.tick(22) == [Event.ALARM_STARTED]


def test_higher_strike_supersedes_pending_attention():
    m = machine()
    m.on_strike(Strike(*FAR), 10)
    m.configure(QTH, 150, 20, 20)
    assert m.on_strike(Strike(*NEAR), 21) == [Event.ALARM_STARTED]
    assert m.tick(22) == []


def test_configure_never_lowers():
    m = machine()
    m.on_strike(Strike(*NEAR), 10)
    m.configure((0.0, 0.0), 50, 20, 20)
    assert m.tick(21) == [] and m.snapshot(21).level is Level.ALARM


def test_configure_does_not_revive_a_cleared_alarm():
    m = machine()
    m.on_strike(Strike(*NEAR), 0)
    assert m.tick(1800) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]
    m.configure(QTH, 50, 20, 1800)
    assert m.tick(1800) == [] and m.snapshot(1800).level is Level.NONE


def test_last_strike_is_the_most_recent_within_attention():
    m = machine()
    assert m.snapshot(0).last_age_s is None
    m.on_strike(Strike(*NEAR), 100)
    m.on_strike(Strike(*MID, age_s=50), 110)  # più vecchio del primo
    m.on_strike(Strike(*FAR), 120)  # fuori dalla soglia di attenzione
    s = m.snapshot(130)
    assert s.last_distance_km == pytest.approx(10.0, abs=0.1)
    assert s.last_bearing_deg == pytest.approx(0.0, abs=0.1)
    assert s.last_age_s == 30
    s = m.snapshot(2000)
    assert (s.last_distance_km, s.last_bearing_deg, s.last_age_s) == (None, None, None)


@pytest.mark.parametrize(
    "strike",
    [
        Strike(math.nan, 12.5),
        Strike(42.0, math.inf),
        Strike(91.0, 12.5),
        Strike(42.0, 181.0),
        Strike(*NEAR, age_s=1800),
        Strike(*NEAR, age_s=1801),
        Strike(*NEAR, age_s=math.nan),
        Strike(*NEAR, age_s=math.inf),
        Strike(*NEAR, age_s=-math.inf),
    ],
)
def test_invalid_or_old_strikes_are_ignored(strike):
    m = machine()
    assert m.on_strike(strike, 2000) == []
    assert m.snapshot(2000).level is Level.NONE


def test_negative_age_is_clamped():
    m = machine()
    m.on_strike(Strike(*NEAR, age_s=-500), 100)
    assert m.snapshot(100).last_age_s == 0
    assert m.tick(1900) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]


def test_out_of_order_strike_never_moves_a_trigger_backwards():
    m = machine()
    m.on_strike(Strike(*NEAR), 1000)
    m.on_strike(Strike(*NEAR, age_s=900), 1001)
    assert m.tick(2799) == []
    assert m.tick(2800) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]


def test_observing_left():
    m = machine(ok=False)
    assert m.snapshot(10).observing_left_s == 1800
    m.set_source(True, 100)
    assert m.snapshot(100.5).observing_left_s == 1800
    assert m.snapshot(1899).observing_left_s == 1
    assert m.snapshot(1900).observing_left_s == 0


def test_strike_buffer_drops_the_oldest():
    m = machine()
    m.configure((0.0, 0.0), 50, 20, 0)
    m.on_strike(Strike(*FAR), 500)
    m.on_strike(Strike(*NEAR, age_s=100), 500)  # il più vecchio, arrivato dopo
    for _ in range(MAX_STRIKES - 1):
        m.on_strike(Strike(*FAR), 500)
    m.configure(QTH, 50, 20, 500)
    assert m.snapshot(500).level is Level.NONE


# --- Osservazione e memoria dopo un cambio di posizione ---


@pytest.mark.parametrize(
    ("qth", "attention_km", "alarm_km", "restarts"),
    [
        (FAR, 50, 20, True),
        (None, 50, 20, True),
        (QTH, 60, 20, True),
        (QTH, 50, 20, False),
        (QTH, 50, 30, False),
        (QTH, 40, 20, False),
    ],
)
def test_observation_restarts_only_for_an_area_not_yet_observed(
    qth, attention_km, alarm_km, restarts
):
    m = machine()
    assert m.snapshot(5000).display == "clear"
    m.configure(qth, attention_km, alarm_km, 5000)
    assert m.snapshot(5000).observing_left_s == (1800 if restarts else 0)
    if qth is not None:
        assert m.snapshot(5000).display == ("observing" if restarts else "clear")
        assert m.snapshot(6800).display == "clear"


def test_first_position_starts_the_observation():
    m = AlarmMachine(50, 20)
    m.set_source(True, 0)
    m.configure(QTH, 50, 20, 5000)
    assert m.snapshot(5000).display == "observing"


def test_active_level_needs_a_new_observation_after_moving():
    m = machine()
    m.on_strike(Strike(*NEAR), 10)
    m.configure((0.0, 0.0), 50, 20, 1000)
    assert m.tick(2799) == [] and m.snapshot(2799).level is Level.ALARM
    assert m.tick(2800) == [Event.ALARM_CLEARED, Event.ATTENTION_CLEARED]


def test_full_buffer_drops_far_strikes_before_near_ones():
    m = machine()
    m.on_strike(Strike(*NEAR), 100)
    m.on_strike(Strike(*VERY_FAR), 200)
    m.on_strike(Strike(*FAR), 150)  # 111 km: vicino, benché oltre l'attenzione
    for _ in range(MAX_STRIKES):
        m.on_strike(Strike(*VERY_FAR), 300)
    kept = m.recent_strikes(300, MAX_STRIKES + 10)
    assert len(kept) == MAX_STRIKES
    assert [(s.lat, s.age_s) for s in kept[-2:]] == [(FAR[0], 150), (NEAR[0], 200)]
    assert m.last_strike(300, 50).age_s == 200


def test_full_buffer_of_near_strikes_drops_the_oldest():
    m = machine()
    m.on_strike(Strike(*NEAR), 100)
    for _ in range(MAX_STRIKES):
        m.on_strike(Strike(*MID), 300)
    kept = m.recent_strikes(300, MAX_STRIKES + 10)
    assert len(kept) == MAX_STRIKES and {s.lat for s in kept} == {MID[0]}


def test_moving_changes_which_strikes_are_near():
    m = machine()
    m.on_strike(Strike(*NEAR), 100)
    m.on_strike(Strike(*VERY_FAR), 50)
    m.configure(VERY_FAR, 50, 20, 200)
    for _ in range(MAX_STRIKES - 1):
        m.on_strike(Strike(*NEAR), 300)
    kept = m.recent_strikes(300, MAX_STRIKES + 10)
    assert len(kept) == MAX_STRIKES
    assert (kept[-1].lat, kept[-1].age_s) == (VERY_FAR[0], 250)


# --- Scelta dei fulmini per la mappa ---


def test_recent_strikes_put_the_near_ones_first():
    m = machine()
    for at, place in enumerate((NEAR, VERY_FAR, FAR, VERY_FAR, MID, VERY_FAR), start=1):
        m.on_strike(Strike(*place), at)

    def ages(limit, **near):
        return [s.age_s for s in m.recent_strikes(10, limit, **near)]

    assert ages(2) == [4, 5]
    assert ages(2, near=QTH) == [5, 7]
    assert ages(5, near=QTH) == [5, 7, 9, 4, 6]
    assert ages(10, near=QTH) == [5, 7, 9, 4, 6, 8]
    # Vale il punto indicato, non il QTH della macchina.
    assert ages(3, near=VERY_FAR) == [4, 6, 8]


def test_near_radius_is_never_below_attention():
    m = machine()
    m.configure(QTH, 400, 20, 0)
    m.on_strike(Strike(*VERY_FAR), 1)  # 333 km: dentro l'attenzione
    m.on_strike(Strike(0.0, 0.0), 2)
    assert m.recent_strikes(10, 1, near=QTH)[0].lat == VERY_FAR[0]


# --- Tendenza -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "recent", "expected"),
    [
        ((60, 62, 64), (40, 42, 44), "closer"),
        ((40, 42, 44), (60, 62, 64), "away"),
        ((40, 42, 44), (38, 41, 43), "steady"),
        ((60, 62, 64), (40, 42), None),
        ((60,), (40, 42, 44), None),
        # Un lampo isolato più vicino non basta.
        ((40, 42, 44), (30, 42, 44), "steady"),
        ((), (), None),
    ],
)
def test_trend(before, recent, expected):
    m = machine()
    for km, at in [*((km, 100) for km in before), *((km, 800) for km in recent)]:
        m.on_strike(Strike(*destination(*QTH, 90, km)), at)
    assert m.trend(900) == expected


def test_old_trend_is_not_shown():
    m = machine()
    for km, at in [(60, 100), (61, 100), (62, 100), (40, 800), (41, 800), (42, 800)]:
        m.on_strike(Strike(*destination(*QTH, 90, km)), at)
    assert m.trend(2000) == "closer" and m.trend(2001) is None


def test_count_uses_the_attention_threshold_and_30_minutes():
    m = machine()
    for where in (NEAR, MID, FAR):
        m.on_strike(Strike(*where), 100)
    assert (m.count(200), m.count(1900), m.count(1901)) == (2, 2, 0)
