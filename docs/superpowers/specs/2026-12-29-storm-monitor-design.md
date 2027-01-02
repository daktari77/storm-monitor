# Storm Monitor: documento di progetto

Data: 2026-12-29. Stato: approvato dall'utente il 2026-12-29.

Legenda: **[U]** deciso dall'utente, **[P]** proposta mostrata all'utente e accettata con lo schema generale, **[C]** scelta di chi scrive, da controllare.

## Scopo

Un monitor touch da 7" sempre acceso in una stazione radioamatoriale **[U]**. Con un'occhiata mostra se si avvicina un temporale; avvisa quando i fulmini sono vicini **[U]**. Si presume che l'avviso serva a staccare le antenne in tempo **[P]**. In più offre terremoti, passaggi satellitari e propagazione HF.

Il monitor è un aiuto, non un dispositivo di sicurezza: il primo fulmine può cadere vicino senza preavviso e la rete può mancare durante il temporale.

## Obiettivi

- Mappa con precipitazioni, fulmini e terremoti, centrata sul QTH **[U]**.
- Passaggi di ISS e satelliti radioamatoriali calcolati per il QTH **[U]**.
- Funzioni principali di HamClock integrate nella grafica dell'app **[U]**.
- Avviso visivo e sonoro per i fulmini vicini, con notifica anche sul telefono **[U]**.
- Funzionamento continuo senza interventi, con ripartenza automatica.

## Fuori dal progetto

- HamClock originale, OpenHamClock e relativi backend **[U]**.
- DX cluster, POTA/SOTA, contest **[P]**.
- Controllo del rotore, correzione Doppler, controllo della radio **[P]**.
- Allarme terremoti: i dati arrivano dopo la scossa **[P]**.
- Accesso da internet, account utente, uso della pagina su telefono (sul telefono arrivano solo le notifiche).
- Previsione di propagazione per singola tratta (VOACAP) **[U]**.

## Da evitare a ogni costo

- **Falso sereno:** una mappa vuota perché i dati mancano non deve sembrare cielo sereno.
- Uso dei dati di Blitzortung: le sue regole vietano gli avvisi di temporale.
- Funzioni raggiungibili solo con gesti nascosti o bersagli touch troppo piccoli.

## Vincoli

- Raspberry Pi 4, Raspberry Pi OS 64 bit, SD da 32 GB **[U]**. 8 GB di RAM.
- Schermo da 7" orizzontale, 1024×600, HDMI + USB **[U]** (si identifica come `MPI7002`). La retroilluminazione non è regolabile via software: di notte si usa il tema scuro.
- Interfaccia in italiano **[C]**.
- Uso personale e non commerciale.
- Progetto indipendente dal D&D Companion, in un repository proprio **[P]**.

## Approcci valutati

| Approccio | Pro | Contro |
|---|---|---|
| **A. Web app locale in kiosk** (scelto) | Mappe facili, visibile dai PC della LAN, cache locale | Chromium usa più RAM |
| B. App nativa Qt/QML | Più leggera | Mappe e animazioni più laboriose |
| C. OpenHamClock esteso | Parte radio già pronta | Interfaccia densa per 7", dipendenza da un altro progetto |

A è stato raccomandato e l'utente ha approvato lo schema che lo contiene. C è escluso dalla scelta delle funzioni integrate.

## Architettura

- **Backend:** Python e FastAPI, un solo servizio systemd **[P]**. Scarica le fonti, conserva l'ultimo dato valido, calcola i passaggi con Skyfield, valuta l'allarme e serve la pagina.
- **Frontend:** HTML, CSS e JavaScript con Leaflet, senza passaggio di build **[C]**. Librerie servite in locale, non da CDN.
- **Kiosk:** Chromium a schermo intero, avviato al boot e rilanciato se si chiude **[P]**.
- **Aggiornamenti verso la pagina:** WebSocket o SSE, a scelta di chi costruisce. Se il canale cade, la pagina lo segnala.
- **Persistenza:** impostazioni in un file JSON scritto in modo atomico. Dati temporanei in RAM **[P]**. Gli ultimi TLE si salvano su disco al massimo una volta al giorno, così i passaggi funzionano anche senza rete **[C]**.
- **Fulmini:** la ricezione è un modulo separato, così la fonte si può cambiare senza toccare mappa e allarme **[P]**.

La valutazione dell'allarme sta nel backend; il suono esce dal jack da 3,5 mm del Raspberry verso una cassa **[P]** ed è riprodotto dal backend, non dal browser **[C]**. Così funziona anche se la pagina è bloccata.

## Fonti dati

Verificate con una richiesta reale il 2026-12-29, salvo dove indicato. Gli intervalli sono scelte **[C]**.

| Dato | Fonte | Intervallo | Note |
|---|---|---|---|
| Radar Italia | `https://radar-api.protezionecivile.it/` | 5 min | Prodotto SRI. `GET /findLastProductByType?type=SRI`, poi `POST /downloadProduct` con `productType` e `productDate` (epoch ms), che restituisce un URL S3 firmato |
| Radar di riserva ed estero | `https://api.rainviewer.com/public/weather-maps.json` | 10 min | Ultime 2 ore, zoom massimo 7, 100 richieste/min per IP, uso personale |
| Fulmini | EUMETSAT Data Store, MTG Lightning Imager, collezione `EO:EUM:DAT:0691` | 1 min | Prodotti da 10 minuti, pubblicati circa 40 s dopo la fine: ritardo 1-12 min. Serve un account gratuito, con accesso OAuth2 (API 2.0.0). Dal 2026-12-30 sostituisce Blitzortung, che vieta i propri dati per gli avvisi di temporale |
| Terremoti Italia | INGV FDSN, `https://webservices.ingv.it/fdsnws/event/1/query` | 2 min | Restituisce anche eventi esteri: filtrare per area |
| Terremoti mondo | USGS, `summary/4.5_day.geojson` | 5 min | Filtrare da M 5.0 |
| Elementi orbitali | CelesTrak, `gp.php?GROUP=amateur&FORMAT=json` | 1 volta al giorno | Il gruppo contiene anche la ISS (25544) |
| Frequenze satelliti | SatNOGS DB, `/api/transmitters/` | 1 volta al giorno | Mostrare solo i trasmettitori attivi |
| SFI, A, K | NOAA SWPC, `text/wwv.txt` | 30 min | Kp anche da `noaa-planetary-k-index.json` |
| Previsione Kp a 3 giorni | NOAA SWPC, `products/noaa-planetary-k-index-forecast.json` | 3 ore | Contiene anche valori osservati: distinguere col campo `observed` |
| Raggi X | NOAA SWPC, `xrays-6-hour.json` | 5 min | Per la classe usare la banda 0.1-0.8 nm |
| Numero di macchie (SSN) | NOAA SWPC, `json/solar-cycle/swpc_observed_ssn.json` | 1 volta al giorno | Usare la data più recente |
| Pressione, temporali e raffiche previsti | Open-Meteo, `v1/forecast` | 10 min | Stime dei modelli, con posizione approssimata. Tendenza della pressione su 3 ore: stabile sotto 1 hPa. Nella fascia superiore, solo se previsti nelle prossime 12 ore: temporali (codice WMO 95-99, oppure CAPE da 500 J/kg con almeno 0,5 mm di pioggia) e raffiche da 50 km/h. Non fanno scattare allarmi |
| Qualità dell'aria | Open-Meteo, `v1/air-quality` | 30 min | Stima oraria del modello europeo CAMS, circa 11 km. Indice europeo nella fascia superiore, dettagli al tocco. Nascosta con dati vecchi o fulmini vicini; mai allarmi |
| Mappa dell'aria | Open-Meteo, `v1/air-quality` | 60 min | 210 punti attorno all'Italia, uno ogni 80-95 km. Livello che sostituisce la pioggia, spento all'avvio; si chiude con fulmini in attenzione o allarme. Dopo un errore aspetta un'ora, per non superare le 10000 richieste al giorno |
| Vento | Open-Meteo, `v1/forecast` | 60 min | 121 punti attorno all'Italia, uno ogni 100-130 km, a 10 m. Frecce sempre visibili, nella direzione in cui il vento va; sfumate fra i punti, quindi senza dettagli locali. Dopo un errore aspetta un'ora |
| Aerei | adsb.lol, `v2/point` | 10 s, solo a pagina aperta | Voli entro 160 miglia nautiche (circa 300 km), senza chiave, dati ODbL. Posizione arrotondata a due decimali. Esclusi gli aerei a terra e le posizioni oltre 60 s; con dati vecchi la mappa si svuota e lo dice |
| Mappa di base | Da scegliere | - | Vedi sotto |

**Formato SRI osservato:** GeoTIFF float32, LZW, 1200×1400 celle da 1 km, Transverse Mercator con origine 42°N 12,5°E e angolo superiore sinistro a (-600000, 650000) m. Va riproiettato in Web Mercator dal backend. Il significato dei valori senza dato va controllato sul file.

La licenza dei dati radar DPC non è stata trovata: accettabile per uso privato, da chiarire prima di qualsiasi ridistribuzione. Ogni fonte va citata nella pagina Impostazioni.

**Mappa di base [C]:** stile scuro, con confini e città principali. Rispettare i termini del fornitore delle tile; non fare download massivi dai server OpenStreetMap. È ammessa una base vettoriale semplificata inclusa nell'app, che funziona anche senza rete.

## Schermate

Barra inferiore fissa, a icone: Mappa, Aerei, Satelliti, Radio. Le Impostazioni si aprono dall'ingranaggio in alto a destra. Pagine disegnate per 1024×600 a scala 1 **[U]**. Bersagli touch da almeno 60 px, circa 9 mm su questo schermo. Dopo 2 minuti di inattività si torna alla Mappa **[P]**.

### Mappa (predefinita) [U]

```
┌────────────────────────────────────────────────┐
│ 15:32  14:32 UTC   ⚡ 34 km NO, 2 min fa  📶 ⚙ │
├──────────────────────────────────────────┬─────┤
│          mappa con radar,                │  ☔  │
│          fulmini, terremoti              │  ⚡  │
│          cerchi a 20 / 50 km             │  ◎  │
│                 ⌖ QTH                    │ + − │
│ ▶ ultima ora radar         dati: 14:30   │  ⌖  │
├───────────────┬───────────────┬──────────┴─────┤
│   MAPPA    │   AEREI   │ SATELLITI │   RADIO   │
└───────────┴────────────┴─────────┴─────────────┘
```

- Zoom iniziale: circa 150 km attorno al QTH.
- Un pulsante per accendere o spegnere ogni livello.
- Una sola legenda in basso a sinistra, su un velo trasparente. Il fornitore del radar italiano è scritto solo nelle Informazioni.
- Vento in piccole frecce, senza pulsante: nella colonna non c'è posto per un altro da 60 px.
- Radar animato sull'ultima ora. Dopo un riavvio la sequenza si ricostruisce chiedendo i fotogrammi passati **[C]**.
- Fulmini degli ultimi 30 minuti, colorati per età **[C]**.
- Terremoti delle ultime 24 ore: Italia e dintorni da M 2.0, mondo da M 5.0. Raggio per magnitudo, colore per età **[P]**. Magnitudo minima e distanza massima si scelgono nelle impostazioni. Toccando la riga della legenda si apre l'elenco, a lato; toccando un terremoto la mappa ci si centra.
- Terremoto da M 4 entro 300 km nell'ultima ora: striscia senza suono, «già avvenuto», con «Chiudi». Precede l'avviso dei passaggi e cede il posto all'allarme.
- **La mappa ha sempre il risalto maggiore [U]:** nessun riquadro nuovo sempre visibile; quelli aperti a richiesta lasciano scoperti la stazione e i cerchi delle soglie.
- Previsione delle prossime 24 ore **[U]**: si apre toccando lo stato dei fulmini, in una fascia bassa al posto della legenda. Ora per ora temperatura, pioggia, raffiche e rischio di temporale. Durante un allarme non si apre.

### Aerei

- Voli attorno al QTH su una mappa propria, orientati secondo la rotta; circa 100 km all'apertura.
- A destra i dati dell'aereo toccato o, se nessuno è scelto, del più vicino.
- La fonte si interroga solo mentre la pagina è aperta.

### Satelliti [P]

- Passaggi nelle prossime 24 ore con elevazione massima di almeno 10°.
- Polar plot, azimut ed elevazione in tempo reale, countdown, frequenze.
- ISS sempre inclusa; gli altri scelti dall'utente da una lista. Selezione iniziale: solo ISS **[C]**.
- Avviso visivo discreto 5 minuti prima. Nessun suono.
- Durante il passaggio la frequenza di discesa è corretta per l'effetto Doppler.

### Radio [P]

- Ora UTC e locale, alba e tramonto, locator.
- Mappa del mondo con greyline e posizione dell'ISS.
- SFI, K, A, SSN e classe dei raggi X.
- Previsione NOAA del Kp a 3 giorni **[U]**.
- Condizioni per 80-40, 30-20, 17-15 e 12-10 m, giorno e notte, su tre livelli.

Le condizioni per banda sono una stima semplice da SFI e K, con regole documentate nel codice ed etichetta «stima» sullo schermo **[C]**.

### Impostazioni [P]

- QTH da locator Maidenhead (4 o 6 caratteri), coordinate o tocco sulla mappa.
- Soglie dei fulmini, soglia dell'aria (indice europeo, 60 all'inizio: oltre, il riquadro «Aria» si evidenzia senza suono), volume e prova del suono, suono notturno sì/no, orario notturno, satelliti seguiti.
- Notifiche: attivazione, stato dell'ultimo invio, messaggio di prova.
- Stato di ogni fonte con ora dell'ultimo dato, attribuzioni.
- Al primo avvio, senza QTH, si apre questa pagina.
- Tastiera a schermo integrata nella pagina **[C]**.

## Allarme fulmini [P]

| Stato | Condizione | Effetto |
|---|---|---|
| Osservazione in corso | Fonte attiva da meno di 30 min continui, nessun fulmine entro 50 km | Scritta «OSSERVAZIONE IN CORSO» con minuti mancanti |
| Sereno | Fonte attiva da almeno 30 min continui, nessun fulmine entro 50 km negli ultimi 30 min | Nessuno |
| Attenzione | Fulmine entro 50 km | Bordo giallo, distanza e direzione dell'ultimo fulmine, tendenza, «Stacca ora le antenne, se è ancora lontano», un suono breve |
| Allarme | Fulmine entro 20 km | Banner rosso a tutto schermo, «Non toccare antenne e cavi», suono, pulsante «Silenzia» |
| Dati assenti | Fonte non autorizzata, scollegata o senza segnali di vita | Scritta «DATI FULMINI NON DISPONIBILI» |

- **Suono [U]:** 10 secondi all'inizio, ripetuto ogni 2 minuti fino a «Silenzia», per 10 minuti al massimo. Di notte è identico, salvo disattivazione nelle impostazioni.
- **Attenzione [U]:** un solo suono breve e un messaggio, al suo inizio. Nessun avviso quando si scende da allarme ad attenzione, né dopo un riavvio.
- **Tendenza:** confronta i 3 fulmini più vicini degli ultimi due intervalli di 10 minuti. Con meno di 3 fulmini per intervallo non compare. Soglie e cessato allarme non ne dipendono.
- **Riavvio [U]:** attenzione e allarme si salvano su disco a ogni cambio di stato, con l'ora dell'ultimo fulmine, e si ripristinano. Il cessato allarme richiede 30 minuti di osservazione continua dopo il riavvio o la riconnessione.
- **Dati persi durante attenzione o allarme [U]:** un suono breve e diverso, una sola volta per interruzione, dopo 60 secondi senza fonte **[C]**.
- L'allarme cessa dopo 30 minuti senza fulmini entro 20 km. Ogni nuovo fulmine fa ripartire il conteggio.
- «Silenzia» ferma il suono fino al cessato allarme. Il banner resta, ma si può ridurre a una fascia per consultare la mappa **[C]**.
- Se i dati si interrompono durante un allarme, l'allarme resta e compare anche «Dati assenti». La mancanza di dati non produce mai un cessato allarme **[C]**.
- **Ritardo della fonte:** osservazione e cessato allarme durano 45 minuti invece di 30, perché un fulmine può arrivare con 15 minuti di ritardo. Se i prodotti si fermano per più di 15 minuti, o ne manca uno, i dati risultano assenti.
- **Area dei fulmini:** si tengono solo Europa e Mediterraneo. Con la stazione fuori da quell'area i dati risultano assenti.
- La vitalità della fonte si misura sulla connessione, non sull'assenza di fulmini nella zona.
- Le soglie sono modificabili; quella di allarme non può superare quella di attenzione.
- Un pulsante di prova simula un fulmine, con la scritta «PROVA» ben visibile **[C]**.

## Notifiche sul telefono [U]

Canale: un bot Telegram dell'utente, proposto come esempio e accettato **[P]**. Il backend invia soltanto: non accetta comandi dal telefono **[C]**.

- Messaggi: inizio attenzione e inizio allarme con distanza e direzione, cessato allarme, dati persi durante attenzione o allarme **[U]**. Il cessato allarme si invia solo quando finisce anche l'attenzione: prima farebbe ricollegare le antenne troppo presto. Nessun messaggio per ogni singolo fulmine.
- I messaggi non contengono locator o coordinate.
- Se l'invio fallisce si riprova per 10 minuti. L'errore compare sullo schermo. Un avviso di allarme ormai cessato non si invia in ritardo.
- Il token del bot sta in un file leggibile solo dal servizio, fuori dal repository, e non compare mai nella pagina o nei log. Si configura via SSH.
- **Limite:** se in stazione mancano internet o corrente, sul telefono non arriva nulla. Il silenzio del telefono non significa sereno.

## Notte [P]

Orario predefinito 23:00-07:00 **[C]**. Se l'hardware lo consente si riduce la retroilluminazione; altrimenti si usa un tema molto scuro. L'allarme riporta sempre la luminosità al massimo.

## Guasti

- Ogni fonte è indipendente: se una cade, le altre continuano.
- Ogni livello mostra l'ora del dato ed è segnalato come vecchio dopo tre intervalli mancati **[C]**.
- Nuovi tentativi con attesa crescente, entro i limiti di ogni fonte.
- Se il radar DPC manca, o il QTH è fuori copertura, si passa a RainViewer e lo si indica.
- Se l'orologio non è sincronizzato via NTP, la pagina lo segnala: i passaggi satellitari sarebbero errati **[C]**.

## Rete e sicurezza

- Pagina consultabile dalla LAN; modifiche alle impostazioni, «Silenzia» e prova accettate solo dal Raspberry stesso, con controllo nel backend **[P]**.
- Impostazioni → Wi-Fi: ricerca e scelta della rete, solo dal monitor; se il collegamento fallisce si torna alla rete di prima.
- Nessuna porta aperta verso internet.
- I dati esterni si validano prima dell'uso e si mostrano come testo, mai come HTML.
- Il servizio gira con un utente senza privilegi.
- SSH: si passa alla chiave; la password si disattiva solo dopo aver verificato l'accesso con chiave da una seconda sessione **[P]**.
- Le coordinate precise del QTH non si inviano alle fonti quando basta un'area più ampia **[C]**.

## Verifiche

- Test automatici per: conversione del locator, distanza e direzione, transizioni dell'allarme (compresi perdita dei dati, riavvio e riconnessione), ripetizione e silenziamento del suono, invio delle notifiche e relativi errori, lettura di ogni fonte da file campione, riproiezione del radar su punti noti, blocco delle modifiche dalla LAN.
- Passaggi satellitari confrontati con una fonte indipendente.
- Sul Raspberry: leggibilità e touch a 1024×600, ripartenza dopo lo spegnimento, suono, uso di RAM e temperatura dopo 24 ore.

## Spegnimento

In Impostazioni, con conferma e solo dal monitor, mai dalla LAN. Il servizio chiede lo spegnimento a systemd-logind; una regola polkit gli concede solo lo spegnimento. Per Impostazioni → Wi-Fi le azioni di NetworkManager (ricerca, connessioni di sistema, collegamento), che polkit non può limitare a un'interfaccia o a un profilo, vanno all'utente `storm-wifi` di un aiutante attivato da socket, che sa solo cercare e collegare reti su `wlan0`.

## Ordine di lavoro

1. Preparazione del Raspberry: SSH, verifica del monitor, kiosk, rimozione del desktop e del software superfluo **[U]**.
2. Base: backend, impostazioni, QTH, mappa.
3. Radar e terremoti.
4. Allarme fulmini completo, provato con dati simulati.
5. Satelliti.
6. Radio.
7. Fulmini da EUMETSAT.

Le notifiche sul telefono fanno parte del passo 4.

## Lasciato a chi costruisce

Struttura dei file, librerie minori, scelta tra WebSocket e SSE, compositore del kiosk, palette e icone, regole esatte della stima di banda, metodo di riproiezione.

## Punti aperti

- Bot Telegram: lo crea l'utente al passo 4.
- Accesso a EUMETSAT: lo autorizza l'utente dal browser.
