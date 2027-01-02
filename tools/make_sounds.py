"""Genera i suoni in storm_monitor/sounds/ con la sola libreria standard.

Si lancia a mano: i file generati fanno parte del repository.

    .venv/bin/python tools/make_sounds.py
"""

import array
import math
import sys
import wave
from collections.abc import Callable
from pathlib import Path

RATE = 22050
# Sotto il massimo di 32767: nessun campione viene tagliato.
PEAK = 29000
FADE_S = 0.008
OUTPUT = Path(__file__).resolve().parent.parent / "storm_monitor" / "sounds"


def alarm_tone(t: float) -> tuple[float, float]:
    """Sirena: due salite rapide al secondo, seguite da una breve pausa."""
    phase = t % 1.0
    if phase >= 0.86:
        return 0.0, 0.0
    step = phase % 0.43
    # La fascia tra 1 e 3 kHz è quella che l'orecchio e le casse piccole rendono meglio.
    return 900 + 1700 * step / 0.43, _envelope(step, 0.43)


def attention_tone(t: float) -> tuple[float, float]:
    """Due note ascendenti, ripetute una volta: un richiamo, non una sirena."""
    step = t % 0.25
    return (660, 990)[int(t / 0.25) % 2], 0.8 * _envelope(step, 0.21)


def data_lost_tone(t: float) -> tuple[float, float]:
    """Tre note calme e discendenti, impossibili da confondere con la sirena."""
    step = t % 0.5
    return (880, 660, 440)[min(int(t / 0.5), 2)], 0.8 * _envelope(step, 0.42)


def _envelope(t: float, length: float) -> float:
    """Salita e discesa brevi, per evitare schiocchi."""
    return max(0.0, min(1.0, t / FADE_S, (length - t) / FADE_S))


def write(name: str, seconds: float, tone: Callable[[float], tuple[float, float]]) -> None:
    samples = array.array("h")
    angle = 0.0
    for index in range(round(RATE * seconds)):
        frequency, level = tone(index / RATE)
        angle += 2 * math.pi * frequency / RATE
        # L'armonica rende il timbro penetrante; la somma non supera 0,96.
        value = math.sin(angle) + 0.35 * math.sin(3 * angle)
        samples.append(round(PEAK * level * value))
    if sys.byteorder == "big":
        samples.byteswap()
    OUTPUT.mkdir(exist_ok=True)
    with wave.open(str(OUTPUT / f"{name}.wav"), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(samples.tobytes())


if __name__ == "__main__":
    write("attention", 1, attention_tone)
    write("alarm", 10, alarm_tone)
    write("data_lost", 1.5, data_lost_tone)
