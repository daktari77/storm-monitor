# Condivisione di Storm Monitor: piano di realizzazione

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** un collega radioamatore installa il monitor da una SD vuota con un solo comando e una guida.

**Architecture:** `deploy/install.sh` resta il solo installatore. Alla prima installazione riuscita, se c'è un terminale, propone i due script di configurazione già esistenti. Si aggiungono guida e licenza; alla fine si pubblica un repo nuovo senza storia.

**Tech Stack:** Bash, Python 3.13, pytest, git, `gh`.

**Spec:** `docs/superpowers/specs/2026-12-30-condivisione-design.md`

## Global Constraints

- Testi, commenti e documenti in italiano, con gli accenti corretti.
- Raspberry Pi 4, schermo touch HDMI 1024×600, Raspberry Pi OS Lite a 64 bit (Debian 13), Python 3.13 o successivo.
- Codici di uscita invariati: 0 riuscita, 1 non installata, 3 servizio attivo ma schermo non partito.
- Nessuna domanda negli aggiornamenti, con `--rollback` o senza terminale.
- Licenza MIT intestata a `daktari77`.
- Commit, push, rinomina e pubblicazione solo con il via dell'utente.
- Si parte solo a configurazione Wi-Fi conclusa e nel commit: tocca anche `deploy/README.md`. I suoi file non si modificano né si includono in altri commit.
- Verifica completa (`pytest`, `ruff`) una sola volta, alla fine; nei passi intermedi solo `tests/test_deploy.py`.

## Review Focus

1. Ctrl+C dentro una configurazione: si passa alla domanda dopo e l'uscita resta 0.
2. Una configurazione fallisce, per esempio per un codice sbagliato: uscita 0 e comando per rifarla.
3. Invio a vuoto o risposta non prevista: vale no.
4. Schermo non partito alla prima installazione: uscita 3, nessuna domanda, ma i comandi compaiono.
5. SSH senza terminale (`ssh host comando`): nessuna attesa, solo i comandi.

---

### Task 1: Domande a fine installazione

**Files:**
- Modify: `deploy/install.sh` (`finish`, `activate`, nuove funzioni accanto)
- Test: `tests/test_deploy.py`

**Interfaces:**
- Consumes: `deploy/eumetsat_setup.py` e `deploy/telegram_setup.py`, senza argomenti, uscita 0 se riusciti.
- Produces: `offer_setup` (fa le domande), `setup_command SCRIPT` (stampa `sudo python3 $PREFIX/deploy/SCRIPT`).

- [ ] **Step 1: Estendere l'ambiente di prova**

Gli script finti si scrivono in `Host.__init__`, in `folder / "setup"`, come `eumetsat_setup.py` e `telegram_setup.py`; `build` in `FAKE_BUILD` li copia con `cp "$STORM_TEST_DIR"/setup/*.py "$1/deploy/"`. Contenuto di ognuno, con `NAME` uguale a `eumetsat` o `telegram`:

```python
import os, signal, sys
with open(os.path.join(os.environ["STORM_TEST_DIR"], "asked"), "a") as file:
    file.write("NAME\n")
if os.environ.get("SETUP") == "ctrl-c":
    os.killpg(0, signal.SIGINT)
    signal.pause()
sys.exit(os.environ.get("SETUP") == "fail")
```

In `FAKE_SYSTEMCTL` aggiungere: `"is-active --quiet storm-kiosk.service") [[ ! -e $dir/kiosk-broken ]] ;;`

Aggiungere `Host.install_on_terminal(self, answers: str, *args: str, version: str, setup: str = "") -> tuple[int, str]`: stesso comando e ambiente di `install`, più `SETUP`; `stdin`, `stdout` e `stderr` su uno pseudo-terminale (`pty.openpty`), `start_new_session=True` e terminale di controllo impostato con `fcntl.ioctl(0, termios.TIOCSCTTY, 0)` in `preexec_fn`. Scrive `answers` prima di aspettare la fine, legge l'uscita fino a `EIO`, restituisce codice e testo. Aggiungere `Host.asked(self) -> list[str]`: le righe di `asked`, vuota se il file manca.

- [ ] **Step 2: Scrivere i test**

```python
EUMETSAT = "deploy/eumetsat_setup.py"
TELEGRAM = "deploy/telegram_setup.py"


def test_first_install_runs_only_the_accepted_setup(host):
    code, output = host.install_on_terminal("s\nn\n", version="1")
    assert code == 0, output
    assert host.asked() == ["eumetsat"]
    assert f"sudo python3 {host.current}/{TELEGRAM}" in output
    assert f"sudo python3 {host.current}/{EUMETSAT}" not in output


def test_empty_or_unknown_answer_means_no(host):
    code, output = host.install_on_terminal("\nforse\n", version="1")
    assert code == 0, output
    assert host.asked() == []
    assert EUMETSAT in output and TELEGRAM in output


@pytest.mark.parametrize("setup", ["fail", "ctrl-c"])
def test_failed_setup_does_not_fail_the_install(host, setup):
    code, output = host.install_on_terminal("s\ns\n", version="1", setup=setup)
    assert code == 0, output
    assert host.asked() == ["eumetsat", "telegram"]
    assert EUMETSAT in output and TELEGRAM in output
    assert host.running()


def test_update_and_rollback_never_ask(host):
    host.install(version="1")
    for args, version in (((), "2"), (("--rollback",), "")):
        code, output = host.install_on_terminal("s\ns\n", *args, version=version)
        assert code == 0, output
        assert "[s/N]" not in output
    assert host.asked() == []


def test_without_terminal_only_prints_the_commands(host):
    result = host.install(version="1")
    assert result.returncode == 0
    assert "[s/N]" not in result.stdout + result.stderr
    assert EUMETSAT in result.stdout and TELEGRAM in result.stdout
    assert host.asked() == []


def test_screen_failure_on_first_install_still_prints_the_commands(host):
    (host.folder / "kiosk-broken").touch()
    code, output = host.install_on_terminal("s\ns\n", version="1")
    assert code == 3
    assert "[s/N]" not in output
    assert EUMETSAT in output and TELEGRAM in output
```

- [ ] **Step 3: Verificare che falliscano**

Run: `.venv/bin/pytest tests/test_deploy.py -q 2>&1 | tail -n 30`
Expected: falliscono i test nuovi, tranne `test_update_and_rollback_never_ask` che passa già; i vecchi passano.

- [ ] **Step 4: Realizzare in `deploy/install.sh`**

- `activate` ricorda se `$PREFIX` mancava e lo comunica a `finish`; `rollback` non cambia comportamento.
- `finish`, solo alla prima installazione: se lo schermo non parte, stampa i due comandi e poi esce con 3; altrimenti, dopo il messaggio, chiama `offer_setup`.
- `offer_setup` senza terminale (`[[ -t 0 && -t 1 ]]` falso) stampa i due comandi e ritorna.
- Con il terminale, prima delle domande: `trap - HUP TERM PIPE`, `trap : INT`, `exec 9>&-`. `trap : INT` e non `trap - INT`: così Ctrl+C ferma lo script figlio ma non l'installatore (già provato su questa macchina).
- Domande, testo esatto: `Senza accesso a EUMETSAT l'allarme fulmini non funziona. Configurarlo ora? [s/N] ` e `Configurare gli avvisi Telegram? [s/N] `. Valgono sì `s`, `S`, `si`, `sì`; ogni altra risposta, o la fine dell'input, vale no.
- Un no o un errore dello script stampa `Per farlo dopo: ` seguito da `setup_command`.

- [ ] **Step 5: Verificare che passino**

Run: `.venv/bin/pytest tests/test_deploy.py -q 2>&1 | tail -n 30`
Expected: tutti passati.

### Task 2: Guida e licenza

**Files:**
- Create: `README.md`, `LICENSE`
- Modify: `pyproject.toml`, `deploy/README.md` (sezioni «Installare e aggiornare» e «Notifiche Telegram»)
- Test: `tests/test_deploy.py`

**Interfaces:**
- Consumes: le domande del Task 1.

- [ ] **Step 1: Scrivere il test**

La guida e l'installazione non devono divergere:

```python
def test_guide_gives_the_real_install_command():
    guide = (DEPLOY.parent / "README.md").read_text()
    assert (
        "sudo apt install -y git && git clone https://github.com/daktari77/storm-monitor"
        " && sudo bash storm-monitor/deploy/install.sh"
    ) in guide
    assert "git -C storm-monitor pull --ff-only && sudo bash storm-monitor/deploy/install.sh" in guide
    for path in re.findall(r"\]\((?!https?:)([^)#]+)", guide):
        assert (DEPLOY.parent / path).exists(), path
```

Run: `.venv/bin/pytest tests/test_deploy.py -q -k guide 2>&1 | tail -n 5`
Expected: FAIL, `README.md` non esiste.

- [ ] **Step 2: Licenza**

`LICENSE`: testo standard della MIT, `Copyright (c) 2026 daktari77`. In `pyproject.toml`: `license = "MIT"`, `license-files = ["LICENSE"]`, `readme = "README.md"` e `requires = ["setuptools>=77", "wheel"]`, perché le versioni precedenti rifiutano questa forma di `license`.

- [ ] **Step 3: `README.md`**

Le sei sezioni elencate nella spec, in quell'ordine, poi «Licenza e dati». Da includere:

- l'avvertenza sulla sicurezza della spec, nella prima schermata;
- Raspberry Pi Imager: Raspberry Pi OS Lite (64-bit), nome utente, Wi-Fi con paese, SSH attivo;
- EUMETSAT: registrarsi prima su <https://user.eumetsat.int>;
- Telegram: creare il bot con `@BotFather` (`/newbot`) e copiare il token; dopo la configurazione attivare «Notifiche Telegram» in Impostazioni > Telefono, perché è spento di fabbrica, e provare con «Invia messaggio di prova»;
- prima accensione, con i nomi a schermo: Posizione, Soglie, «Prova allarme» in Suono e notte;
- codice con licenza MIT; Leaflet e dati hanno condizioni proprie, elencate in Impostazioni > Informazioni; progetto nato per uso personale e non commerciale;
- collegamento a `deploy/README.md` per i dettagli, senza ripeterli.

- [ ] **Step 4: `deploy/README.md`**

«Installare e aggiornare»: prima `git clone` e `git pull`, poi `rsync` come strada per chi sviluppa. «Notifiche Telegram»: `sudo python3 /opt/storm-monitor/deploy/telegram_setup.py` al posto del file scritto a mano. Il resto non cambia.

- [ ] **Step 5: Verifica completa**

Run: `.venv/bin/ruff check . | tail -n 5; .venv/bin/ruff format --check . | tail -n 5; .venv/bin/pytest -q 2>&1 | tail -n 15; node --test tests/*.mjs 2>&1 | grep -E '^# (pass|fail)'; bash -n deploy/install.sh`
Expected: nessun errore, nessun test fallito.

- [ ] **Step 6: Commit, solo con il via dell'utente**

```bash
git add -- README.md LICENSE pyproject.toml deploy/install.sh deploy/README.md tests/test_deploy.py docs/superpowers/specs/2026-12-30-condivisione-design.md docs/superpowers/plans/2026-12-30-condivisione.md
git commit -m "Prepara il progetto per la condivisione"
```

### Task 3: Pubblicazione

Ogni passo dal 3 in poi richiede il via esplicito dell'utente.

**Files:** nessuno nel progetto.

- [ ] **Step 1: Esportare i file del commit da pubblicare**

`git archive HEAD | tar -x -C CARTELLA`, con `CARTELLA` nuova e vuota nello scratchpad.

- [ ] **Step 2: Cercare dati personali in `CARTELLA`**

Cercare l'email di `git config user.email`, nome e cognome dell'utente, token (`[0-9]{8,}:[A-Za-z0-9_-]{30,}`), `refresh_token` con un valore, indirizzi di rete. Chiedere all'utente se `QTH` in `tests/test_alarm_service.py` e le coordinate nei documenti sono la sua posizione vera: in quel caso sostituirle prima, nel progetto, e ripetere dal passo 1.

- [ ] **Step 3: Prova su una SD nuova, con l'utente**

Seguire `README.md` alla lettera. Il repo non è ancora pubblico: al posto di `git clone`, copiare `CARTELLA` con `rsync` in `storm-monitor/`. Riuscita: monitor sullo schermo, fulmini disponibili, «Prova allarme» suona, messaggio di prova su Telegram ricevuto. Ogni punto poco chiaro si corregge nella guida.

- [ ] **Step 4: Rinominare il repo privato**

```bash
gh repo rename storm-monitor-dev --repo daktari77/storm-monitor --yes
git remote set-url origin https://github.com/daktari77/storm-monitor-dev
```

- [ ] **Step 5: Creare e pubblicare il repo nuovo**

In `CARTELLA`, riesportata se qualcosa è cambiato:

```bash
git init -b main && git add -A
git -c user.name=daktari77 -c user.email=7127661+daktari77@users.noreply.github.com commit -m "Prima versione pubblica"
git log --format='%an %ae %cn %ce'   # solo daktari77 e l'indirizzo noreply
gh repo create daktari77/storm-monitor --public --source . --push
```

- [ ] **Step 6: Controllo finale**

Da una cartella vuota, senza credenziali: `git -c credential.helper= clone https://github.com/daktari77/storm-monitor`, poi `bash storm-monitor/deploy/install.sh --check CARTELLA_NUOVA`.
Expected: «Costruzione e prova riuscite».
