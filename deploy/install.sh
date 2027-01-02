#!/usr/bin/env bash
# Installa o aggiorna Storm Monitor da questa cartella dei sorgenti. Ripetibile.
#   sudo bash deploy/install.sh              installa o aggiorna
#   sudo bash deploy/install.sh --headless   senza schermo: pagina solo dal browser di un altro computer
#   sudo bash deploy/install.sh --screen     di nuovo con lo schermo
#   sudo bash deploy/install.sh --rollback   torna alla versione precedente
#   bash deploy/install.sh --check DIR       costruisce e prova in DIR, senza root
# Non tocca le impostazioni (/var/lib/storm-monitor) né il contenuto di /etc/storm-monitor.
set -Eeuo pipefail
export LC_ALL=C.UTF-8
umask 022

SOURCE=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)
PREFIX=/opt/storm-monitor
UNIT_DIR=/etc/systemd/system
POWER_RULES=/etc/polkit-1/rules.d/50-storm-monitor.rules
SYSTEMCTL=systemctl
PORT=8080
CHECK_PORT=8098
HEALTH_TIMEOUT_S=90
STABLE_S=6
MIN_FREE_MB=1000
PACKAGES=(python3-venv ca-certificates curl alsa-utils polkitd)
SCREEN_PACKAGES=(cage chromium chromium-sandbox wlr-randr fonts-dejavu-core)
HEADLESS=

# Solo per i test: tutto sotto una cartella, senza root, pacchetti, utenti e systemd vero.
TEST_DIR=${STORM_TEST_DIR:-}
if [[ -n $TEST_DIR ]]; then
  PREFIX=$TEST_DIR/opt/storm-monitor
  UNIT_DIR=$TEST_DIR/units
  POWER_RULES=$TEST_DIR/polkit/50-storm-monitor.rules
  SYSTEMCTL=$TEST_DIR/systemctl
  PORT=${STORM_TEST_PORT:-8097}
  HEALTH_TIMEOUT_S=${STORM_TEST_TIMEOUT:-20}
  STABLE_S=0.3
fi
NEW=$PREFIX.new
PREV=$PREFIX.prev

# Se la connessione SSH è caduta non c'è più nessuno a leggere: non è un errore.
say() { printf '%s\n' "$*" 2>/dev/null || true; }
warn() { printf '%s\n' "$*" >&2 2>/dev/null || true; }
die() { warn "ERRORE: $*"; exit 1; }
trap 'warn "ERRORE alla riga $LINENO: $BASH_COMMAND"' ERR

# --- Controlli e preparazione del sistema ---------------------------------------

existing_parent() {
  local path=$1
  while [[ ! -d $path ]]; do path=$(dirname "$path"); done
  printf '%s\n' "$path"
}

check_system() {
  [[ $(uname -m) == aarch64 && $(dpkg --print-architecture) == arm64 ]] \
    || die "serve un sistema a 64 bit (arm64)"
  command -v python3 >/dev/null || die "manca python3"
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 13))' \
    || die "serve Python 3.13 o successivo, trovato $(python3 -V)"
  local file free
  for file in storm_monitor/app.py deploy/requirements.lock deploy/check_build.py \
    deploy/kiosk.sh deploy/storm-monitor.service deploy/storm-kiosk.service; do
    [[ -f $SOURCE/$file ]] || die "sorgenti incompleti: manca $file"
  done
  free=$(df --output=avail -BM "$(existing_parent "$PREFIX")" | tail -n 1 | tr -dc '0-9')
  ((free >= MIN_FREE_MB)) || die "spazio insufficiente: ${free} MB liberi, ne servono $MIN_FREE_MB"
}

# Un altro programma sulla porta renderebbe falso il controllo finale.
check_port() {
  "$SYSTEMCTL" is-active --quiet storm-monitor.service && return 0
  [[ -z $(ss -Hltn "sport = :$PORT") ]] || die "la porta $PORT è già usata da un altro programma"
}

install_packages() {
  local package missing=()
  [[ -n $HEADLESS ]] || PACKAGES+=("${SCREEN_PACKAGES[@]}")
  for package in "${PACKAGES[@]}"; do
    [[ $(dpkg-query -Wf '${db:Status-Status}' "$package" 2>/dev/null) == installed ]] \
      || missing+=("$package")
  done
  ((${#missing[@]})) || { say "Pacchetti di sistema: già presenti"; return 0; }
  say "Installo i pacchetti mancanti: ${missing[*]}"
  export DEBIAN_FRONTEND=noninteractive
  apt-get -q update || die "elenco dei pacchetti non aggiornato: controllare la rete"
  apt-get -qy install --no-install-recommends "${missing[@]}" || die "pacchetti non installati"
}

create_users() {
  local user
  for user in storm storm-kiosk storm-wifi; do
    getent passwd "$user" >/dev/null && continue
    say "Creo l'utente $user"
    useradd --system --user-group --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin "$user" || die "utente $user non creato"
  done
  [[ -d /etc/storm-monitor ]] || install -d -m 0750 /etc/storm-monitor
}

# --- Costruzione e prova ----------------------------------------------------------

# Costruisce in $1 una versione destinata a vivere in $2.
build() {
  local tree=$1 final=$2
  rm -rf "$tree"
  mkdir -p "$tree"
  cp -r "$SOURCE/storm_monitor" "$SOURCE/deploy" "$tree/"
  find "$tree" -name __pycache__ -type d -prune -exec rm -rf {} +
  python3 -m venv "$tree/venv"
  # Solo PyPI con impronte: la configurazione di sistema aggiungerebbe piwheels.
  PIP_CONFIG_FILE=/dev/null "$tree/venv/bin/python" -m pip install --quiet \
    --disable-pip-version-check --root-user-action=ignore --no-cache-dir --no-compile \
    --index-url https://pypi.org/simple --only-binary :all: --no-deps --require-hashes \
    -r "$tree/deploy/requirements.lock"
  # Il venv cambierà cartella. L'interprete funziona ovunque; gli altri comandi hanno
  # il percorso provvisorio nella prima riga e non servono: si usa «python -m».
  find "$tree/venv/bin" -mindepth 1 ! -name 'python*' -delete
  sed -i "s|$tree|$final|g" "$tree/venv/pyvenv.cfg"
  # Bytecode già pronto, perché il servizio non può scriverlo, con il percorso definitivo.
  "$tree/venv/bin/python" -m compileall -q -j 0 -s "$tree" -p "$final" \
    "$tree/storm_monitor" "$tree/venv/lib"
  chmod a+x "$tree/deploy/kiosk.sh"
  chmod -R u=rwX,go=rX "$tree"
}

# Prova la versione in $1 su loopback, con dati provvisori, senza scaricare fonti né suonare.
check_build() {
  local tree=$1 data status=0 as_user=()
  data=$(mktemp -d) || return 1
  if ((EUID == 0)); then
    chown storm:storm "$data"
    as_user=(runuser -u storm --)
  fi
  (cd / && timeout -k 5 90 "${as_user[@]}" env PYTHONPATH="$tree" PYTHONDONTWRITEBYTECODE=1 \
    "$tree/venv/bin/python" "$tree/deploy/check_build.py" "$data" "$CHECK_PORT") || status=1
  rm -rf "$data"
  return "$status"
}

abandon_build() {
  rm -rf "$NEW"
  warn "Installazione interrotta prima dell'attivazione: la versione in uso non è stata toccata."
}

# --- Attivazione e ritorno indietro -----------------------------------------------

main_pid() { "$SYSTEMCTL" show -p MainPID --value storm-monitor.service; }

answers() {
  curl -fsS --noproxy '*' --max-time 5 -o /dev/null "http://127.0.0.1:$PORT/api/state" 2>/dev/null
}

# Risponde, e dopo qualche secondo risponde ancora lo stesso processo.
healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT_S)) pid
  while ((SECONDS < deadline)); do
    pid=$(main_pid)
    if answers; then
      sleep "$STABLE_S"
      answers && [[ ${pid:-0} != 0 && $(main_pid) == "$pid" ]] && return 0
    fi
    sleep 1
  done
  return 1
}

# Come il permesso qui sotto, segue la versione attivata. Un suo guasto non ferma l'allarme.
remove_wifi_helper() {
  [[ -f $UNIT_DIR/storm-wifi.socket ]] || return 0
  "$SYSTEMCTL" disable --quiet --now storm-wifi.socket || true
  rm -f "$UNIT_DIR/storm-wifi.socket" "$UNIT_DIR/storm-wifi@.service"
}

install_wifi_helper() {
  if [[ ! -f $PREFIX/deploy/storm-wifi.socket ]]; then
    remove_wifi_helper
    return 0
  fi
  install -D -m 0644 "$PREFIX/deploy/storm-wifi.socket" "$UNIT_DIR/storm-wifi.socket" \
    && install -D -m 0644 "$PREFIX/deploy/storm-wifi@.service" "$UNIT_DIR/storm-wifi@.service" \
    && "$SYSTEMCTL" daemon-reload \
    && "$SYSTEMCTL" enable --quiet storm-wifi.socket \
    && "$SYSTEMCTL" restart storm-wifi.socket \
    || warn "Wi-Fi dalla pagina non disponibile. Vedi: journalctl -u storm-wifi.socket"
}

# Una versione precedente al pulsante di spegnimento non deve conservarne il permesso.
install_power_rules() {
  if [[ -f $PREFIX/deploy/storm-power.rules ]]; then
    install -D -m 0644 "$PREFIX/deploy/storm-power.rules" "$POWER_RULES"
  else
    rm -f "$POWER_RULES"
  fi
}

start_backend() {
  install_power_rules || return 1
  install_wifi_helper
  install -D -m 0644 "$PREFIX/deploy/storm-monitor.service" "$UNIT_DIR/storm-monitor.service" \
    && "$SYSTEMCTL" daemon-reload \
    && "$SYSTEMCTL" enable --quiet storm-monitor.service \
    && "$SYSTEMCTL" restart storm-monitor.service \
    && healthy
}

show_log() {
  [[ -n $TEST_DIR ]] || journalctl -u storm-monitor.service -n 20 --no-pager -o cat >&2 || true
}

# Scambia la versione in uso con quella in $1; se la nuova non risponde, le riscambia.
switch_to() {
  local other=$1
  mv --exchange -T "$other" "$PREFIX" || return 1
  start_backend && return 0
  warn "La versione attivata non risponde: rimetto quella di prima."
  show_log
  mv --exchange -T "$other" "$PREFIX" || { warn "Scambio non riuscito."; return 1; }
  if start_backend; then
    warn "La versione di prima è di nuovo in funzione."
  else
    warn "ATTENZIONE: non risponde nemmeno la versione di prima. Vedi: journalctl -u storm-monitor"
  fi
  start_kiosk || true
  return 1
}

first_start() {
  mv -T "$NEW" "$PREFIX" || return 1
  start_backend && return 0
  warn "Il servizio non risponde: annullo la prima installazione."
  show_log
  "$SYSTEMCTL" disable --now storm-monitor.service || true
  remove_wifi_helper
  rm -f "$UNIT_DIR/storm-monitor.service" "$POWER_RULES"
  "$SYSTEMCTL" daemon-reload || true
  rm -rf "$PREFIX"
  return 1
}

kiosk_restarts() { "$SYSTEMCTL" show -p NRestarts --value storm-kiosk.service; }

# Senza schermo: via il kiosk, torna il terminale su tty1. Le modifiche dell'utente restano.
remove_kiosk() {
  [[ -e $UNIT_DIR/storm-kiosk.service ]] || return 0
  "$SYSTEMCTL" disable --now storm-kiosk.service \
    && rm -f "$UNIT_DIR/storm-kiosk.service" \
    && "$SYSTEMCTL" unmask --quiet getty@tty1.service \
    && "$SYSTEMCTL" daemon-reload
}

# Riavviato ogni volta, così lo schermo carica la pagina della versione in uso.
start_kiosk() {
  if [[ -n $HEADLESS ]]; then remove_kiosk; return; fi
  # Se getty partisse su tty1, Conflicts fermerebbe il kiosk per sempre.
  install -D -m 0644 "$PREFIX/deploy/storm-kiosk.service" "$UNIT_DIR/storm-kiosk.service" \
    && "$SYSTEMCTL" mask --quiet getty@tty1.service \
    && "$SYSTEMCTL" daemon-reload \
    && "$SYSTEMCTL" enable --quiet storm-kiosk.service \
    && "$SYSTEMCTL" restart storm-kiosk.service || return 1
  local restarts
  restarts=$(kiosk_restarts)
  sleep "$STABLE_S"
  "$SYSTEMCTL" is-active --quiet storm-kiosk.service && [[ $(kiosk_restarts) == "$restarts" ]]
}

setup_command() { printf 'sudo python3 %s/deploy/%s\n' "$PREFIX" "$1"; }

say_setup_commands() {
  say "Per l'accesso a EUMETSAT, senza il quale l'allarme fulmini non funziona: $(setup_command eumetsat_setup.py)"
  say "Per gli avvisi Telegram, facoltativi: $(setup_command telegram_setup.py)"
}

# Domanda in $1, script in $2. Un no o un errore non cambiano l'esito dell'installazione.
ask_setup() {
  local answer=
  read -r -p "$1 [s/N] " answer || say ""
  case "$answer" in
    s | S | si | sì) if python3 "$PREFIX/deploy/$2"; then return 0; fi ;;
  esac
  say "Per farlo dopo: $(setup_command "$2")"
}

offer_setup() {
  if [[ ! -t 0 || ! -t 1 ]]; then
    say_setup_commands
    return 0
  fi
  # L'installazione è finita: si tolgono il blocco e la protezione dalle interruzioni.
  # «trap : INT» e non «trap - INT»: Ctrl+C ferma la configurazione, non questo script.
  trap - HUP TERM PIPE
  trap : INT
  exec 9>&-
  ask_setup "Senza accesso a EUMETSAT l'allarme fulmini non funziona. Configurarlo ora?" eumetsat_setup.py
  ask_setup "Configurare gli avvisi Telegram?" telegram_setup.py
}

# Messaggio in $1; $2 vale «first» solo alla prima installazione.
finish() {
  if ! start_kiosk; then
    if [[ -n $HEADLESS ]]; then
      warn "Il servizio risponde, ma la pagina sullo schermo non è stata tolta."
    else
      warn "Il servizio risponde, ma la pagina sullo schermo non parte. Vedi: journalctl -u storm-kiosk"
    fi
    if [[ ${2:-} == first ]]; then say_setup_commands; fi
    exit 3
  fi
  say "$1"
  if [[ -n $HEADLESS ]]; then
    say "Senza schermo. Per usare la pagina, da un altro computer:"
    say "  ssh -N -L $PORT:localhost:$PORT ${SUDO_USER:-UTENTE}@$(hostname).local"
    say "e poi aprire http://localhost:$PORT"
  fi
  if [[ ${2:-} == first ]]; then offer_setup; fi
}

# Da qui in poi un'interruzione lascerebbe il lavoro a metà: si arriva comunque in fondo.
no_interruptions() { trap '' HUP INT TERM PIPE; }

activate() {
  local kind=update
  no_interruptions
  if [[ -d $PREFIX ]]; then
    if ! switch_to "$NEW"; then
      rm -rf "$NEW"
      die "aggiornamento annullato"
    fi
    # Solo ora la versione appena sostituita prende il posto della precedente.
    rm -rf "$PREV"
    mv -T "$NEW" "$PREV"
  else
    first_start || die "installazione annullata"
    kind=first
  fi
  finish "Installazione riuscita: http://$(hostname):$PORT" "$kind"
}

rollback() {
  [[ -d $PREFIX && -d $PREV ]] || die "nessuna versione precedente in $PREV"
  say "Torno alla versione precedente"
  no_interruptions
  switch_to "$PREV" || die "ritorno alla versione precedente non riuscito"
  finish "Versione precedente in funzione. Per tornare a quella di prima: ripetere --rollback."
}

main() {
  local action=install target
  # Chi ha scelto di stare senza schermo ci resta anche dopo aggiornamenti e ritorni.
  if [[ -d $PREFIX && ! -e $UNIT_DIR/storm-kiosk.service ]]; then HEADLESS=1; fi
  case "${1:-}" in
    "") ;;
    --headless) HEADLESS=1 ;;
    --screen) HEADLESS= ;;
    --rollback) action=rollback ;;
    --check) action=check; target=${2:?indicare una cartella} ;;
    *) warn "Uso: $0 [--headless | --screen | --rollback | --check CARTELLA]"; exit 2 ;;
  esac

  if [[ $action == check ]]; then
    [[ ! -e $target ]] || die "$target esiste già"
    PREFIX=$(readlink -m "$target")
    check_system
    build "$PREFIX" "$PREFIX"
    check_build "$PREFIX" || die "la versione costruita non funziona"
    say "Costruzione e prova riuscite in $PREFIX"
    return 0
  fi

  [[ $EUID -eq 0 || -n $TEST_DIR ]] || die "serve sudo"
  mkdir -p "$(dirname "$PREFIX")"
  exec 9>"$(dirname "$PREFIX")/.storm-monitor.lock"
  flock -n 9 || die "un'altra installazione è in corso"
  if [[ $action == rollback ]]; then rollback; return 0; fi

  check_system
  check_port
  if [[ -z $TEST_DIR ]]; then
    install_packages
    create_users
  fi
  trap abandon_build EXIT
  say "Costruisco la nuova versione (qualche minuto)"
  build "$NEW" "$PREFIX"
  say "Provo la nuova versione"
  check_build "$NEW" || die "la nuova versione non funziona"
  trap - EXIT
  say "Attivo la nuova versione"
  activate
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
