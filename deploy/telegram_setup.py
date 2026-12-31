"""Collega il bot Telegram: chiede il token, trova la chat e salva le credenziali.

Uso: sudo python3 telegram_setup.py
Il token non compare a schermo, nella cronologia né nell'elenco dei processi.
"""

import getpass
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

TARGET = Path("/etc/storm-monitor/telegram.json")


def ask_telegram(token: str, method: str) -> list | dict:
    """Interroga il bot; in caso di errore esce senza mostrare l'indirizzo."""
    try:
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/{method}", timeout=15
        ) as reply:
            return json.load(reply)["result"]
    except urllib.error.HTTPError as exc:
        reason = "token non valido" if exc.code in (401, 404) else f"risposta HTTP {exc.code}"
    except (OSError, ValueError, KeyError):
        reason = "Telegram non raggiungibile"
    sys.exit(f"ERRORE: {reason}. Nulla è stato modificato.")


def find_chat(updates: list) -> dict | None:
    """Ultima chat privata che ha scritto al bot."""
    chats = [u["message"]["chat"] for u in updates if "message" in u]
    return next((c for c in reversed(chats) if c.get("type") == "private"), None)


def save(target: Path, data: dict) -> None:
    """Scrive il file con permessi 600, sostituendolo in un colpo solo."""
    target.parent.mkdir(mode=0o755, exist_ok=True)
    temporary = target.with_suffix(".new")
    temporary.unlink(missing_ok=True)
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        json.dump(data, file)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(target)


def main() -> None:
    if os.geteuid() != 0:
        sys.exit("Serve sudo.")
    token = getpass.getpass("Incolla il token del bot (non si vede) e premi Invio: ").strip()
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        sys.exit("ERRORE: il token non ha la forma prevista. Nulla è stato modificato.")
    print(f"Bot trovato: @{ask_telegram(token, 'getMe').get('username')}")
    while not (chat := find_chat(ask_telegram(token, "getUpdates"))):
        input("Apri il bot su Telegram, premi Avvia, scrivi «ciao», poi premi Invio qui: ")
    who = " ".join(filter(None, (chat.get("first_name"), chat.get("last_name"))))
    if input(f"Gli avvisi andranno a «{who}». Sei tu? [s/N] ").strip().lower() not in (
        "s",
        "si",
        "sì",
    ):
        sys.exit("Annullato. Nulla è stato modificato.")
    save(TARGET, {"token": token, "chat_id": chat["id"]})
    subprocess.run(["systemctl", "restart", "storm-monitor"], check=True)
    print("FATTO: bot collegato e servizio riavviato.")


if __name__ == "__main__":
    main()
