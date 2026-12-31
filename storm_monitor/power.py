"""Spegnimento del Raspberry, chiesto a systemd-logind senza diventare root."""

import asyncio
import os

TIMEOUT_S = 8
# L'ultimo argomento, false, esclude richieste di password. Il permesso sta in
# deploy/storm-power.rules.
COMMAND = (
    "busctl",
    "--system",
    "call",
    "org.freedesktop.login1",
    "/org/freedesktop/login1",
    "org.freedesktop.login1.Manager",
    "PowerOff",
    "b",
    "false",
)


class PowerOffRefused(Exception):
    """Spegnimento non riuscito; il messaggio è per la pagina."""


async def power_off() -> None:
    # Acceso solo dall'unità systemd: prove e sviluppo non devono spegnere il computer.
    if os.environ.get("STORM_POWER_OFF") != "1":
        raise PowerOffRefused("Spegnimento disponibile solo sul monitor installato")
    try:
        process = await asyncio.create_subprocess_exec(
            *COMMAND,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        raise PowerOffRefused("Spegnimento non riuscito") from None
    try:
        async with asyncio.timeout(TIMEOUT_S):
            code = await process.wait()
    except TimeoutError:
        process.kill()
        await process.wait()
        raise PowerOffRefused("Spegnimento non riuscito: il sistema non risponde") from None
    if code != 0:
        raise PowerOffRefused("Spegnimento rifiutato dal sistema")
