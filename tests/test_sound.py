"""Test della riproduzione dei suoni e della loro ripetizione."""

import array
import asyncio
import io
import os
import time
import wave

import pytest

from storm_monitor import sound as sound_module
from storm_monitor.sound import SOUNDS_DIR, AlarmSchedule, SoundPlayer, scaled_wav


async def until(condition):
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


def fake_program(tmp_path, body):
    path = tmp_path / "aplay"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return str(path)


def recorder(tmp_path):
    """Programma che annota gli argomenti e salva ciò che riceve."""
    return fake_program(
        tmp_path, f'echo "$@" >> {tmp_path}/args; cat > {tmp_path}/wav; echo x >> {tmp_path}/done'
    )


def lines(path):
    return path.read_text().splitlines() if path.exists() else []


def samples(data):
    with wave.open(io.BytesIO(data)) as file:
        return array.array("h", file.readframes(file.getnframes()))


# --- Ripetizione --------------------------------------------------------------


def test_schedule():
    schedule = AlarmSchedule(1000)
    played = [t for t in range(2000) if schedule.due(1000 + t)]
    assert played == [0, 120, 240, 360, 480]


def test_late_tick_plays_once():
    schedule = AlarmSchedule(0)
    assert schedule.due(0.4)
    assert schedule.due(370)
    assert not schedule.due(371)
    assert not schedule.due(600)


# --- File audio ---------------------------------------------------------------


@pytest.mark.parametrize(("name", "seconds"), [("attention", 1), ("alarm", 10), ("data_lost", 1.5)])
def test_bundled_sounds(name, seconds):
    data = (SOUNDS_DIR / f"{name}.wav").read_bytes()
    with wave.open(io.BytesIO(data)) as file:
        assert file.getnframes() / file.getframerate() == pytest.approx(seconds)
        assert file.getsampwidth() == 2
    peak = max(abs(value) for value in samples(data))
    assert 20000 < peak < 32000  # forte ma non saturato


def test_volume_is_applied_to_the_samples():
    path = SOUNDS_DIR / "data_lost.wav"
    full = samples(scaled_wav(path, 100))
    assert full == samples(path.read_bytes())
    half = samples(scaled_wav(path, 50))
    assert max(half) == pytest.approx(max(full) / 2, abs=1)
    assert not any(samples(scaled_wav(path, 0)))


# --- Riproduzione -------------------------------------------------------------


async def test_play_pipes_the_wav_to_aplay(tmp_path, monkeypatch):
    monkeypatch.delenv("STORM_ALSA_DEVICE", raising=False)
    player = SoundPlayer(program=recorder(tmp_path))
    player.play("data_lost", 50)
    await until(lambda: lines(tmp_path / "done"))
    assert (tmp_path / "wav").read_bytes() == scaled_wav(SOUNDS_DIR / "data_lost.wav", 50)
    assert "-D" not in lines(tmp_path / "args")[0].split()
    await player.close()
    assert player.error is None


async def test_device_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("STORM_ALSA_DEVICE", "plughw:1; echo no")
    player = SoundPlayer(program=recorder(tmp_path))
    player.play("data_lost", 50)
    await until(lambda: lines(tmp_path / "done"))
    assert "-D plughw:1; echo no" in lines(tmp_path / "args")[0]
    await player.close()


async def test_sounds_are_played_one_after_the_other(tmp_path):
    player = SoundPlayer(program=recorder(tmp_path))
    player.play("alarm", 10)
    player.play("data_lost", 10)
    await until(lambda: len(lines(tmp_path / "done")) == 2)
    await player.close()


async def test_missing_program_is_reported(tmp_path):
    player = SoundPlayer(program=str(tmp_path / "assente"))
    assert player.error  # si sa prima ancora del primo allarme
    player.play("alarm", 50)
    await player.close(wait=True)
    assert player.error


async def test_failing_exit_is_reported_and_recovers(tmp_path):
    player = SoundPlayer(program=fake_program(tmp_path, "cat > /dev/null; exit 1"))
    assert player.error is None
    player.play("alarm", 50)
    await until(lambda: player.error)
    recorder(tmp_path)
    player.play("alarm", 50)
    await until(lambda: player.error is None)
    await player.close()


async def test_hung_program_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(sound_module, "PLAY_TIMEOUT_S", 0.3)
    player = SoundPlayer(program=fake_program(tmp_path, f"echo $$ > {tmp_path}/pid; exec sleep 60"))
    started = time.monotonic()
    player.play("alarm", 50)
    assert time.monotonic() - started < 0.1
    await until(lambda: player.error)
    with pytest.raises(ProcessLookupError):
        os.kill(int(lines(tmp_path / "pid")[0]), 0)
    recorder(tmp_path)
    player.play("data_lost", 50)  # il suono successivo non resta bloccato
    await until(lambda: lines(tmp_path / "done"))
    await player.close()


async def test_stop_interrupts_only_the_named_sound(tmp_path):
    program = fake_program(tmp_path, f"echo $$ >> {tmp_path}/pid; exec sleep 60")
    player = SoundPlayer(program=program)
    player.play("alarm", 50)
    player.play("data_lost", 50)
    await until(lambda: lines(tmp_path / "pid"))
    player.stop("alarm")
    await until(lambda: len(lines(tmp_path / "pid")) == 2)  # parte quello in coda
    player.stop("alarm")
    await asyncio.sleep(0.1)
    assert len(lines(tmp_path / "pid")) == 2
    assert player.error is None  # un arresto voluto non è un guasto
    await player.close()


async def test_stop_then_play_restarts(tmp_path):
    player = SoundPlayer(program=recorder(tmp_path))
    player.play("alarm", 50)
    player.stop("alarm")
    player.play("alarm", 50)
    await until(lambda: lines(tmp_path / "done"))
    await player.close()
