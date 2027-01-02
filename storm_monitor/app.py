"""Server del monitor: stato, WebSocket, impostazioni e file della pagina."""

import asyncio
import contextlib
import dataclasses
import ipaddress
import json
import logging
import math
import os
import re
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Iterable
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.requests import HTTPConnection

from storm_monitor import wifi, wifi_client
from storm_monitor.feeds import Feed, GridFeed
from storm_monitor.geo import latlon_to_locator
from storm_monitor.lightning.eumetsat import EumetsatSource
from storm_monitor.lightning.service import (
    AlarmService,
    DrillRefused,
    NotificationRefused,
    approximate,
)
from storm_monitor.lightning.source import LightningSource
from storm_monitor.notify import TelegramNotifier, weather_alert_text
from storm_monitor.passes import Pass, PassInputs, PassPlanner, elements_are_old
from storm_monitor.power import PowerOffRefused, power_off
from storm_monitor.propagation import band_conditions
from storm_monitor.settings import ISS_NORAD_ID, SettingsStore, is_night, write_atomic
from storm_monitor.sound import SoundPlayer
from storm_monitor.sources import (
    air_map,
    air_quality,
    aircraft,
    quakes,
    radar_dpc,
    rainviewer,
    satellites,
    space_weather,
    weather,
    weather_alert,
    wind,
)
from storm_monitor.sun import sun_times

STATIC_DIR = Path(__file__).resolve().parent / "static"

HEARTBEAT_S = 5
SEND_TIMEOUT_S = 10
CLOCK_INTERVAL_S = 60
CLOCK_TIMEOUT_S = 10
# Oltre questa età del fotogramma più recente il radar è vecchio: circa 10 minuti
# di ritardo di pubblicazione più tre intervalli di 5 minuti.
RADAR_OLD_AFTER_S = 25 * 60

_LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", re.IGNORECASE)

# Nome mostrato e valori ammessi: gli errori citano il campo, mai il valore ricevuto.
_FIELDS = {
    "qth_lat": ("Latitudine", "da -90 a 90"),
    "qth_lon": ("Longitudine", "da -180 a 180"),
    "callsign": ("Nominativo", "lettere maiuscole, cifre e /, al più 12"),
    "attention_km": ("Soglia di attenzione", "km interi, almeno 1"),
    "alarm_km": ("Soglia di allarme", "km interi, almeno 1"),
    "air_limit": ("Soglia dell'aria", "da 10 a 200"),
    "quake_min": ("Magnitudo minima", "da 2 a 7"),
    "quake_km": ("Distanza dei terremoti", "km interi, 0 per tutte"),
    "volume": ("Volume", "da 0 a 100"),
    "night_sound": ("Suono notturno", "sì o no"),
    "night_start": ("Inizio notte", "ore:minuti"),
    "night_end": ("Fine notte", "ore:minuti"),
    "satellites": ("Satelliti", "numeri NORAD"),
    "notifications": ("Notifiche", "sì o no"),
}
# Vincoli tra più campi, riconosciuti dal primo campo che il modello nomina.
_CONSISTENCY = {
    "qth_lat": "Latitudine e longitudine vanno indicate insieme",
    "alarm_km": "La soglia di allarme non può superare quella di attenzione",
}

_log = logging.getLogger(__name__)


# --- Accesso ------------------------------------------------------------------


def is_local(connection: HTTPConnection) -> bool:
    """Vero se la richiesta nasce sul monitor stesso, da una pagina del monitor.

    Contano solo l'indirizzo del client, Host e Origin: le intestazioni aggiunte
    dai proxy si ignorano. Host e Origin fermano le pagine di altri siti.
    """
    try:
        loopback = ipaddress.ip_address(connection.client.host).is_loopback
    except (AttributeError, ValueError):
        return False
    hosts = connection.headers.getlist("host")
    origins = connection.headers.getlist("origin")
    return (
        loopback
        and len(hosts) == 1
        and _LOCAL_HOST.fullmatch(hosts[0]) is not None
        and all(_LOCAL_HOST.fullmatch(_origin_host(origin)) for origin in origins)
    )


def _origin_host(origin: str) -> str:
    """Host e porta di un Origin http(s); stringa vuota se non è riconoscibile."""
    scheme, _, host = origin.partition("://")
    return host if scheme.lower() in ("http", "https") else ""


def _same_origin(websocket: WebSocket) -> bool:
    host = websocket.headers.get("host", "").lower()
    origins = websocket.headers.getlist("origin")
    return all(host and _origin_host(origin).lower() == host for origin in origins)


def local_only(request: Request) -> None:
    """Dipendenza delle rotte che modificano: solo dal monitor e solo JSON."""
    if not is_local(request):
        raise HTTPException(403, "Modifica consentita solo dal monitor")
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(415, "La richiesta deve essere in formato JSON")


# --- Errori di validazione ----------------------------------------------------


def _describe_errors(errors: Iterable[dict]) -> str:
    """Messaggi brevi che nominano i campi, senza i valori ricevuti."""
    messages = []
    for error in errors:
        name = next((part for part in error["loc"] if part in _FIELDS), None)
        if name:
            label, allowed = _FIELDS[name]
            messages.append(f"{label}: valore non valido ({allowed})")
        elif error["type"] == "extra_forbidden":
            messages.append("Campo sconosciuto")
        else:
            known = (text for field, text in _CONSISTENCY.items() if field in error["msg"])
            messages.append(next(known, "Richiesta non valida"))
    return "; ".join(dict.fromkeys(messages))


async def _on_validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
    return JSONResponse({"detail": _describe_errors(error.errors())}, 422)


# --- Stato --------------------------------------------------------------------


def utc_now() -> datetime:
    return datetime.now(UTC)


def _radar_is_old(time_ms: int) -> bool:
    return utc_now().timestamp() - time_ms / 1000 > RADAR_OLD_AFTER_S


def _plain(value: object) -> object:
    """Riduce un valore a tipi JSON; i numeri non finiti diventano None."""
    if dataclasses.is_dataclass(value):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _pass_view(item: Pass) -> dict:
    """Passaggio per la pagina; nella traccia le ore sono in millisecondi, per brevità."""
    values = {field.name: getattr(item, field.name) for field in dataclasses.fields(item)}
    values["track"] = [
        (round(when.timestamp() * 1000), round(azimuth, 2), round(elevation, 2), round(speed, 3))
        for when, azimuth, elevation, speed in item.track
    ]
    return values


def _passes_json(reply: dict) -> str:
    """Risposta di /api/passes in JSON; con molti satelliti è lunga: va fatta in un thread.

    I passaggi si convertono uno per volta: json.dumps non cede il passo agli altri
    thread finché non ha finito.
    """
    head = json.dumps(_plain({**reply, "passes": []}), allow_nan=False)
    passes = ", ".join(
        json.dumps(_plain(_pass_view(item)), allow_nan=False) for item in reply["passes"]
    )
    return f"{head.removesuffix(']}')}{passes}]}}"


async def read_clock_synced() -> bool | None:
    """Chiede a systemd se l'ora è sincronizzata; None se non si può sapere."""
    process = None
    try:
        async with asyncio.timeout(CLOCK_TIMEOUT_S):
            process = await asyncio.create_subprocess_exec(
                "timedatectl",
                "show",
                "-p",
                "NTPSynchronized",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            output, _ = await process.communicate()
    except (OSError, TimeoutError):
        return None
    finally:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()
    return {b"NTPSynchronized=yes": True, b"NTPSynchronized=no": False}.get(output.strip())


def terminate_process() -> None:
    """Chiude subito il processo con un errore: systemd lo riavvia."""
    logging.shutdown()
    os._exit(1)


def _describe(error: BaseException) -> str:
    """Tipo e punto dell'errore; mai il testo, che può contenere coordinate o segreti."""
    trace = error.__traceback__
    while trace is not None and trace.tb_next is not None:
        trace = trace.tb_next
    if trace is None:
        return type(error).__name__
    file = Path(trace.tb_frame.f_code.co_filename).name
    return f"{type(error).__name__}, {file}:{trace.tb_lineno}"


def _read_alert_sent(path: Path) -> str | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, str) else None


class Monitor:
    """Dati correnti del monitor e invio ai client collegati."""

    def __init__(
        self,
        data_dir: Path,
        source: LightningSource | None = None,
        sound: SoundPlayer | None = None,
        terminate: Callable[[], None] = terminate_process,
    ) -> None:
        self._terminate = terminate
        self.store = SettingsStore(data_dir / "settings.json")
        telegram_file = os.environ.get("STORM_TELEGRAM_FILE")
        self._telegram_client = httpx.AsyncClient()
        self._lightning_client = httpx.AsyncClient()
        self._aircraft_client = httpx.AsyncClient()
        self.aircraft = aircraft.AircraftSource(self._aircraft_client, self.weather_place)
        self.alarm = AlarmService(
            self.store,
            source
            or EumetsatSource(
                data_dir / "eumetsat.json", self._lightning_client, watched=self._watched
            ),
            sound or SoundPlayer(),
            TelegramNotifier(Path(telegram_file) if telegram_file else None, self._telegram_client),
            data_dir / "alarm.json",
            on_change=self.notify,
        )
        self.clock_synced: bool | None = None
        self.listeners: set[asyncio.Event] = set()
        self.radar_history = radar_dpc.RadarHistory()
        dpc = radar_dpc.DpcRadar(self.radar_history)
        self._weather = weather.WeatherSource(self.weather_place)
        self._air = air_quality.AirSource(self.weather_place)
        self.feeds: dict[str, Feed] = {
            feed.name: feed
            for feed in (
                Feed("ingv", quakes.INGV_INTERVAL_S, quakes.fetch_ingv),
                Feed("usgs", quakes.USGS_INTERVAL_S, quakes.fetch_usgs),
                *(
                    Feed(name, interval_s, fetch, clock_ok=lambda: self.clock_synced is True)
                    for name, interval_s, fetch in (
                        ("wwv", space_weather.WWV_INTERVAL_S, space_weather.fetch_wwv),
                        ("xray", space_weather.XRAY_INTERVAL_S, space_weather.fetch_xray),
                        (
                            "kp_forecast",
                            space_weather.KP_FORECAST_INTERVAL_S,
                            space_weather.fetch_kp_forecast,
                        ),
                        ("ssn", space_weather.SSN_INTERVAL_S, space_weather.fetch_ssn),
                        ("weather", weather.INTERVAL_S, self._weather.fetch),
                        ("air", air_quality.INTERVAL_S, self._air.fetch),
                    )
                ),
                GridFeed(
                    "air_map",
                    air_map.INTERVAL_S,
                    air_map.fetch_air_map,
                    clock_ok=lambda: self.clock_synced is True,
                ),
                GridFeed(
                    "wind",
                    wind.INTERVAL_S,
                    wind.fetch_wind,
                    clock_ok=lambda: self.clock_synced is True,
                ),
                Feed("dpc", radar_dpc.INTERVAL_S, dpc.fetch),
                Feed("weather_alert", weather_alert.INTERVAL_S, weather_alert.AlertSource().fetch),
                Feed("rainviewer", rainviewer.INTERVAL_S, rainviewer.fetch_rainviewer),
                satellites.ElementsFeed(data_dir / "elements.json"),
                satellites.TransmittersFeed(
                    data_dir / "transmitters.json", lambda: self.store.current.satellites
                ),
            )
        }
        self.passes = PassPlanner(self._pass_inputs, self.notify)
        # Ultimo bollettino di allerta arrivato sul telefono: un solo messaggio per ciascuno.
        self._alert_file = data_dir / "weather_alert.json"
        self._alert_sent = _read_alert_sent(self._alert_file)
        self._alert_retry_at = -math.inf
        # Ultima risposta di /api/passes e suo testo: una per il monitor, una per la LAN.
        self._passes_text: dict[bool, tuple[dict, str]] = {}
        self._passes_locks = {True: asyncio.Lock(), False: asyncio.Lock()}

    def air_map_view(self) -> dict | None:
        """Mappa dell'aria da mostrare; None se manca o è vecchia."""
        feed = self.feeds["air_map"]
        if feed.value is None or feed.stale:
            return None
        return {
            "time": feed.value.time,
            "url": f"/api/air/{feed.value.time_ms}.png",
            "bounds": air_map.BOUNDS,
            "scale": air_map.SCALE,
        }

    def wind_view(self) -> dict | None:
        """Vento da mostrare sulla mappa; None se manca o è vecchio."""
        feed = self.feeds["wind"]
        if feed.value is None or feed.stale:
            return None
        return {
            "time": feed.value.time,
            "bounds": wind.BOUNDS,
            "rows": len(wind.LATS),
            "columns": len(wind.LONS),
            "vectors": feed.value.vectors,
        }

    def radar_provider(self) -> str | None:
        """Chi fornisce il radar per la posizione attuale; None se nessuno.

        La Protezione Civile vale se è aggiornata e ha il dato sul QTH (o il
        QTH manca); altrimenti RainViewer, se ha fotogrammi. Se il prodotto
        della Protezione Civile è vecchio e RainViewer ne ha uno più recente,
        vale RainViewer.
        """
        settings = self.store.current
        newest = self.radar_history.newest()
        reserve = self.feeds["rainviewer"].value
        if (
            newest
            and not self.feeds["dpc"].stale
            and (settings.qth_lat is None or newest.has_data(settings.qth_lat, settings.qth_lon))
        ):
            latest = self.radar_history.times()[-1]
            if reserve and _radar_is_old(latest) and reserve[-1][0].timestamp() * 1000 > latest:
                return "rainviewer"
            return "dpc"
        return "rainviewer" if reserve else None

    def radar_frames(self, provider: str | None) -> list[tuple[int, dict]]:
        """Fotogrammi del fornitore: ora in millisecondi e dati per la pagina."""
        if provider == "dpc":
            return [
                (
                    time_ms,
                    {
                        "time": datetime.fromtimestamp(time_ms / 1000, UTC),
                        "url": f"/api/radar/{time_ms}.png",
                        "bounds": self.radar_history.get(time_ms).bounds,
                    },
                )
                for time_ms in self.radar_history.times()
            ]
        if provider == "rainviewer":
            return [
                (int(when.timestamp() * 1000), {"time": when, "url": url})
                for when, url in self.feeds["rainviewer"].value[-rainviewer.FRAMES :]
            ]
        return []

    def radar(self) -> dict:
        provider = self.radar_provider()
        frames = self.radar_frames(provider)
        return {
            "provider": provider,
            "old": bool(frames) and _radar_is_old(frames[-1][0]),
            "frames": [frame for _, frame in frames],
            # I colori di RainViewer non corrispondono a questa scala.
            "scale": [] if provider == "rainviewer" else radar_dpc.SCALE,
            "max_native_zoom": rainviewer.MAX_ZOOM,
        }

    def weather_place(self) -> tuple[float, float] | None:
        """A Open-Meteo basta la posizione approssimata."""
        return self._place(precise=False)

    def _watched(self) -> tuple[float, float, float] | None:
        """Posizione e soglia più larga: la fonte dei fulmini deve coprirle per intero."""
        place = self._place(precise=True)
        return None if place is None else (*place, self.store.current.attention_km)

    def _place(self, *, precise: bool) -> tuple[float, float] | None:
        """Posizione per i passaggi: dalla LAN solo quella approssimata."""
        settings = self.store.current
        if settings.qth_lat is None or settings.qth_lon is None:
            return None
        place = (settings.qth_lat, settings.qth_lon)
        return place if precise else approximate(place)

    def _pass_inputs(self) -> PassInputs | None:
        """Da cosa calcolare; None finché mancano gli elementi.

        Senza posizione non ci sono passaggi, ma la traccia della ISS sì.
        """
        elements = self.feeds["celestrak"].value
        if elements is None:
            return None
        followed = {n: elements[n] for n in self.store.current.satellites if n in elements}
        # Le due posizioni possono coincidere: il calcolo si fa una volta sola.
        places = dict.fromkeys((self._place(precise=True), self._place(precise=False)))
        return PassInputs(tuple(place for place in places if place), followed)

    def iss(self) -> dict:
        """Traccia a terra della ISS; non dipende dalla posizione, quindi è per tutti."""
        elements = (self.feeds["celestrak"].value or {}).get(ISS_NORAD_ID)
        return {
            "track": self.passes.iss_track if elements else [],
            "elements_old": elements is not None and elements_are_old(elements, utc_now()),
        }

    def _satellite(self, norad_id: int) -> dict:
        """Nome di un satellite e presenza dei suoi elementi orbitali."""
        item = (self.feeds["celestrak"].value or {}).get(norad_id)
        unknown = "ISS (ZARYA)" if norad_id == ISS_NORAD_ID else f"NORAD {norad_id}"
        return {
            "norad_id": norad_id,
            "name": item["OBJECT_NAME"] if item else unknown,
            "available": item is not None,
        }

    def satellite_group(self) -> list[dict]:
        """Satelliti tra cui scegliere, per nome; anche i seguiti che mancano dal gruppo."""
        known = {*(self.feeds["celestrak"].value or {}), *self.store.current.satellites}
        return sorted(map(self._satellite, known), key=lambda item: item["name"].casefold())

    def satellite_passes(self, *, precise: bool) -> dict:
        """Satelliti seguiti e loro passaggi, visti dal QTH o dalla posizione approssimata."""
        elements = self.feeds["celestrak"].value
        transmitters = self.feeds["satnogs"].value
        now = utc_now()
        followed = []
        for norad_id in self.store.current.satellites:
            item = self._satellite(norad_id)
            item["elements_old"] = item["available"] and elements_are_old(elements[norad_id], now)
            item["transmitters"] = transmitters.get(norad_id, [])
            followed.append(item)

        place = self._place(precise=precise)
        available = {item["norad_id"] for item in followed if item["available"]}
        passes = self.passes.passes_at(place) if place and elements is not None else None
        if place is None:
            status = "no_qth"
        elif elements is None:
            status = "no_elements"
        elif passes is None or not available <= self.passes.computed:
            status = "computing"
        else:
            status = "ready"
        return {
            "status": status,
            "elements_old": any(item["elements_old"] for item in followed),
            "satellites": followed,
            "passes": [item for item in passes or [] if item.norad_id in available],
        }

    async def passes_text(self, *, precise: bool) -> str:
        """Risposta di /api/passes; si riscrive, in un thread, solo se è cambiata."""
        async with self._passes_locks[precise]:
            reply = self.satellite_passes(precise=precise)
            # Finché il calcolo è lo stesso i passaggi sono gli stessi oggetti: il
            # confronto non guarda dentro le tracce.
            known = self._passes_text.get(precise)
            if known and known[0] == reply:
                return known[1]
            text = await asyncio.to_thread(_passes_json, reply)
            self._passes_text[precise] = reply, text
            return text

    def state(self, *, precise: bool) -> dict:
        """Stato completo; senza `precise` posizione approssimata e niente nominativo."""
        now = datetime.now(UTC)
        settings = self.store.current
        shown = settings.model_dump()
        if not precise:
            shown["callsign"] = ""
        locator = None
        if settings.qth_lat is not None and settings.qth_lon is not None:
            locator = latlon_to_locator(settings.qth_lat, settings.qth_lon)
            if not precise:
                locator = locator[:4]
                shown["qth_lat"], shown["qth_lon"] = approximate(
                    (settings.qth_lat, settings.qth_lon)
                )
        value = {name: feed.value for name, feed in self.feeds.items()}
        space = space_weather.build_space_weather(
            value["wwv"], value["xray"], value["kp_forecast"], value["ssn"]
        )
        merged = quakes.merge_quakes(value["ingv"] or [], value["usgs"] or [], now)
        place = self._place(precise=precise)
        located = quakes.locate(merged, place)
        # Dati vecchi o di un altro luogo ingannerebbero: meglio nessuno.
        current = self._weather.is_current() and not self.feeds["weather"].stale
        local = value["weather"] if current else None
        air_current = self._air.is_current() and not self.feeds["air"].stale
        provider = self.radar_provider()
        frames = self.radar_frames(provider)
        return {
            "server_time": now,
            "clock_synced": self.clock_synced,
            "night": is_night(settings, now.astimezone().time()),
            "editable": precise,
            "settings": shown,
            "locator": locator,
            "lightning": self.alarm.state(precise=precise),
            # Solo il segnale di cambiamento: i fotogrammi si chiedono a /api/radar.
            "radar": {
                "provider": provider,
                "latest": frames[-1][0] if frames else None,
                "frames": len(frames),
                # Cambia col solo passare del tempo: la pagina lo riceve col battito.
                "old": bool(frames) and _radar_is_old(frames[-1][0]),
            },
            # Solo il segnale di cambiamento: i passaggi si chiedono a /api/passes.
            "passes": {"version": self.passes.version},
            "quakes": quakes.filter_quakes(located, settings.quake_min, settings.quake_km),
            "sun": place and sun_times(*place, now.astimezone().date()),
            "quake_notice": quakes.strong_quake(located, now),
            "space_weather": space,
            "pressure": local and local.pressure,
            "outlook": local and local.outlook(now),
            "forecast": local and local.forecast(now),
            "air": value["air"] if air_current else None,
            "weather_alert": self.weather_alert_view(precise=precise, now=now),
            "air_map": self.air_map_view(),
            "wind": self.wind_view(),
            # Da un bollettino vecchio non si ricava una stima per adesso.
            "bands": None
            if self.feeds["wwv"].updated_at and self.feeds["wwv"].stale
            else band_conditions(space.sfi, space.k_index),
            "feeds": {
                name: {
                    "updated_at": feed.updated_at,
                    "data_at": feed.data_at,
                    "stale": feed.stale,
                    "error": feed.error,
                }
                for name, feed in self.feeds.items()
            },
        }

    def render(self, *, precise: bool) -> str:
        """Stato in formato JSON."""
        return json.dumps(_plain(self.state(precise=precise)), allow_nan=False)

    def weather_alert_view(self, *, precise: bool, now: datetime) -> dict | None:
        feed = self.feeds["weather_alert"]
        place = self._place(precise=precise)
        return weather_alert.view(feed.value, place, now.astimezone().date(), stale=feed.stale)

    def _announce_weather_alert(self) -> None:
        """Avvisa il telefono di un'allerta arancione o rossa; se non arriva, riprova più tardi."""
        now = time.monotonic()
        if now < self._alert_retry_at or self.feeds["weather_alert"].stale:
            return
        alert = self.weather_alert_view(precise=True, now=utc_now())
        if not alert or alert["level"] not in ("orange", "red"):
            return
        issued = alert["issued"]
        if issued == self._alert_sent:
            return

        async def done(delivered: bool) -> None:
            if delivered:
                self._alert_sent = issued
                await asyncio.to_thread(write_atomic, self._alert_file, json.dumps(issued))

        if self.alarm.send_notice(weather_alert_text(alert), done):
            self._alert_retry_at = now + weather_alert.INTERVAL_S

    def _feed_changed(self) -> None:
        self.passes.wake()
        self.notify()
        self._announce_weather_alert()

    def notify(self) -> None:
        """Segnala un cambiamento: ogni client riceve lo stato appena può."""
        for listener in self.listeners:
            listener.set()

    async def stream(self, websocket: WebSocket, *, precise: bool) -> None:
        """Invia lo stato a un client finché resta collegato.

        Ogni client ha il proprio ciclo: se è lento salta gli stati intermedi e,
        se non riceve entro SEND_TIMEOUT_S, viene scollegato.
        """
        wake = asyncio.Event()
        reader = asyncio.create_task(_until_disconnected(websocket))
        reader.add_done_callback(lambda _: wake.set())
        self.listeners.add(wake)
        try:
            while not reader.done():
                wake.clear()
                try:
                    text = self.render(precise=precise)
                except Exception as error:  # noqa: BLE001
                    # Il guasto è del monitor, non del client: nessuna pagina avrebbe più dati.
                    self._fail("Preparazione dello stato", _describe(error))
                    return
                async with asyncio.timeout(SEND_TIMEOUT_S):
                    await websocket.send_text(text)
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(HEARTBEAT_S):
                        await wake.wait()
        except TimeoutError:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(SEND_TIMEOUT_S):
                    await websocket.close(1011)
        except (RuntimeError, OSError, WebSocketDisconnect):
            pass  # Client già scollegato.
        finally:
            self.listeners.discard(wake)
            reader.cancel()

    async def watch_clock(self) -> None:
        """Aggiorna `clock_synced` finché il task non viene annullato."""
        while True:
            synced = await read_clock_synced()
            if synced != self.clock_synced:
                self.clock_synced = synced
                self.notify()
            await asyncio.sleep(CLOCK_INTERVAL_S)

    def _fail(self, what: str, why: str) -> None:
        _log.error("%s terminata (%s): il processo si chiude", what, why)
        self._terminate()

    def _start(self, name: str, work: Coroutine[None, None, None]) -> asyncio.Task[None]:
        """Avvia un'attività che deve durare quanto il servizio."""
        task = asyncio.create_task(work, name=name)
        task.add_done_callback(self._task_ended)
        return task

    def _task_ended(self, task: asyncio.Task[None]) -> None:
        if task.cancelled():
            # Annullata dall'arresto; un annullamento che nessuno ha chiesto è un guasto.
            if not task.cancelling():
                self._fail(f"Attività {task.get_name()}", "annullata")
        elif not task.cancelling():
            error = task.exception()
            self._fail(f"Attività {task.get_name()}", _describe(error) if error else "fine")

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """Tiene attivi l'allarme, le fonti, i passaggi e il controllo dell'ora."""
        async with (
            self._telegram_client,
            self._lightning_client,
            self._aircraft_client,
            httpx.AsyncClient() as client,
        ):
            tasks = [
                self._start(f"fonte {feed.name}", feed.run(client, self._feed_changed))
                for feed in self.feeds.values()
            ]
            tasks.append(self._start("passaggi", self.passes.run()))
            tasks.append(self._start("orologio", self.watch_clock()))
            tasks.append(self._start("allarme", self.alarm.run()))
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)


async def _until_disconnected(websocket: WebSocket) -> None:
    """Legge e scarta i messaggi del client, per accorgersi della chiusura."""
    while (await websocket.receive())["type"] != "websocket.disconnect":
        pass


# --- Applicazione -------------------------------------------------------------


class _PageFiles(StaticFiles):
    """File statici che il browser ricontrolla, così un aggiornamento si vede subito."""

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


async def _json_object(request: Request) -> dict:
    try:
        body = json.loads(await request.body())
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise HTTPException(422, "Richiesta non leggibile")
    return body


def create_app(
    data_dir: Path,
    start_feeds: bool = True,
    *,
    source: LightningSource | None = None,
    sound: SoundPlayer | None = None,
    terminate: Callable[[], None] = terminate_process,
) -> FastAPI:
    """Crea l'applicazione; `start_feeds=False` non tocca la rete (per i test)."""
    monitor = Monitor(data_dir, source, sound, terminate)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if start_feeds:
            async with monitor.running():
                yield
        else:
            yield

    # Le pagine di documentazione automatica caricherebbero file da una CDN.
    app = FastAPI(
        title="Storm Monitor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.monitor = monitor
    app.add_exception_handler(RequestValidationError, _on_validation_error)

    @app.get("/api/state")
    async def get_state(request: Request) -> Response:
        return Response(
            monitor.render(precise=is_local(request)),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/radar")
    async def get_radar() -> Response:
        return Response(
            json.dumps(_plain(monitor.radar()), allow_nan=False),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/radar/{time_ms:int}.png")
    async def get_radar_frame(time_ms: int) -> Response:
        frame = monitor.radar_history.get(time_ms)
        if frame is None:
            raise HTTPException(404, "Fotogramma non disponibile")
        # Un fotogramma non cambia mai.
        cache = "public, max-age=31536000, immutable"
        return Response(frame.png, media_type="image/png", headers={"Cache-Control": cache})

    @app.get("/api/air/{time_ms:int}.png")
    async def get_air_map(time_ms: int) -> Response:
        shown = monitor.feeds["air_map"].value
        if shown is None or shown.time_ms != time_ms:
            raise HTTPException(404, "Mappa dell'aria non disponibile")
        # Il modello può ricalcolare la stessa ora: niente copie nel browser.
        return Response(shown.png, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.get("/api/aircraft")
    async def get_aircraft() -> JSONResponse:
        return JSONResponse(
            _plain(await monitor.aircraft.view()), headers={"Cache-Control": "no-store"}
        )

    @app.get("/api/satellites")
    async def get_satellites() -> Response:
        return Response(
            json.dumps({"satellites": monitor.satellite_group()}),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/passes")
    async def get_passes(request: Request) -> Response:
        return Response(
            await monitor.passes_text(precise=is_local(request)),
            media_type="application/json",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/iss")
    async def get_iss() -> JSONResponse:
        return JSONResponse(_plain(monitor.iss()), headers={"Cache-Control": "no-store"})

    @app.put("/api/settings", dependencies=[Depends(local_only)])
    async def put_settings(request: Request) -> dict:
        changes = await _json_object(request)
        place = monitor.weather_place()
        try:
            settings = await asyncio.to_thread(monitor.store.update, changes)
        except ValidationError as error:
            details = error.errors(include_url=False, include_context=False, include_input=False)
            raise HTTPException(422, _describe_errors(details)) from None
        except OSError as error:
            _log.error("Impostazioni non salvate (%s)", type(error).__name__)
            raise HTTPException(500, "Impostazioni non salvate: errore di scrittura") from None
        monitor.alarm.settings_changed()
        monitor.passes.wake()
        if monitor.weather_place() != place:
            monitor.feeds["weather"].wake()
            monitor.feeds["air"].wake()
        monitor.notify()
        return settings.model_dump()

    @app.post("/api/alarm/silence", dependencies=[Depends(local_only)])
    async def silence_alarm(request: Request) -> dict:
        alarm_id = (await _json_object(request)).get("id")
        if not monitor.alarm.silence(alarm_id):
            raise HTTPException(409, "Nessun allarme da silenziare")
        return {}

    @app.post("/api/alarm/test", dependencies=[Depends(local_only)])
    async def test_alarm() -> dict:
        try:
            await monitor.alarm.test()
        except DrillRefused as error:
            raise HTTPException(409, str(error)) from None
        return {}

    @app.post("/api/notify/test", dependencies=[Depends(local_only)])
    async def test_notification() -> dict:
        try:
            monitor.alarm.test_notification()
        except NotificationRefused as error:
            raise HTTPException(409, str(error)) from None
        return {}

    @app.post("/api/power-off", dependencies=[Depends(local_only)])
    async def post_power_off() -> dict:
        try:
            await power_off()
        except PowerOffRefused as error:
            raise HTTPException(409, str(error)) from None
        return {}

    @app.post("/api/wifi/scan", dependencies=[Depends(local_only)])
    async def post_wifi_scan() -> dict:
        try:
            return await wifi_client.ask("scan")
        except wifi.WifiRefused as error:
            raise HTTPException(409, str(error)) from None

    @app.post("/api/wifi/connect", dependencies=[Depends(local_only)])
    async def post_wifi_connect(request: wifi.WifiRequest) -> dict:
        try:
            await wifi_client.ask("connect", **request.model_dump())
        except wifi.WifiRefused as error:
            raise HTTPException(409, str(error)) from None
        # Senza rete l'attesa fra i tentativi può essere salita a 15 minuti.
        for feed in monitor.feeds.values():
            if feed.error:
                feed.wake()
        monitor.aircraft.wake()
        return {}

    @app.websocket("/ws")
    async def websocket_state(websocket: WebSocket) -> None:
        if not _same_origin(websocket):
            await websocket.close(1008)
            return
        await websocket.accept()
        await monitor.stream(websocket, precise=is_local(websocket))

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", _PageFiles(directory=STATIC_DIR), name="static")
    return app


def main_app() -> FastAPI:
    """Applicazione per uvicorn; i dati stanno nella cartella indicata da systemd."""
    # STATE_DIRECTORY può elencare più cartelle separate da due punti.
    folder = os.environ.get("STATE_DIRECTORY", "").partition(":")[0]
    return create_app(Path(folder or "data"))
