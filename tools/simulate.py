"""Prova il monitor con eventi finti, senza toccare quello vero.

    .venv/bin/python tools/simulate.py SCENARIO [--port 8138]

Scenari: temporale, terremoto, passaggio, rete. La pagina si apre solo da questo
computer, su http://127.0.0.1:8138/. Impostazioni e stato stanno in una cartella
temporanea; Telegram non riceve nulla e i suoni sono solo scritti nel terminale.

I tempi dell'allarme sono accorciati: il cessato arriva 30 secondi dopo l'ultimo fulmine
invece di 30 minuti. La tendenza confronta intervalli di 10 minuti, quindi qui non compare.
"""

import argparse
import asyncio
import contextlib
import dataclasses
import itertools
import os
import random
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import uvicorn

from storm_monitor.app import Monitor, create_app
from storm_monitor.feeds import Feed
from storm_monitor.geo import destination
from storm_monitor.lightning.alarm import Strike
from storm_monitor.sources.quakes import Quake

QTH = (41.9, 12.5)
SETTINGS = {"qth_lat": QTH[0], "qth_lon": QTH[1], "attention_km": 80, "alarm_km": 40}
SCENARIOS = ("temporale", "terremoto", "passaggio", "rete")
CLEAR_AFTER_S = 30
NORMAL_CLEAR_S = 30 * 60
# Distanza del temporale, un valore al secondo: si avvicina fino a 10 km e se ne va.
STORM_KM = [*range(118, 9, -3), *range(10, 119, 3)]


class SilentPlayer:
    """Scrive i suoni invece di riprodurli."""

    error = None

    def play(self, name: str, volume: int) -> None:
        print(f"SUONO {name}, volume {volume}")

    def stop(self, name: str | None = None) -> None:
        print(f"SUONO fermato: {name or 'tutti'}")


class FakeSource:
    """Fonte di fulmini che segue lo scenario."""

    # Il servizio aggiunge il ritardo ai 30 minuti: negativo, li accorcia.
    delay_s = CLEAR_AFTER_S - NORMAL_CLEAR_S

    def __init__(self, scenario: str) -> None:
        self._scenario = scenario
        self._ok = False

    @property
    def covered_until(self) -> datetime | None:
        return datetime.now(UTC) if self._ok else None

    async def run(self, on_strike, on_status) -> None:
        self._ok = True
        on_status(True)
        if self._scenario in ("temporale", "rete"):
            await asyncio.sleep(5)
            for km in STORM_KM:
                if self._scenario == "rete" and km < 60:
                    self._ok = False
                    on_status(False)
                    print("RETE assente durante l'attenzione")
                    break
                bearing = random.uniform(300, 330)
                on_strike(Strike(*destination(*QTH, bearing, km)))
                await asyncio.sleep(1)
        await asyncio.Event().wait()


def _unplug(feed: Feed) -> None:
    """Ogni richiesta della fonte fallisce come senza rete."""

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("rete assente, simulata", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    refresh = feed.refresh
    feed.refresh = lambda _client: refresh(client)


async def _strong_quake(_client) -> list[Quake]:
    when = datetime.now(UTC) - timedelta(minutes=3)
    return [Quake("simulato", when, *destination(*QTH, 45, 90), 9.0, 4.7, "Terremoto simulato")]


def _bring_forward(monitor: Monitor) -> None:
    """Sposta i passaggi veri in modo che il primo cominci tra quattro minuti."""
    real = monitor.passes.passes_at
    moved: dict[int, tuple] = {}

    def passes_at(place):
        found = real(place)
        if not found:
            return found
        if id(found) not in moved:
            shift = datetime.now(UTC) + timedelta(minutes=4) - found[0].rise
            moved[id(found)] = (
                found,
                [
                    dataclasses.replace(
                        item,
                        rise=item.rise + shift,
                        culmination=item.culmination + shift,
                        set=item.set + shift,
                        track=[(when + shift, *rest) for when, *rest in item.track],
                    )
                    for item in found
                ],
            )
        return moved[id(found)][1]

    monitor.passes.passes_at = passes_at


def prepare(scenario: str, folder: Path):
    """Applicazione pronta per lo scenario, con i dati nella cartella indicata."""
    # Mai il file vero: una prova non deve avvisare nessuno.
    os.environ.pop("STORM_TELEGRAM_FILE", None)
    app = create_app(folder, source=FakeSource(scenario), sound=SilentPlayer())
    monitor: Monitor = app.state.monitor
    monitor.store.update(SETTINGS)
    if scenario == "rete":
        for feed in monitor.feeds.values():
            _unplug(feed)
    elif scenario == "terremoto":
        monitor.feeds["ingv"]._fetch = _strong_quake
    elif scenario == "passaggio":
        _bring_forward(monitor)
    return app


async def _report(app) -> None:
    """Scrive ogni cambio di stato dei fulmini."""
    shown = None
    for second in itertools.count():
        state = app.state.monitor.alarm.state(precise=True)
        if state["display"] != shown:
            shown = state["display"]
            print(f"{second:4d} s  {shown}", flush=True)
        await asyncio.sleep(1)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Prova il monitor con eventi finti.")
    parser.add_argument("scenario", choices=SCENARIOS)
    parser.add_argument("--port", type=int, default=8138)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="storm-simulate-") as folder:
        app = prepare(args.scenario, Path(folder))
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
        )
        print(f"Scenario «{args.scenario}»: http://127.0.0.1:{args.port}/ (Ctrl+C per finire)")
        report = asyncio.create_task(_report(app))
        try:
            await server.serve()
        finally:
            report.cancel()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
