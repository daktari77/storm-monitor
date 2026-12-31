# Storm Monitor

Monitor meteo per la stazione radio, su Raspberry Pi con schermo touch. Avvisa quando i fulmini si
avvicinano e mostra radar della pioggia, vento, pressione, terremoti, qualità dell'aria, aerei,
satelliti e propagazione. Può mandare gli avvisi anche su Telegram.

> **Attenzione: il monitor è un aiuto.** I dati arrivano in ritardo e possono mancare: non sostituisce
> la prudenza né un sistema di protezione dai fulmini. I fulmini compaiono con 1-12 minuti di ritardo.

## Cosa serve

- Raspberry Pi 4 con alimentatore e scheda SD.
- Schermo touch HDMI da 1024×600.
- Un altoparlante sulla presa jack, per l'allarme sonoro.
- Raspberry Pi OS Lite a 64 bit (Debian 13).
- Un account EUMETSAT gratuito, per i fulmini: registrarsi prima su <https://user.eumetsat.int>.
- Facoltativo: Telegram sul telefono, per gli avvisi.

## Preparare la scheda SD

Con [Raspberry Pi Imager](https://www.raspberrypi.com/software/), dal proprio computer:

1. Scegliere Raspberry Pi 4, poi **Raspberry Pi OS Lite (64-bit)**. Lite è tra gli altri sistemi
   Raspberry Pi OS.
2. Nelle personalizzazioni impostare: nome del dispositivo, per esempio `storm`; nome utente e
   password; rete Wi-Fi, con il paese; SSH attivo.
3. Scrivere la scheda, metterla nel Raspberry, collegare lo schermo e accendere.
4. Dopo qualche minuto collegarsi, con il proprio nome utente al posto di `UTENTE`:

   ```bash
   ssh UTENTE@storm.local
   ```

   Se `storm.local` non risponde, usare l'indirizzo IP indicato dal router.

## Installare

Nel terminale SSH:

```bash
sudo apt install -y git && git clone https://github.com/daktari77/storm-monitor && sudo bash storm-monitor/deploy/install.sh
```

Se `apt` non trova `git`, lanciare prima `sudo apt update`.

Lo script scarica ciò che serve, prova il programma e lo avvia sullo schermo. Poi fa due domande, a cui
si risponde `s` oppure Invio per no:

1. **EUMETSAT**, necessario per l'allarme fulmini. Mostra un indirizzo da aprire in un browser: dopo
   l'accesso la pagina dà un codice, da incollare subito nel terminale.
2. **Telegram**, facoltativo. Prima, su Telegram, scrivere a `@BotFather`, mandare `/newbot` e copiare il
   token che risponde. Lo script chiede il token, che non si vede mentre lo si incolla, poi fa scrivere
   un messaggio al bot per trovare la chat.

Ogni configurazione si può fare o ripetere dopo:

```bash
sudo python3 /opt/storm-monitor/deploy/eumetsat_setup.py
sudo python3 /opt/storm-monitor/deploy/telegram_setup.py
```

## Prima accensione

Sullo schermo, in Impostazioni:

1. **Posizione**: indicare la stazione con il locator, con le coordinate o toccando la mappa.
2. **Soglie**: scegliere le distanze di attenzione e di allarme.
3. **Suono e notte**: regolare il volume e toccare «Prova allarme». Si deve sentire il suono.
4. **Telefono**, se si usa Telegram: attivare «Notifiche Telegram», spento di fabbrica, e toccare «Invia
   messaggio di prova».

Dopo ogni avvio servono 45 minuti di osservazione prima che compaia «Sereno».

## Aggiornare e tornare indietro

Per aggiornare, senza perdere le impostazioni:

```bash
git -C storm-monitor pull --ff-only && sudo bash storm-monitor/deploy/install.sh
```

Se la versione nuova non funziona, lo script rimette da solo quella di prima. Per tornare indietro a mano:

```bash
sudo bash /opt/storm-monitor/deploy/install.sh --rollback
```

Dettagli, registri e soluzioni ai problemi: [deploy/README.md](deploy/README.md).

## Licenza e dati

Il codice ha licenza [MIT](LICENSE). Leaflet e i dati scaricati hanno condizioni proprie, elencate nel
monitor in Impostazioni > Informazioni. Il progetto è nato per uso personale e non commerciale: chi
vuole farne altro deve controllare le condizioni di ogni fonte.
