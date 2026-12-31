"""Ricerca delle reti Wi-Fi e connessione, tramite NetworkManager (nmcli).

È l'aiutante `storm-wifi@.service`, l'unico col permesso di cambiare la rete: riceve sul socket
una richiesta JSON su una riga («scan» o «connect») e risponde con una riga. L'app ne è solo il
client (`wifi_client.py`).
"""

import asyncio
import contextlib
import fcntl
import json
import logging
import os
import re
import signal
import sys

from pydantic import BaseModel, ConfigDict, Field, ValidationError

log = logging.getLogger(__name__)

CONNECT_SECONDS = 30
# La sola interfaccia che il monitor gestisce. polkit non sa limitare i permessi
# di NetworkManager a un'interfaccia o a un profilo: il limite sta qui, e il client
# non può scegliere né interfaccia né profilo.
INTERFACE = "wlan0"
# Attesa massima della richiesta sul socket.
REQUEST_SECONDS = 5


class WifiRefused(Exception):
    """L'operazione non si può fare: il messaggio è per chi sta al monitor."""


class WifiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ssid: str = Field(min_length=1, max_length=32, pattern=r"^[^\x00-\x1f]+$")
    password: str = Field(default="", max_length=63, pattern=r"^[ -~]*$")


def _secret_pipe(password: str) -> int:
    """Una pipe già scritta, nel formato di `passwd-file`; rende il lato di lettura."""
    # nmcli interpreta le sequenze con «\\» e toglie gli spazi ai bordi.
    escaped = password.replace("\\", r"\134").replace(" ", r"\040")
    reader, writer = os.pipe()
    try:
        os.write(writer, f"802-11-wireless-security.psk:{escaped}\n".encode())
    finally:
        os.close(writer)
    return reader


async def _nmcli(*arguments: str, password: str | None = None) -> str:
    """Esegue nmcli e ne rende l'uscita.

    La password passa da una pipe: tra gli argomenti la leggerebbe chiunque sul Raspberry.
    """
    pipes: tuple[int, ...] = ()
    if password is not None:
        pipes = (_secret_pipe(password),)
        arguments = (*arguments, "passwd-file", f"/dev/fd/{pipes[0]}")
    try:
        process = await asyncio.create_subprocess_exec(
            "nmcli",
            *arguments,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={**os.environ, "LC_ALL": "C.UTF-8"},
            pass_fds=pipes,
        )
    except OSError as error:
        raise WifiRefused("NetworkManager non è disponibile") from error
    finally:
        for pipe in pipes:
            os.close(pipe)
    try:
        async with asyncio.timeout(CONNECT_SECONDS + 10):
            out, _ = await process.communicate()
    except TimeoutError as error:
        process.kill()
        await process.wait()
        raise WifiRefused("La rete non risponde") from error
    if process.returncode:
        # Solo il codice: il testo di nmcli può contenere nomi di rete.
        log.warning("nmcli %s: uscita %s", " ".join(arguments[:2]), process.returncode)
        raise WifiRefused("NetworkManager ha rifiutato l'operazione")
    return out.decode(errors="replace")


def _fields(line: str) -> list[str]:
    """Campi di una riga di `nmcli -t`, dove «:» e «\\» sono preceduti da «\\»."""
    return [re.sub(r"\\(.)", r"\1", part) for part in re.findall(r"(?:^|:)((?:\\.|[^:\\])*)", line)]


def _security(flags: str) -> str:
    if "802.1X" in flags:
        return "unsupported"
    if "WPA1" in flags or "WPA2" in flags:
        return "psk"
    if "WPA3" in flags:
        return "sae"
    return "open" if flags in ("", "--") else "unsupported"


async def scan() -> list[dict]:
    """Reti visibili, una per nome: prima quella in uso, poi per segnale."""
    out = await _nmcli(
        "-t", "-f", "IN-USE,SIGNAL,SECURITY,SSID",
        "device", "wifi", "list", "ifname", INTERFACE, "--rescan", "yes",
    )  # fmt: skip
    networks: dict[str, dict] = {}
    for line in out.splitlines():
        fields = _fields(line)
        if len(fields) != 4 or not fields[3]:
            continue
        in_use, signal, flags, ssid = fields
        network = {
            "ssid": ssid,
            "signal": int(signal),
            "security": _security(flags),
            "active": in_use == "*",
        }
        best = networks.get(ssid)
        if best is None or (network["active"], network["signal"]) > (
            best["active"],
            best["signal"],
        ):
            networks[ssid] = network
    return sorted(networks.values(), key=lambda n: (not n["active"], -n["signal"]))


async def _active_profile() -> str | None:
    out = await _nmcli("-t", "-f", "UUID,DEVICE", "connection", "show", "--active")
    for line in out.splitlines():
        uuid, _, device = line.partition(":")
        if device == INTERFACE:
            return uuid
    return None


async def _saved_profile(ssid: str, active: str | None) -> str | None:
    """Il profilo già salvato per la rete, quale che sia il suo nome; prima quello in uso."""
    out = await _nmcli("-t", "-f", "UUID,TYPE", "connection", "show")
    wireless = [uuid for uuid, _, kind in (line.partition(":") for line in out.splitlines())
                if kind == "802-11-wireless"]  # fmt: skip
    for uuid in sorted(wireless, key=lambda uuid: uuid != active):
        value = await _nmcli(
            "--escape", "no", "-g", "802-11-wireless.ssid", "connection", "show", "uuid", uuid
        )
        if value.removesuffix("\n") == ssid:
            return uuid
    return None


async def _new_profile(ssid: str, security: str) -> str:
    """Crea il profilo senza password: arriva al collegamento, e NetworkManager la salva."""
    key: tuple[str, ...] = ()
    if security != "open":
        key = ("wifi-sec.key-mgmt", "sae" if security == "sae" else "wpa-psk")
    # Senza collegamento automatico finché non è provato.
    added = await _nmcli(
        "connection", "add", "type", "wifi", "ifname", INTERFACE, "con-name", ssid,
        "ssid", ssid, "autoconnect", "no", *key,
    )  # fmt: skip
    found = re.search(r"\(([0-9a-f-]{36})\)", added)
    if found is None:
        raise WifiRefused("NetworkManager ha dato una risposta inattesa")
    return found[1]


@contextlib.contextmanager
def _one_at_a_time():
    """Ogni richiesta è un processo a sé: il blocco sta su un file, questo sorgente."""
    with open(__file__, "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise WifiRefused("Un collegamento è già in corso") from None
        yield


async def connect(request: WifiRequest) -> None:
    """Collega la rete col profilo già salvato o con uno nuovo.

    Se fallisce torna alla rete di prima; toglie solo il profilo creato qui.
    """
    with _one_at_a_time():
        network = next((n for n in await scan() if n["ssid"] == request.ssid), None)
        if network is None:
            raise WifiRefused("Rete non più visibile")
        security = network["security"]
        if security == "unsupported":
            raise WifiRefused("Tipo di protezione non supportato")
        password = None
        if security != "open":
            if len(request.password) < 8:
                raise WifiRefused("La password ha almeno 8 caratteri")
            password = request.password
        previous = await _active_profile()
        profile = await _saved_profile(request.ssid, previous)
        created = profile is None
        if created:
            profile = await _new_profile(request.ssid, security)
        try:
            await _nmcli(
                "--wait", str(CONNECT_SECONDS), "connection", "up", "uuid", profile,
                "ifname", INTERFACE, password=password,
            )  # fmt: skip
            # Anche se era già salvato: può venire da un tentativo interrotto prima di qui.
            await _nmcli("connection", "modify", "uuid", profile, "connection.autoconnect", "yes")
        except WifiRefused:
            await _restore(profile if created else None, previous)
            raise WifiRefused("Collegamento non riuscito: controlla la password") from None


async def _restore(created: str | None, previous: str | None) -> None:
    steps = [("connection", "delete", "uuid", created)] if created else []
    if previous:
        steps.append(("--wait", str(CONNECT_SECONDS), "connection", "up", "uuid", previous))
    for step in steps:
        try:
            await _nmcli(*step)
        except WifiRefused:
            log.error("Wi-Fi: ripristino della rete precedente non riuscito")


async def handle(line: bytes) -> dict:
    """Esegue una richiesta del client; non riporta mai quello che ha ricevuto."""
    try:
        message = json.loads(line)
        operation = message.pop("op")
        if operation == "scan" and not message:
            return {"networks": await scan()}
        if operation == "connect":
            await connect(WifiRequest(**message))
            return {}
    except WifiRefused as error:
        return {"error": str(error)}
    except (ValueError, TypeError, KeyError, AttributeError, ValidationError):
        pass
    return {"error": "Richiesta non valida"}


def main() -> None:
    logging.basicConfig(format="%(message)s")
    signal.alarm(REQUEST_SECONDS)
    line = sys.stdin.buffer.readline(4096)
    signal.alarm(0)
    reply = asyncio.run(handle(line))
    # Il client può essersene andato: il collegamento o il ripristino sono già conclusi.
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        os.write(sys.stdout.fileno(), json.dumps(reply).encode() + b"\n")


if __name__ == "__main__":
    main()
