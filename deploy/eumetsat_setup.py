"""Autorizza il monitor a leggere i fulmini di EUMETSAT, con l'accesso dal browser.

Uso: sudo python3 eumetsat_setup.py
     python3 eumetsat_setup.py --file FILE    salva solo il permesso in FILE, senza root
La password resta nel browser. Codice e permesso non compaiono a schermo né nei processi.
"""

import base64
import getpass
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

from telegram_setup import save

STATE = Path("/var/lib/storm-monitor")
AUTHORIZE_URL = "https://user.eumetsat.int/cas/oidc/oidcAuthorize"
TOKEN_URL = "https://user.eumetsat.int/cas/oauth2.0/accessToken"
# Client pubblico e pagina del codice sono quelli del programma ufficiale `eumdac`.
CLIENT = {"client_id": "api-public-auth-code", "redirect_uri": "https://api.eumetsat.int/cli"}


def login_url(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    query = {
        **CLIENT,
        "response_type": "code",
        "scope": "openid profile email",
        "state": secrets.token_urlsafe(24),
        "code_challenge": base64.urlsafe_b64encode(digest).decode().rstrip("="),
        "code_challenge_method": "S256",
        "response_mode": "fragment",
    }
    return f"{AUTHORIZE_URL}?{urlencode(query)}"


def exchange(code: str, verifier: str) -> str:
    """Scambia il codice con il permesso; in caso di errore esce senza mostrare nulla."""
    form = {**CLIENT, "grant_type": "authorization_code", "code": code, "code_verifier": verifier}
    request = urllib.request.Request(
        TOKEN_URL, data=urlencode(form).encode(), headers={"User-Agent": "storm-monitor/1.0"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            permit = json.load(response)["refresh_token"]
        if isinstance(permit, str) and permit:
            return permit
        reason = "risposta non prevista"
    except urllib.error.HTTPError as exc:
        refused = exc.code in (400, 401)
        reason = "codice scaduto o non valido" if refused else f"risposta HTTP {exc.code}"
    except OSError:
        reason = "EUMETSAT non raggiungibile"
    except (ValueError, KeyError, TypeError):
        reason = "risposta non prevista"
    sys.exit(f"ERRORE: {reason}. Nulla è stato modificato: rilancia e usa subito il codice.")


def main() -> None:
    file = Path(sys.argv[2]) if len(sys.argv) == 3 and sys.argv[1] == "--file" else None
    if file is None and len(sys.argv) > 1:
        sys.exit(__doc__)
    if file is None and os.geteuid() != 0:
        sys.exit("Serve sudo.")
    if file is None and not STATE.is_dir():
        sys.exit("Installa prima Storm Monitor.")
    verifier = secrets.token_urlsafe(64)
    print("1. Apri questo indirizzo nel browser e accedi (anche con Google):\n")
    print(login_url(verifier))
    print("\n2. Nella pagina «CLI Authorization Code» premi «Copy».")
    code = getpass.getpass("3. Incolla qui il codice (non si vede) e premi Invio: ").strip()
    if not code:
        sys.exit("ERRORE: nessun codice. Nulla è stato modificato.")
    data = {"refresh_token": exchange(code, verifier)}
    if file is not None:
        save(file, data)
        print("FATTO: permesso salvato.")
        return
    # Il servizio riscrive il permesso a ogni rinnovo: va fermato durante il cambio.
    subprocess.run(["systemctl", "stop", "storm-monitor"], check=True)
    try:
        target = STATE.resolve() / "eumetsat.json"
        save(target, data)
        shutil.chown(target, "storm", "storm")
    finally:
        subprocess.run(["systemctl", "start", "storm-monitor"], check=True)
    print("FATTO: accesso autorizzato e servizio riavviato.")


if __name__ == "__main__":
    main()
