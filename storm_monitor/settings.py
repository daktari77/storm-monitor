"""Impostazioni del monitor: modello, lettura e scrittura su file."""

import json
import logging
import os
import tempfile
import threading
from datetime import time
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ISS_NORAD_ID = 25544
_TIME_PATTERN = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"

_log = logging.getLogger(__name__)


class Settings(BaseModel):
    """Impostazioni modificabili dall'interfaccia."""

    # hide_input_in_errors: il testo degli errori non deve riportare le coordinate.
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        allow_inf_nan=False,
        frozen=True,
        hide_input_in_errors=True,
    )

    qth_lat: float | None = Field(None, ge=-90, le=90)
    qth_lon: float | None = Field(None, ge=-180, le=180)
    # Nominativo di stazione, vuoto se non impostato. Riservato: dagli elenchi si risale al titolare.
    callsign: str = Field("", max_length=12, pattern=r"^[A-Z0-9/]*$")
    attention_km: int = Field(50, gt=0)
    alarm_km: int = Field(20, gt=0)
    # Indice europeo oltre il quale l'aria viene evidenziata.
    air_limit: int = Field(60, ge=10, le=200)
    # Terremoti mostrati: magnitudo minima e distanza massima, 0 per tutte.
    quake_min: float = Field(2.0, ge=2, le=7)
    quake_km: int = Field(0, ge=0, le=20000)
    volume: int = Field(80, ge=0, le=100)
    night_sound: bool = True
    night_start: str = Field("23:00", pattern=_TIME_PATTERN)
    night_end: str = Field("07:00", pattern=_TIME_PATTERN)
    satellites: list[Annotated[int, Field(gt=0)]] = [ISS_NORAD_ID]
    notifications: bool = False

    @field_validator("satellites")
    @classmethod
    def _iss_first(cls, value: list[int]) -> list[int]:
        return list(dict.fromkeys([ISS_NORAD_ID, *value]))

    @model_validator(mode="after")
    def _check_consistency(self) -> "Settings":
        if (self.qth_lat is None) != (self.qth_lon is None):
            raise ValueError("qth_lat e qth_lon vanno indicati insieme")
        if self.alarm_km > self.attention_km:
            raise ValueError("alarm_km non può superare attention_km")
        return self


class SettingsStore:
    """Impostazioni correnti, salvate in un file JSON."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self.current = self._load()

    def update(self, changes: dict) -> Settings:
        """Applica le modifiche, le salva e restituisce le nuove impostazioni.

        Solleva ValueError se il risultato non è valido e OSError se la scrittura
        fallisce; in entrambi i casi `current` resta invariato.
        """
        with self._lock:
            new = Settings.model_validate({**self.current.model_dump(), **changes})
            self._write(new)
            self.current = new
            return new

    def _load(self) -> Settings:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return Settings.model_validate(_without_unknown(data))
        except FileNotFoundError:
            return Settings()
        except (OSError, ValueError, RecursionError) as error:
            # Solo il tipo dell'errore: il testo può contenere i valori letti.
            _log.warning(
                "Impostazioni illeggibili (%s): uso i valori predefiniti", type(error).__name__
            )
            self._set_aside()
            return Settings()

    def _set_aside(self) -> None:
        try:
            os.replace(self._path, self._path.with_name(self._path.name + ".corrupt"))
        except OSError as error:
            _log.warning("File guasto non rinominato (%s)", type(error).__name__)

    def _write(self, settings: Settings) -> None:
        write_atomic(self._path, settings.model_dump_json(indent=2))


def _without_unknown(data: object) -> object:
    """Toglie le chiavi sconosciute, per esempio di una versione più recente."""
    if not isinstance(data, dict):
        return data
    unknown = sorted(data.keys() - Settings.model_fields.keys())
    if unknown:
        # Solo i nomi: i valori possono essere riservati.
        _log.warning("Impostazioni sconosciute ignorate: %s", ", ".join(map(ascii, unknown)))
    return {name: value for name, value in data.items() if name in Settings.model_fields}


def write_atomic(path: Path, text: str) -> None:
    """Sostituisce il file in un colpo solo; dopo un errore resta quello precedente."""
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    # mkstemp crea il file con permessi 600.
    fd, temp = tempfile.mkstemp(dir=folder, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise
    _sync_folder(folder)


def _sync_folder(folder: Path) -> None:
    # Il file è già stato sostituito: un errore qui non annulla la modifica,
    # quindi si segnala soltanto, per non lasciare `current` diverso dal disco.
    try:
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as error:
        _log.warning("Sincronizzazione della cartella fallita (%s)", type(error).__name__)


def is_night(settings: Settings, local: time) -> bool:
    """Indica se l'ora locale cade nella fascia notturna (inizio incluso, fine esclusa)."""
    start = time.fromisoformat(settings.night_start)
    end = time.fromisoformat(settings.night_end)
    if start <= end:
        return start <= local < end
    return local >= start or local < end
