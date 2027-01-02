# Installazione di Storm Monitor

## Il dispositivo

- Raspberry Pi 4B da 8 GB, Debian 13 (Raspberry Pi OS) arm64 senza desktop, rete solo Wi-Fi.
- Pannello HDMI da 7" con touch. Il monitor preferisce 1920×1080 e il kernel non elenca
  1024×600: `kiosk.sh` imposta una modalità personalizzata e la ripristina se il monitor si
  spegne e si riaccende.
- Il pannello non ha un comando della retroilluminazione: la luminosità notturna non si può
  ridurre dal software, resta il tema scuro.
- Audio dalla presa jack, o via HDMI con `STORM_ALSA_DEVICE` (vedi il README principale). Il numero
  della scheda cambia a ogni avvio: si usa il nome, `Headphones`.
- Nessun orologio con batteria: dopo un'accensione l'ora è giusta solo quando arriva la rete.

| Cosa | Dove |
| --- | --- |
| Programma (di root) | `/opt/storm-monitor`, versione precedente in `/opt/storm-monitor.prev` |
| Impostazioni | `/var/lib/storm-monitor` |
| Telegram (facoltativo) | `/etc/storm-monitor/telegram.json` |
| Accesso a EUMETSAT (fulmini) | `/var/lib/storm-monitor/eumetsat.json` |
| Servizi | `storm-monitor` (dati e allarme), `storm-kiosk` (schermo) |

`clean-os.sh` toglie desktop e programmi superflui da un sistema appena installato: senza
argomenti simula, con `--apply` rimuove.

## Installare e aggiornare

Sul dispositivo, la prima volta:

```bash
sudo apt install -y git && git clone https://github.com/daktari77/storm-monitor && sudo bash storm-monitor/deploy/install.sh
```

Per aggiornare:

```bash
git -C storm-monitor pull --ff-only && sudo bash storm-monitor/deploy/install.sh
```

Con `--headless` non si installano Chromium e `storm-kiosk`; la scelta vale anche per gli aggiornamenti,
finché non si usa `--screen`. L'assenza di `storm-kiosk.service` è ciò che la ricorda.

Alla prima installazione, da un terminale, lo script propone di configurare EUMETSAT e Telegram.

Chi sviluppa può invece copiare i sorgenti dal proprio computer. Gli stessi comandi installano e
aggiornano:

```bash
rsync -a --delete --exclude .git --exclude .venv ./ UTENTE@storm.lan:storm-monitor/
ssh -t UTENTE@storm.lan 'sudo bash storm-monitor/deploy/install.sh'
```

La nuova versione si costruisce e si prova a parte. Solo se funziona prende il posto di quella in
uso; se poi il servizio non risponde, lo script rimette da solo quella di prima. Codici di uscita:
0 riuscita, 1 non installata, 3 servizio attivo ma schermo non partito.

L'installazione disattiva il terminale su tty1, che occuperebbe lo schermo. Per riaverlo:
`sudo systemctl disable --now storm-kiosk && sudo systemctl unmask --now getty@tty1`.

## Tornare indietro

```bash
sudo bash /opt/storm-monitor/deploy/install.sh --rollback
```

Scambia la versione in uso con la precedente; ripetuto, le riscambia. Le impostazioni non cambiano.

## Spegnere

Sul monitor: Impostazioni > Spegnimento, poi «Conferma spegnimento». Oppure via SSH:

```bash
sudo poweroff
```

Togliere corrente solo quando lo schermo è nero e il LED verde resta spento; per riaccendere,
staccare e ridare corrente. Il servizio può solo spegnere: il permesso è in
`/etc/polkit-1/rules.d/50-storm-monitor.rules`.

## Registri

```bash
systemctl status storm-monitor storm-kiosk
journalctl -u storm-monitor -n 50
journalctl -u storm-kiosk -f
```

## Fulmini: accesso a EUMETSAT

Senza accesso il monitor mostra «DATI FULMINI NON DISPONIBILI». Registrarsi su
<https://user.eumetsat.int> (va bene anche l'accesso con Google) e poi, sul dispositivo:

```bash
sudo python3 /opt/storm-monitor/deploy/eumetsat_setup.py
```

Mostra un indirizzo da aprire in un browser qualsiasi: dopo l'accesso la pagina dà un codice da
incollare nel terminale. La password non passa mai dal dispositivo. Il permesso vale 30 giorni e il
servizio lo rinnova da solo: la procedura va ripetuta solo se resta spento o senza rete più a lungo.

I dati arrivano con 1-12 minuti di ritardo: non sono un allarme immediato. Dopo ogni avvio servono
45 minuti di osservazione prima di «Sereno».

## Notifiche Telegram

Creare il bot con `@BotFather` (comando `/newbot`) e copiare il token. Poi, sul dispositivo:

```bash
sudo python3 /opt/storm-monitor/deploy/telegram_setup.py
```

Lo script chiede il token senza mostrarlo, trova la chat, salva `/etc/storm-monitor/telegram.json` e
riavvia il servizio. Per cambiare bot o chat basta rilanciarlo.

Gli avvisi sono spenti di fabbrica: si attivano in Impostazioni > Telefono, dove c'è anche la prova.

Arrivano un messaggio all'inizio dell'attenzione, uno all'inizio dell'allarme e il «cessato» quando sono
finiti entrambi.

## Provare con eventi finti

Dalla cartella del progetto, sul computer di sviluppo:

```bash
.venv/bin/python tools/simulate.py temporale
```

Scenari: `temporale`, `terremoto`, `passaggio`, `rete`. Non tocca il monitor vero, non manda messaggi e
non suona. Il cessato allarme arriva dopo 30 secondi invece di 30 minuti.

## Spegnere le password SSH

Le modifiche si fanno solo dallo schermo, ma chi entra via SSH può fare tutto. Tenere aperta una
sessione SSH per tutta l'operazione.

1. Da un altro computer verificare che la chiave basti:
   `ssh -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no UTENTE@storm.lan true`.
   Se dà errore, fermarsi e installare prima la chiave con `ssh-copy-id`.
2. Sul dispositivo:

   ```bash
   printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\n' \
     | sudo tee /etc/ssh/sshd_config.d/00-solo-chiavi.conf
   sudo sshd -t && sudo systemctl reload ssh
   sudo sshd -T | grep -i -E '^(password|kbdinteractive)authentication'
   ```

   Devono risultare entrambe `no`.
3. Da un terminale nuovo rifare la prova del punto 1. Se non si entra, dalla sessione rimasta aperta:
   `sudo rm /etc/ssh/sshd_config.d/00-solo-chiavi.conf && sudo systemctl reload ssh`.

## Se qualcosa non va

| Sintomo | Cosa guardare |
| --- | --- |
| Schermo nero o «in attesa del servizio» | `journalctl -u storm-kiosk -n 50`, poi `systemctl status storm-monitor` |
| Pagina piccola o fuori misura | nel registro del kiosk, «Risoluzione … non impostata». Uscita, modalità e ingrandimento si forzano con `STORM_OUTPUT`, `STORM_MODE` e `STORM_SCALE` in `sudo systemctl edit storm-kiosk` |
| Nessun suono | `aplay -l` deve elencare `Headphones`; `sudo -u storm aplay -D plughw:CARD=Headphones /opt/storm-monitor/storm_monitor/sounds/alarm.wav`; volume con `alsamixer`. Via HDMI usare `-D default:CARD=vc4hdmi0` (o `vc4hdmi1`): «Errore sconosciuto 524» vuol dire che il Raspberry non rileva lo schermo su quella presa |
| Satelliti e orari sbagliati | `timedatectl`: l'ora deve risultare sincronizzata |
| «notifiche non configurate» | file mancante o scritto male; dopo ogni modifica riavviare `storm-monitor` |
| «DATI FULMINI NON DISPONIBILI» | `journalctl -u storm-monitor -n 50`, righe «Fulmini EUMETSAT» |
| Schermo nero con due monitor | la pagina usa una sola uscita e spegne l'altra: sceglierla con `STORM_OUTPUT` |
| Pagina bloccata | `sudo systemctl restart storm-kiosk` |

## Aggiornare le dipendenze

`requirements.lock` contiene versioni e impronte per Python 3.13 su arm64. Per rigenerarlo, su una
macchina uguale: `pip install --dry-run --ignore-installed --only-binary :all: --report r.json`
con le dipendenze di `pyproject.toml` e `PIP_CONFIG_FILE=/dev/null`, poi riportare nome, versione e
sha256 di ogni voce di `r.json`. Verifica: `bash deploy/install.sh --check CARTELLA_NUOVA`.

## Wi-Fi

Impostazioni → Wi-Fi, solo dal monitor: «Cerca reti», si tocca la rete e si scrive la password con
la tastiera a schermo. Se la rete ha già un profilo di NetworkManager si usa quello, altrimenti se ne
crea uno; se il collegamento fallisce si cancella solo il profilo appena creato e si torna alla rete di
prima. Su un profilo salvato la password scritta serve solo se NetworkManager la chiede, e allora
sostituisce quella salvata. Dopo ogni collegamento riuscito la rete si ricollega da sola al riavvio. Reti 802.1X, WEP e nascoste non sono gestite. Si usa solo `wlan0`.

La password passa a `nmcli` da una pipe (`passwd-file`), non tra gli argomenti, e non compare nei
registri.

polkit non può limitare i permessi di NetworkManager a un'interfaccia o a un profilo, perciò il
servizio del monitor (utente `storm`) non ne ha nessuno. Li ha solo l'utente `storm-wifi`, con cui
gira l'aiutante `storm-wifi@.service`: systemd lo avvia a ogni richiesta su `/run/storm-wifi.sock`
(accessibile al gruppo `storm`) e lui sa solo cercare le reti e collegarne una visibile su `wlan0`.
Chi controlla `storm` può quindi al massimo collegare `wlan0` a un'altra rete visibile di cui
conosce la password, o a una già salvata o aperta.

Da provare sul Raspberry prima di considerarlo in uso, con un modo di rientrare senza Wi-Fi: rete
nuova, rete salvata, password cambiata sul router, password sbagliata, e riavvio (la password deve essere rimasta nel profilo).
