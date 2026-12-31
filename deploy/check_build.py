"""Prova una versione appena costruita: importa l'app e la interroga su loopback.

Uso: python check_build.py CARTELLA_DATI [PORTA]. Non scarica fonti e non suona.
"""

import http.client
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

START_TIMEOUT_S = 40


def main() -> int:
    data_dir = Path(sys.argv[1])
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8098
    os.environ["STATE_DIRECTORY"] = str(data_dir)
    os.environ["STORM_ALSA_DEVICE"] = "null"
    os.environ.pop("STORM_TELEGRAM_FILE", None)
    os.environ.pop("STORM_POWER_OFF", None)

    import uvicorn

    from storm_monitor.app import create_app, main_app

    # Il punto d'ingresso vero si crea soltanto: avviarlo scaricherebbe le fonti.
    main_app()
    app = create_app(data_dir, start_feeds=False)

    # Aperta qui, così una porta già occupata da altri è un errore e non un falso successo.
    listener = socket.create_server(("127.0.0.1", port))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
    thread = threading.Thread(target=server.run, args=([listener],), daemon=True)
    thread.start()
    deadline = time.monotonic() + START_TIMEOUT_S
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            print("Il server di prova non è partito", file=sys.stderr)
            return 1
        time.sleep(0.05)

    try:
        for path in ("/", "/api/state", "/static/js/main.js"):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request("GET", path)
            response = connection.getresponse()
            body = response.read()
            connection.close()
            if response.status != 200 or not body:
                print(f"{path}: risposta {response.status}", file=sys.stderr)
                return 1
            if path == "/api/state":
                json.loads(body)
    finally:
        server.should_exit = True
        thread.join(10)
    return 0


if __name__ == "__main__":
    sys.exit(main())
