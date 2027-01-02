#!/usr/bin/env bash
# Pagina del monitor a schermo intero. Lo avvia storm-kiosk.service: attende il
# backend, poi si rilancia dentro cage per impostare lo schermo e aprire Chromium.
set -uo pipefail

URL=${STORM_URL:-http://localhost:8080/}
MODE=${STORM_MODE:-1024x600@60Hz}
# Ingrandimento della pagina: 1.8 in Full HD dà le proporzioni del pannello da 1024x600.
SCALE=${STORM_SCALE:-1}
# Vuoto: la prima uscita trovata all'avvio. Per forzarla: STORM_OUTPUT=HDMI-A-1.
OUTPUT=${STORM_OUTPUT:-}
CHECK_EVERY_S=15

# Vero se l'uscita usa già la risoluzione voluta. L'elenco arriva da standard input.
mode_is_current() {
  awk -v output="$1" -v size="${MODE%@*}" '
    /^[^ ]/ { here = ($1 == output) }
    here && $1 == size && /current/ { found = 1 }
    END { exit !found }'
}

# Uscita della pagina: quella scelta se è collegata, altrimenti la prima.
pick_output() {
  awk -v wanted="$OUTPUT" '
    /^[^ ]/ { if (first == "") first = $1; if ($1 == wanted) found = 1 }
    END { print (found ? wanted : first) }'
}

# Le altre uscite accese. Senza spegnerle, cage allargherebbe la pagina su tutte.
other_outputs() {
  awk -v output="$1" '
    /^[^ ]/ { here = $1 }
    /^ +Enabled: yes/ && here != output { print here }'
}

set_mode() {
  local list output other
  list=$(timeout 5 wlr-randr) || return 1
  output=$(pick_output <<<"$list")
  [[ -n $output ]] || return 1
  # Un secondo schermo collegato dopo non deve prendersi la pagina.
  OUTPUT=${OUTPUT:-$output}
  set_page_mode "$output" "$list" || return 1
  # Dopo, così resta sempre accesa almeno un'uscita.
  while read -r other; do
    [[ -n $other ]] || continue
    timeout 5 wlr-randr --output "$other" --off || return 1
    echo "Schermo $other spento: la pagina resta su $output"
  done < <(other_outputs "$output" <<<"$list")
}

set_page_mode() {
  local output=$1 list=$2
  mode_is_current "$output" <<<"$list" && return 0
  # Il kernel non elenca 1024x600 per questo pannello: serve una modalità personalizzata.
  timeout 5 wlr-randr --output "$output" --on --custom-mode "$MODE" --scale 1 || return 1
  echo "Schermo $output impostato a $MODE"
}

# Un monitor spento e riacceso torna alla risoluzione preferita, 1920x1080.
keep_mode() {
  local failed=0
  while sleep "$CHECK_EVERY_S"; do
    if set_mode; then
      failed=0
    elif ((failed == 0)); then
      failed=1
      echo "Risoluzione $MODE non impostata, continuo a riprovare" >&2
    fi
  done
}

open_page() {
  # Su Linux Chromium sceglie la lingua da qui, non da --lang.
  export LANGUAGE=it
  set_mode || echo "Risoluzione $MODE non impostata, apro comunque la pagina" >&2
  keep_mode &
  # Il profilo è nuovo a ogni avvio: niente ripristino dopo un arresto improvviso.
  exec chromium \
    --kiosk \
    --ozone-platform=wayland \
    --force-device-scale-factor="$SCALE" \
    --user-data-dir="$HOME/profile" \
    --disk-cache-size=52428800 \
    --no-first-run \
    --no-default-browser-check \
    --noerrdialogs \
    --hide-crash-restore-bubble \
    --disable-features=Translate,MediaRouter,OptimizationHints,AutofillServerCommunication \
    --disable-pinch \
    --overscroll-history-navigation=0 \
    --password-store=basic \
    --disable-background-networking \
    --disable-component-update \
    --disable-domain-reliability \
    --disable-breakpad \
    --disable-sync \
    --check-for-update-interval=31536000 \
    "$URL"
}

wait_backend() {
  local told=0
  until curl -fsS --noproxy '*' --max-time 5 -o /dev/null "$URL" 2>/dev/null; do
    if ((told == 0)); then
      told=1
      echo "In attesa del backend"
      { printf '\n  Storm Monitor: in attesa del servizio...\n' > /dev/tty; } 2>/dev/null
    fi
    sleep 1
  done
}

main() {
  # L'utente del kiosk non ha una cartella personale: tutto sta in /run.
  export HOME=${RUNTIME_DIRECTORY:?avviare da storm-kiosk.service}
  if [[ ${1:-} == --inside ]]; then
    open_page
  else
    wait_backend
    exec cage -- "$(readlink -f "${BASH_SOURCE[0]}")" --inside
  fi
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then main "$@"; fi
