#!/usr/bin/env bash
# Toglie desktop e software superfluo da Raspberry Pi OS, lasciando il necessario per il kiosk.
# Senza argomenti simula soltanto. Con --apply (da root) installa cage e Chromium e poi rimuove.
set -euo pipefail
export LC_ALL=C DEBIAN_FRONTEND=noninteractive

KIOSK=(cage chromium chromium-sandbox libgl1-mesa-dri libegl-mesa0 libgbm1 libgles2 fonts-dejavu-core fonts-dejavu-extra)
LOG=/var/log/storm-clean.log

installed() { { dpkg-query -Wf '${db:Status-Abbrev} ${Package}\n' "$@" 2>/dev/null || true; } | awk '$1=="ii"{print $2}' | sort -u; }

mapfile -t REMOVE < <(installed 'rpd-*' lightdm 'vlc*' mkvtoolnix rpi-imager rpi-userguide \
  realvnc-vnc-server wayvnc 'rpi-connect*' build-essential gdb manpages-dev 'cups*' bluez \
  rpcbind nfs-common rpi-firefox-mods rpi-chromium-mods)
mapfile -t KEEP < <(installed network-manager wpasupplicant 'firmware-*' wireless-regdb iw rfkill \
  openssh-server ssh sudo raspi-firmware raspi-config 'raspi-utils*' 'linux-image-*' alsa-utils \
  python3 python3-venv python3-pip rsync curl git ca-certificates avahi-daemon libnss-mdns \
  systemd systemd-timesyncd libpam-systemd udev dbus polkitd cloud-init netplan.io \
  rpi-cloud-init-mods rpi-swap rpi-eeprom raspberrypi-sys-mods raspberrypi-net-mods usbutils)

simulate() { apt-get -s purge --autoremove "${REMOVE[@]}" "${KEEP[@]/%/+}" "${KIOSK[@]/%/+}"; }

# Si ferma se la simulazione toglierebbe un pacchetto protetto.
check() {
  local removed bad
  removed=$(awk '$1=="Purg"||$1=="Remv"{print $2}' <<<"$1" | sort -u)
  bad=$(comm -12 <(printf '%s\n' "$removed") <(printf '%s\n' "${KEEP[@]}" "${KIOSK[@]}" | sort -u))
  if [[ -n $bad ]]; then echo "FERMO: verrebbero rimossi pacchetti protetti: $bad" >&2; exit 1; fi
  if [[ ${#KEEP[@]} -lt 25 ]]; then echo "FERMO: elenco dei pacchetti protetti incompleto" >&2; exit 1; fi
}

if [[ ${#REMOVE[@]} -eq 0 ]]; then echo "Niente da rimuovere."; exit 0; fi

case "${1:-}" in
  "")
    plan=$(simulate); check "$plan"
    echo "SIMULAZIONE: nessuna modifica."
    echo "Da installare:"; awk '$1=="Inst"{print "  "$2}' <<<"$plan"
    echo "Da rimuovere:"; awk '$1=="Purg"||$1=="Remv"{print $2}' <<<"$plan" | sort | column -c 100
    grep -E '^[0-9]+ upgraded' <<<"$plan"
    ;;
  --apply)
    [[ $EUID -eq 0 ]] || { echo "Serve sudo." >&2; exit 1; }
    # Il lavoro gira in un servizio: se la connessione SSH cade, arriva comunque in fondo.
    systemd-run --quiet --unit=storm-clean --property=StandardOutput="append:$LOG" \
      --property=StandardError="append:$LOG" bash "$(readlink -f "$0")" --run
    echo "Avviato. Registro: $LOG"
    timeout 3600 tail -n 0 -F "$LOG" 2>/dev/null | sed '/^FINE: /q'
    ;;
  --run)
    trap 'echo "FINE: errore, guarda le righe sopra"' ERR
    dpkg-query -Wf '${Package}\n' > /var/log/storm-packages-before.txt
    apt-get -y install --no-install-recommends "${KIOSK[@]}"
    apt-mark manual "${KEEP[@]}" "${KIOSK[@]}" > /dev/null
    check "$(simulate)"
    apt-get -y purge --autoremove "${REMOVE[@]}" "${KEEP[@]/%/+}" "${KIOSK[@]/%/+}"
    apt-get clean
    systemctl set-default multi-user.target
    systemctl is-active NetworkManager ssh
    command -v cage chromium aplay
    df -h / | tail -1
    trap - ERR
    echo "FINE: pulizia completata"
    ;;
  *) echo "Uso: $0 [--apply]" >&2; exit 2 ;;
esac
