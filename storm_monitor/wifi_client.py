"""Client dell'aiutante Wi-Fi: il servizio del monitor non ha permessi su NetworkManager."""

import asyncio
import json
import os

from storm_monitor.wifi import WifiRefused

SOCKET = "/run/storm-wifi.sock"
# Deve superare ricerca, collegamento e ritorno alla rete di prima.
REPLY_SECONDS = 240


async def ask(operation: str, **fields: str) -> dict:
    # Solo il servizio installato cambia la rete: chi prova il programma sul proprio PC no.
    if os.environ.get("STORM_WIFI") != "1":
        raise WifiRefused("Configurazione Wi-Fi non abilitata in questa installazione")
    try:
        async with asyncio.timeout(REPLY_SECONDS):
            reader, writer = await asyncio.open_unix_connection(SOCKET, limit=2**20)
            try:
                writer.write(json.dumps({"op": operation, **fields}).encode() + b"\n")
                reply = json.loads(await reader.readline())
            finally:
                writer.close()
    except (OSError, ValueError, TimeoutError) as error:
        raise WifiRefused("Il Wi-Fi è occupato o non disponibile") from error
    if "error" in reply:
        raise WifiRefused(reply["error"])
    return reply
