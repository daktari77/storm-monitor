# Condividere Storm Monitor con altri radioamatori

Data: 2026-12-30. Stato: approvato dall'utente il 2026-12-30.

Legenda: **[U]** deciso dall'utente, **[C]** scelta di chi scrive, da controllare.

## Scopo

Un collega radioamatore mette in funzione il monitor da solo, partendo da una SD vuota **[C]**.
Sa usare SSH e incollare un comando **[U]**.

## Strade considerate

| Strada | Pro | Contro |
| --- | --- | --- |
| **`git clone` più `install.sh`**, scelta **[U]** | quasi niente codice nuovo; si può leggere ciò che si esegue | si riceve ciò che c'è su `main` |
| `curl … \| sudo bash` | comando corto, solo versioni pubblicate | uno script in più, si esegue come root senza leggere |
| Pacchetto `.deb` | aggiornamenti con `apt` | archivio firmato e installazione da riscrivere |

La SD già pronta è stata scartata: chi installa usa SSH **[U]**.

## Cosa cambia

### Installazione

```bash
sudo apt install -y git && git clone https://github.com/daktari77/storm-monitor && sudo bash storm-monitor/deploy/install.sh
```

Per aggiornare:

```bash
git -C storm-monitor pull --ff-only && sudo bash storm-monitor/deploy/install.sh
```

Costruzione, prova, attivazione e ritorno indietro di `install.sh` restano come sono.

### Domande a fine installazione [C]

Solo alla prima installazione, solo se riuscita e solo se c'è un terminale:

```text
Installazione riuscita: http://storm:8080
Senza accesso a EUMETSAT l'allarme fulmini non funziona. Configurarlo ora? [s/N]
Configurare gli avvisi Telegram? [s/N]
```

- Un sì avvia `eumetsat_setup.py` o `telegram_setup.py`, già esistenti.
- Se uno dei due fallisce o viene interrotto, l'installazione resta riuscita e si passa oltre.
- Per ogni configurazione saltata o fallita si stampa il comando per farla dopo.
- Senza terminale non si chiede nulla: si stampano solo i comandi.
- L'attivazione ignora Ctrl+C. Prima delle domande va ripristinato, altrimenti i due script non si
  potrebbero interrompere, e va rilasciato il blocco dell'installazione.
- Gli aggiornamenti e `--rollback` non fanno domande.

### Guida

Un `README.md` nella radice, per chi parte da zero:

1. cosa fa il monitor, con l'avvertenza sulla sicurezza;
2. cosa serve: Raspberry Pi 4, schermo touch HDMI 1024×600, Raspberry Pi OS Lite a 64 bit (Debian 13),
   account EUMETSAT gratuito;
3. preparare la SD con Raspberry Pi Imager: utente, Wi-Fi, SSH;
4. il comando di installazione e le due configurazioni;
5. prima accensione: posizione della stazione, soglie, prova dell'allarme;
6. aggiornare e tornare indietro.

I dettagli restano in `deploy/README.md`, collegato e non ripetuto. Lì la copia con `rsync` resta come
strada per chi sviluppa, e la sezione Telegram indica `telegram_setup.py` al posto del file scritto a mano.

Avvertenza: il monitor è un aiuto. I dati arrivano in ritardo e possono mancare: non sostituisce la
prudenza né un sistema di protezione dai fulmini.

### Licenza

File `LICENSE` con la MIT **[U]**, intestata a `daktari77` **[C]**, e `license = "MIT"` in `pyproject.toml`.
La MIT copre il codice, non Leaflet né i dati scaricati: ogni fonte ha le sue condizioni e il progetto è
nato per uso personale e non commerciale. Il `README.md` lo dice.

## Pubblicazione

Si pubblica un repo nuovo con un solo commit iniziale, senza la storia attuale, che contiene l'email
personale dell'autore in ogni commit **[U]**. Il commit usa l'indirizzo `noreply` di GitHub. Il repo attuale
resta privato e cambia nome in `storm-monitor-dev`, così quello pubblico può chiamarsi `storm-monitor` e
il comando di installazione resta quello scritto sopra **[C]**.

Prima di pubblicare:

1. la configurazione Wi-Fi in corso è conclusa e su `main`;
2. i file pubblicati, documenti di progetto compresi, non contengono credenziali né dati personali;
3. installazione da zero riuscita su una SD nuova.

Rinomina e pubblicazione si fanno solo con il via dell'utente. Sul `main` pubblico vanno solo versioni provate.

## Prove

- Test automatici in `tests/test_deploy.py`: domande alla prima installazione; nessuna domanda
  negli aggiornamenti, con `--rollback` o senza terminale; un errore di configurazione non fa fallire
  l'installazione.
- A mano: la guida seguita alla lettera su una SD nuova.

## Fuori dal lavoro

SD già pronta, configurazione di EUMETSAT e Telegram dallo schermo, storico degli allarmi, altri schermi
o modelli di Raspberry, aggiornamenti automatici, reti Wi-Fi salvate.
