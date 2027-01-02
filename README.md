# Storm Monitor

Monitor meteo per la stazione radio, su Raspberry Pi con schermo touch. Avvisa quando i fulmini si
avvicinano e mostra radar della pioggia, vento, pressione, terremoti, qualità dell'aria, aerei,
satelliti e propagazione. Può mandare gli avvisi anche su Telegram.

> **Attenzione: il monitor è un aiuto.** I dati arrivano in ritardo e possono mancare: non sostituisce
> la prudenza né un sistema di protezione dai fulmini. I fulmini compaiono con 1-12 minuti di ritardo.

## Schermate

Fulmini e terremoto M 4,7 sono simulati, la posizione è un punto generico a Roma; gli altri dati sono reali.

| | |
|---|---|
| ![Mappa con fulmini in avvicinamento e avviso di attenzione](docs/screenshots/attenzione.png) Attenzione: fulmini in avvicinamento | ![Allarme fulmini a tutto schermo](docs/screenshots/allarme.png) Allarme a tutto schermo |
| ![Mappa con la previsione delle prossime 24 ore](docs/screenshots/previsione.png) Previsione delle prossime 24 ore | ![Elenco dei terremoti accanto alla mappa](docs/screenshots/terremoti.png) Terremoti |
| ![Mappa degli aerei con i dati del più vicino](docs/screenshots/aerei.png) Aerei | ![Passaggi dei satelliti e frequenze](docs/screenshots/satelliti.png) Satelliti |
| ![Propagazione radio e mappa del giorno e della notte](docs/screenshots/radio.png) Propagazione radio | ![Allerta meteo della Protezione Civile con i rischi di oggi e domani](docs/screenshots/allerta.png) Allerta meteo |

## Cosa serve

- Raspberry Pi 4 con alimentatore e scheda SD.
- Schermo touch HDMI da 1024×600, oppure una [TV](#usare-una-tv). Si può anche fare
  [senza schermo](#usare-il-monitor-senza-schermo).
- Un altoparlante sulla presa jack, per l'allarme sonoro. Se lo schermo ha l'audio HDMI
  si può usare [quello](#far-uscire-lallarme-dallhdmi).
- Raspberry Pi OS Lite a 64 bit (Debian 13).
- Un account EUMETSAT gratuito, per i fulmini: registrarsi prima su <https://user.eumetsat.int>.
- Facoltativo: Telegram sul telefono, per gli avvisi.

Solo EUMETSAT e Telegram richiedono un account o un token. Le altre fonti (Protezione Civile, RainViewer,
Open-Meteo, adsb.lol, CelesTrak, SatNOGS, INGV, USGS e NOAA) funzionano senza iscrizione né chiavi.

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

1. **Posizione**: indicare la stazione con il locator, con le coordinate o toccando la mappa. Il nominativo è facoltativo: compare nella pagina Radio, solo sullo schermo del monitor e mai sugli altri dispositivi della rete.
2. **Soglie**: scegliere le distanze di attenzione e di allarme.
3. **Suono e notte**: regolare il volume e toccare «Prova allarme». Si deve sentire il suono.
4. **Telefono**, se si usa Telegram: attivare «Notifiche Telegram», spento di fabbrica, e toccare «Invia
   messaggio di prova».

Dopo ogni avvio servono 45 minuti di osservazione prima che compaia «Sereno».

## Usare il monitor senza schermo

Il programma comprende già un server web: la pagina si apre dal browser di un altro computer. Senza
schermo collegato, installare così:

```bash
sudo apt install -y git && git clone https://github.com/daktari77/storm-monitor && sudo bash storm-monitor/deploy/install.sh --headless
```

Non vengono installati Chromium e la pagina a schermo intero. Gli aggiornamenti mantengono la scelta; per
tornare allo schermo: `sudo bash storm-monitor/deploy/install.sh --screen`.

- **Solo guardare**, da un dispositivo della stessa rete: aprire `http://storm.local:8080`. Posizione
  approssimata, niente nominativo, nessuna modifica.
- **Usare tutto**, impostazioni e «Silenzia» compresi: dal proprio computer aprire un collegamento SSH
  e lasciarlo aperto, poi andare su `http://localhost:8080`.

  ```bash
  ssh -N -L 8080:localhost:8080 UTENTE@storm.local
  ```

  Se la porta 8080 del computer è occupata, usare `-L 8081:localhost:8080` e aprire `http://localhost:8081`.

**L'allarme suona dal Raspberry, non dal browser**: serve comunque un altoparlante collegato, oppure
Telegram. Non aprire la porta 8080 verso Internet: la pagina non chiede una password.

## Usare una TV

Il monitor si può vedere anche su una TV, per esempio da 55". Servono:

- Un cavo o un adattatore da micro-HDMI a HDMI: il Raspberry Pi 4 ha uscite micro-HDMI.
- Un mouse USB, se la TV non è touch. Serve anche per i pulsanti dell'allarme.
- Un altoparlante sulla presa jack, oppure [l'audio della TV](#far-uscire-lallarme-dallhdmi).

Il programma parte a 1024×600, che molte TV non accettano. Dopo l'installazione, dal terminale SSH:

1. Aprire le impostazioni dello schermo:

   ```bash
   sudo systemctl edit storm-kiosk
   ```

2. Scrivere queste righe nello spazio indicato in alto, poi salvare e chiudere:

   ```ini
   [Service]
   Environment=STORM_MODE=1920x1080@60Hz
   Environment=STORM_SCALE=1.8
   ```

3. Riavviare la pagina:

   ```bash
   sudo systemctl restart storm-kiosk
   ```

Con due schermi collegati la pagina resta su uno solo e l'altro si spegne: di norma vale il primo trovato
all'avvio. Per sceglierlo aggiungere `Environment=STORM_OUTPUT=HDMI-A-2`, o `HDMI-A-1` per l'altra presa.

`STORM_SCALE` è l'ingrandimento, con il punto e non la virgola. Con 1.8 la pagina ha le proporzioni dello
schermo da 1024×600; con 1.5 le scritte sono più piccole e la mappa mostra più spazio.

- **La TV non accetta il Full HD, o la pagina va a scatti**: usare `STORM_MODE=1280x720@60Hz` e
  togliere la riga `STORM_SCALE`.
- **I bordi sono tagliati**: nel menu della TV disattivare l'overscan («Just Scan», «Solo scansione» o
  «Adatta schermo», secondo la marca).
- **Tornare allo schermo da 1024×600**: `sudo systemctl revert storm-kiosk`, poi riavviare la pagina
  come al punto 3.

Queste impostazioni restano anche dopo gli aggiornamenti.

## Far uscire l'allarme dall'HDMI

Senza modifiche l'allarme esce dalla presa jack. Se il monitor o la TV riceve l'audio dall'HDMI, e ha
altoparlanti o una presa per le cuffie, si può mandarlo lì:

1. Aprire le impostazioni del servizio, che non sono quelle dello schermo:

   ```bash
   sudo systemctl edit storm-monitor
   ```

2. Scrivere queste righe nello spazio indicato in alto, poi salvare e chiudere:

   ```ini
   [Service]
   Environment=STORM_ALSA_DEVICE=default:CARD=vc4hdmi0
   ```

   `vc4hdmi0` è la presa micro-HDMI più vicina all'alimentazione; per l'altra scrivere `vc4hdmi1`.

3. Riavviare il servizio (ripartono i 45 minuti di osservazione):

   ```bash
   sudo systemctl restart storm-monitor
   ```

4. Con lo schermo acceso, toccare «Prova allarme» in Impostazioni → **Suono e notte**. Si deve sentire il suono.

L'allarme esce da una sola uscita: con questa impostazione la presa jack resta muta. **Se lo schermo è
spento, senza volume o su un altro ingresso, l'allarme non si sente.** Se non resta sempre acceso, conviene
l'altoparlante sulla presa jack.

Per tornare alla presa jack: `sudo systemctl revert storm-monitor`, poi riavviare il servizio come al punto 3.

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

## Previsione delle prossime 24 ore

Toccare la scritta dei fulmini in alto, quella con la freccia: in basso compaiono temperatura, pioggia e
raffiche ora per ora. Le ore con un temporale possibile e le raffiche da 50 km/h in su sono in evidenza.
Si chiude con un altro tocco. Con un allarme fulmini in corso non si apre.

## Allerta meteo

Accanto allo stato dei fulmini compare l'allerta della Protezione Civile per la zona della stazione, oggi
e domani, se è gialla, arancione o rossa. Un tocco mostra i rischi: temporali, idraulico e idrogeologico.
Vento e neve non sono compresi. Con le notifiche Telegram attive, le allerte arancioni e rosse arrivano
anche sul telefono, una volta per bollettino. «Allerta n.d.» vuol dire che il dato manca, non che non ci
siano allerte. Per le decisioni valgono le comunicazioni del proprio Comune e della propria Regione.

## Crediti

Ideato e curato da [daktari77](https://github.com/daktari77), sviluppato con
[Claude](https://claude.com/claude-code) di Anthropic.

## Licenza e dati

Il codice ha licenza [MIT](LICENSE). Leaflet e i dati scaricati hanno condizioni proprie, elencate nel
monitor in Impostazioni > Informazioni. Il progetto è nato per uso personale e non commerciale: chi
vuole farne altro deve controllare le condizioni di ogni fonte.
