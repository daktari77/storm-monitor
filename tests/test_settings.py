import json
import logging
import os
import stat
import threading
from datetime import time

import pytest

from storm_monitor.settings import Settings, SettingsStore, is_night


def test_roundtrip(tmp_path):
    p = tmp_path / "settings.json"
    SettingsStore(p).update({"qth_lat": 41.9, "qth_lon": 12.5})
    assert SettingsStore(p).current.qth_lat == 41.9


def test_missing_file_means_defaults_without_side_effects(tmp_path):
    p = tmp_path / "settings.json"
    assert SettingsStore(p).current == Settings()
    assert list(tmp_path.iterdir()) == []


def test_corrupt_file_is_kept_and_defaults_used(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text('{"qth_lat": 41.')
    assert SettingsStore(p).current.qth_lat is None
    assert (tmp_path / "settings.json.corrupt").read_text() == '{"qth_lat": 41.'


@pytest.mark.parametrize(
    "content",
    [
        b"\xff\xfe\x00",
        b"[1, 2]",
        b"null",
        b'{"volume": "80"}',
        b'{"volume": true}',
        b'{"sconosciuto": 1, "volume": 300}',
        b'{"qth_lat": NaN, "qth_lon": 0}',
        b'{"qth_lat": 41.9}',
        b"[" * 100_000,
    ],
)
def test_invalid_content_is_moved_aside(tmp_path, content):
    p = tmp_path / "settings.json"
    p.write_bytes(content)
    (tmp_path / "settings.json.corrupt").write_text("vecchio")
    assert SettingsStore(p).current == Settings()
    assert not p.exists()
    assert (tmp_path / "settings.json.corrupt").read_bytes() == content


def test_unknown_keys_are_ignored_when_loading(tmp_path, caplog):
    """Dopo un ritorno a una versione precedente il file può avere chiavi più nuove."""
    p = tmp_path / "settings.json"
    known = {"qth_lat": 41.9, "qth_lon": 12.5, "alarm_km": 15, "night_sound": False}
    content = json.dumps({**known, "futura": "segreto-123", "altra": 987654})
    p.write_text(content)
    with caplog.at_level(logging.WARNING):
        s = SettingsStore(p)
    assert s.current == Settings(**known)
    assert "futura" in caplog.text and "altra" in caplog.text
    assert "segreto" not in caplog.text and "987654" not in caplog.text
    assert p.read_text() == content and list(tmp_path.iterdir()) == [p]
    with pytest.raises(ValueError):
        s.update({"futura": 1})


def test_corrupt_warning_does_not_leak_coordinates(tmp_path, caplog):
    p = tmp_path / "settings.json"
    p.write_text('{"qth_lat": 141.987654, "qth_lon": 12.345678}')
    with caplog.at_level(logging.WARNING):
        SettingsStore(p)
    assert caplog.records
    assert "987654" not in caplog.text and "345678" not in caplog.text


def test_validation_error_text_hides_input(tmp_path):
    with pytest.raises(ValueError) as info:
        SettingsStore(tmp_path / "s.json").update({"qth_lat": 141.987654, "qth_lon": 0})
    assert "987654" not in str(info.value)


@pytest.mark.parametrize(
    "bad",
    [
        {"alarm_km": 60},
        {"qth_lat": 91, "qth_lon": 0},
        {"qth_lat": 41.9},
        {"volume": 101},
        {"night_start": "25:00"},
        {"qth_lat": 0, "qth_lon": 181},
        {"qth_lat": float("inf"), "qth_lon": 0},
        {"alarm_km": 0},
        {"air_limit": 9},
        {"air_limit": 201},
        {"attention_km": -1},
        {"volume": -1},
        {"night_end": "7:00"},
        {"night_end": "24:00"},
        {"night_end": "07:60"},
        {"night_end": "07:00\n"},
        {"satellites": [0]},
        {"satellites": [-5]},
        {"sconosciuto": 1},
    ],
)
def test_invalid_update_changes_nothing(tmp_path, bad):
    s = SettingsStore(tmp_path / "settings.json")
    with pytest.raises(ValueError):
        s.update(bad)
    assert s.current == Settings()
    assert list(tmp_path.iterdir()) == []


def test_update_merges_with_current_values(tmp_path):
    s = SettingsStore(tmp_path / "s.json")
    s.update({"qth_lat": 41.9, "qth_lon": 12.5})
    result = s.update({"volume": 10})
    assert result is s.current
    assert (result.qth_lat, result.qth_lon, result.volume) == (41.9, 12.5, 10)


def test_iss_always_included(tmp_path):
    s = SettingsStore(tmp_path / "s.json")
    assert s.update({"satellites": [7530]}).satellites == [25544, 7530]
    assert s.update({"satellites": [9, 7, 25544, 9]}).satellites == [25544, 9, 7]
    assert s.update({"satellites": []}).satellites == [25544]


def test_file_is_private_and_parent_is_created(tmp_path):
    p = tmp_path / "nuova" / "settings.json"
    SettingsStore(p).update({"volume": 10})
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert list(p.parent.iterdir()) == [p]


def test_write_failure_keeps_current_and_old_file(tmp_path, monkeypatch):
    p = tmp_path / "settings.json"
    s = SettingsStore(p)
    s.update({"volume": 10})

    def fail(*args):
        raise OSError("disco pieno")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        s.update({"volume": 20})
    assert s.current.volume == 10
    assert json.loads(p.read_text())["volume"] == 10
    assert list(tmp_path.iterdir()) == [p]


def test_concurrent_updates_lose_nothing(tmp_path, monkeypatch):
    s = SettingsStore(tmp_path / "s.json")
    real_replace = os.replace
    barrier = threading.Barrier(2)

    def slow_replace(src, dst):
        # Senza lock i due thread arrivano insieme qui, partiti dagli stessi valori.
        try:
            barrier.wait(timeout=0.2)
        except threading.BrokenBarrierError:
            pass
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", slow_replace)
    threads = [
        threading.Thread(target=s.update, args=(change,))
        for change in ({"volume": 10}, {"notifications": True})
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert (s.current.volume, s.current.notifications) == (10, True)


def test_night_crosses_midnight():
    assert is_night(Settings(), time(2, 0)) and is_night(Settings(), time(23, 0))
    assert not is_night(Settings(), time(7, 0))
    assert not is_night(Settings(), time(12, 0))


def test_night_within_one_day():
    s = Settings(night_start="01:00", night_end="05:00")
    assert is_night(s, time(1, 0)) and is_night(s, time(4, 59))
    assert not is_night(s, time(5, 0)) and not is_night(s, time(0, 59))


def test_equal_times_mean_never_night():
    s = Settings(night_start="08:00", night_end="08:00")
    assert not any(is_night(s, time(h, 0)) for h in range(24))
