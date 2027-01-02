"""Suoni dell'allarme, riprodotti con `aplay` senza mai bloccare il ciclo asyncio."""

import asyncio
import contextlib
import io
import logging
import os
import shutil
import wave
from collections import deque
from pathlib import Path
from typing import Literal

import numpy as np

SOUNDS_DIR = Path(__file__).resolve().parent / "sounds"
# Il suono più lungo dura 10 secondi: oltre questo tempo aplay è bloccato.
PLAY_TIMEOUT_S = 20
KILL_TIMEOUT_S = 2
REPEAT_EVERY_S = 120
REPEAT_FOR_S = 600

SoundName = Literal["attention", "alarm", "data_lost"]

_log = logging.getLogger(__name__)


class AlarmSchedule:
    """Quando suonare: subito, poi ogni 2 minuti, mai dopo 10 minuti dall'inizio."""

    def __init__(self, start: float) -> None:
        self._start = start
        self._played = -1

    def due(self, now: float) -> bool:
        """Vero una sola volta per ogni turno; i turni saltati non si recuperano."""
        elapsed = now - self._start
        turn = int(elapsed // REPEAT_EVERY_S)
        if elapsed >= REPEAT_FOR_S or turn <= self._played:
            return False
        self._played = turn
        return True


def scaled_wav(path: Path, volume: int) -> bytes:
    """File WAV a 16 bit con i campioni ridotti al volume dato, da 0 a 100."""
    with wave.open(str(path)) as source:
        params = source.getparams()
        samples = np.frombuffer(source.readframes(params.nframes), dtype="<i2")
    output = io.BytesIO()
    with wave.open(output, "wb") as target:
        target.setparams(params)
        target.writeframes((samples * (volume / 100)).astype("<i2").tobytes())
    return output.getvalue()


class SoundPlayer:
    """Riproduce un suono alla volta, nell'ordine richiesto."""

    def __init__(self, program: str = "aplay") -> None:
        self._program = program
        self._queue: deque[tuple[SoundName, int]] = deque()
        self._playing: SoundName | None = None
        self._current: asyncio.Task | None = None
        self._worker: asyncio.Task | None = None
        # Un aplay mancante si segnala subito, non al primo allarme.
        self.error: str | None = None if shutil.which(program) else "aplay non trovato"

    def play(self, name: SoundName, volume: int) -> None:
        """Mette in coda un suono e torna subito."""
        self._queue.append((name, volume))
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    def stop(self, name: SoundName) -> None:
        """Interrompe il suono indicato e lo toglie dalla coda; gli altri restano."""
        self._queue = deque(item for item in self._queue if item[0] != name)
        if self._playing == name and self._current is not None:
            self._current.cancel()

    async def close(self, *, wait: bool = False) -> None:
        """Ferma tutto; con `wait` lascia prima finire i suoni in coda."""
        if self._worker is None:
            return
        if not wait:
            self._queue.clear()
            if self._current is not None:
                self._current.cancel()
        await asyncio.wait({self._worker})

    async def _run(self) -> None:
        while self._queue:
            self._playing, volume = self._queue.popleft()
            # Un task a parte: `stop` lo annulla senza fermare la coda.
            self._current = asyncio.create_task(self._play(self._playing, volume))
            await asyncio.wait({self._current})
            self._playing = self._current = None

    async def _play(self, name: SoundName, volume: int) -> None:
        try:
            data = await asyncio.to_thread(scaled_wav, SOUNDS_DIR / f"{name}.wav", volume)
            code = await self._pipe(data)
            error = None if code == 0 else f"aplay terminato con codice {code}"
        except TimeoutError:
            error = "aplay bloccato"
        except Exception as exc:  # noqa: BLE001 - un guasto audio non deve fermare l'allarme
            error = f"aplay non avviato ({type(exc).__name__})"
        if error and error != self.error:
            _log.warning("Suono %s non riprodotto: %s", name, error)
        self.error = error

    async def _pipe(self, data: bytes) -> int:
        command = [self._program, "-q", "-t", "wav"]
        if device := os.environ.get("STORM_ALSA_DEVICE"):
            command += ["-D", device]
        process = None
        try:
            async with asyncio.timeout(PLAY_TIMEOUT_S):
                process = await asyncio.create_subprocess_exec(
                    *command,
                    "-",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await process.communicate(data)
                return process.returncode
        finally:
            if process is not None and process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                # Un processo fermo nel driver audio può non morire: non lo si aspetta oltre.
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(KILL_TIMEOUT_S):
                        await process.wait()
