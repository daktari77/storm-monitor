# Storm Monitor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Monitor touch 1024×600 sempre acceso con mappa meteo, allarme fulmini (schermo, suono, telefono), satelliti e propagazione.

**Architecture:** Un servizio FastAPI scarica le fonti in task asyncio indipendenti, tiene l'ultimo dato valido in RAM e valuta l'allarme con una macchina a stati pura. La pagina Leaflet riceve lo stato via WebSocket. Chromium gira in `cage` come servizio systemd separato.

**Tech Stack:** Python 3.13, FastAPI, uvicorn, httpx, pydantic, numpy, Pillow, pyproj, skyfield, pytest; Leaflet e JavaScript senza build; systemd, cage, Chromium.

**Spec:** `docs/superpowers/specs/2026-12-29-storm-monitor-design.md`

## Global Constraints

- Schermo 1024×600 orizzontale a scala 1; bersagli touch da almeno 60 px; nessuna funzione solo tramite gesti. (I Task 5-7 sono nati a 800×480 e 48 px; il Task 12 li adegua.)
- Interfaccia, commenti e documentazione in italiano; identificatori in inglese.
- Nessun uso dei dati di Blitzortung: le sue regole vietano gli avvisi di temporale.
- La mancanza di dati non produce mai «Sereno» né un cessato allarme.
- Scritte esatte: «DATI FULMINI NON DISPONIBILI», «OSSERVAZIONE IN CORSO», «PROVA», «Silenzia».
- Soglie predefinite: attenzione 50 km, allarme 20 km, finestra 30 minuti.
- Modifiche accettate solo da loopback. Nessuna porta verso internet.
- Librerie e mappa di base servite in locale, mai da CDN.
- Locator, coordinate e token non compaiono in notifiche, log o richieste esterne.
- Test senza rete: le fonti si provano con file campione in `tests/fixtures/` e `httpx.MockTransport`.
- `make check` esegue lint e test in parallelo (`pytest -n auto`) e resta sotto il minuto.

## Review Focus

- Orologio che salta dopo il boot (il Pi 4 non ha RTC): i 30 minuti si contano col tempo monotonico; nessun «Sereno» anticipato. Test nel Task 3.
- Cambio di QTH o soglie durante un allarme: i fulmini recenti si rivalutano, l'allarme non sparisce in silenzio. Test nel Task 3.
- `settings.json` corrotto o troncato dopo un blackout: il servizio parte, usa i valori predefiniti, conserva il file guasto e chiede il QTH. Test nel Task 2.
- Risposta 200 con HTML o JSON incompleto: resta l'ultimo dato valido, con la sua ora, e la fonte risulta in errore. Test nel Task 4.
- WebSocket caduto con la pagina ancora visibile: entro 15 s compare «CONNESSIONE PERSA» e lo stato fulmini non resta verde. Test nel Task 5.

## File Structure

| Percorso | Responsabilità |
|---|---|
| `storm_monitor/geo.py` | Locator, distanza, direzione |
| `storm_monitor/settings.py` | Modello, lettura e scrittura delle impostazioni |
| `storm_monitor/feeds.py` | Ciclo di aggiornamento e stato di ogni fonte |
| `storm_monitor/lightning/alarm.py` | Macchina a stati pura |
| `storm_monitor/lightning/source.py` | Interfaccia della fonte, fonte assente, fonte di prova |
| `storm_monitor/lightning/service.py` | Collega fonte, stati, suono, notifiche e salvataggio |
| `storm_monitor/sound.py`, `notify.py` | Audio e Telegram |
| `storm_monitor/sources/*.py` | Una fonte per file: `radar_dpc`, `rainviewer`, `quakes`, `space_weather`, `satellites` |
| `storm_monitor/passes.py`, `propagation.py` | Calcolo dei passaggi, stima delle bande |
| `storm_monitor/app.py` | API, WebSocket, avvio |
| `storm_monitor/static/` | `index.html`, `css/app.css`, `js/{main,map,alarm,satellites,radio,settings}.js`, `vendor/`, `basemap/` |
| `deploy/` | Unità systemd, `install.sh`, guida |

---

### Task 1: Scheletro del progetto e geografia

**Files:** Create `pyproject.toml`, `Makefile`, `.gitignore`, `storm_monitor/__init__.py`, `storm_monitor/geo.py`; Test `tests/test_geo.py`

**Interfaces — Produces:**
- `locator_to_latlon(locator: str) -> tuple[float, float]` (centro del quadrato, 4 o 6 caratteri, `ValueError` se non valido)
- `latlon_to_locator(lat: float, lon: float) -> str` (6 caratteri)
- `distance_km(lat1, lon1, lat2, lon2) -> float`, `bearing_deg(lat1, lon1, lat2, lon2) -> float`
- `compass_it(deg: float) -> str` (N, NE, E, SE, S, SO, O, NO)

- [ ] **Step 1: Test che falliscono**

```python
def test_locator():
    assert locator_to_latlon("JN61") == pytest.approx((41.5, 13.0))
    assert locator_to_latlon("jn61fv") == pytest.approx((41.8958, 12.4583), abs=1e-3)
    assert latlon_to_locator(41.8958, 12.4583) == "JN61fv"

@pytest.mark.parametrize("bad", ["", "JN6", "ZZ99", "JN61zz", "1234"])
def test_locator_invalid(bad):
    with pytest.raises(ValueError):
        locator_to_latlon(bad)

def test_distance_and_bearing():
    assert distance_km(41.9, 12.5, 45.46, 9.19) == pytest.approx(477, abs=3)
    assert bearing_deg(0, 0, 0, 1) == pytest.approx(90)
    assert [compass_it(d) for d in (0, 45, 225, 270, 315, 359)] == ["N", "NE", "SO", "O", "NO", "N"]
```

- [ ] **Step 2:** `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest tests/test_geo.py`. Atteso: FAIL, modulo assente.
- [ ] **Step 3:** Implementare `geo.py` con raggio terrestre 6371 km. In `pyproject.toml` dichiarare le librerie del Tech Stack e, in `dev`, `pytest`, `pytest-asyncio`, `pytest-xdist`, `ruff`. `make check` lancia `ruff check` e `pytest -n auto -q`.
- [ ] **Step 4:** `make check`. Atteso: tutto verde.
- [ ] **Step 5:** Commit «Aggiunge scheletro del progetto e calcoli geografici».

### Task 2: Impostazioni

**Files:** Create `storm_monitor/settings.py`; Test `tests/test_settings.py`

**Interfaces — Produces:**
- `Settings` (pydantic): `qth_lat: float | None = None`, `qth_lon: float | None = None`, `attention_km: int = 50`, `alarm_km: int = 20`, `volume: int = 80`, `night_sound: bool = True`, `night_start: str = "23:00"`, `night_end: str = "07:00"`, `satellites: list[int] = [25544]`, `notifications: bool = False`
- `SettingsStore(path: Path)` con `.current: Settings`, `.update(changes: dict) -> Settings`
- `is_night(settings: Settings, local: datetime.time) -> bool`

- [ ] **Step 1: Test che falliscono**

```python
def test_roundtrip(tmp_path):
    p = tmp_path / "settings.json"
    SettingsStore(p).update({"qth_lat": 41.9, "qth_lon": 12.5})
    assert SettingsStore(p).current.qth_lat == 41.9

def test_corrupt_file_is_kept_and_defaults_used(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text('{"qth_lat": 41.')
    assert SettingsStore(p).current.qth_lat is None
    assert (tmp_path / "settings.json.corrupt").read_text() == '{"qth_lat": 41.'

@pytest.mark.parametrize("bad", [
    {"alarm_km": 60}, {"qth_lat": 91, "qth_lon": 0}, {"qth_lat": 41.9}, {"volume": 101}, {"night_start": "25:00"}])
def test_invalid_update_changes_nothing(tmp_path, bad):
    s = SettingsStore(tmp_path / "settings.json")
    with pytest.raises(ValueError):
        s.update(bad)
    assert s.current == Settings()

def test_iss_always_included(tmp_path):
    assert SettingsStore(tmp_path / "s.json").update({"satellites": [7530]}).satellites == [25544, 7530]

def test_night_crosses_midnight():
    assert is_night(Settings(), time(2, 0)) and is_night(Settings(), time(23, 0))
    assert not is_night(Settings(), time(7, 0))
```

- [ ] **Step 2:** `.venv/bin/pytest tests/test_settings.py`. Atteso: FAIL.
- [ ] **Step 3:** Implementare. Scrittura atomica: file temporaneo nella stessa cartella, `fsync`, `os.replace`. Campi sconosciuti rifiutati.
- [ ] **Step 4:** `make check`. Atteso: verde.
- [ ] **Step 5:** Commit «Aggiunge le impostazioni persistenti».

### Task 3: Macchina a stati dell'allarme

**Files:** Create `storm_monitor/lightning/__init__.py`, `storm_monitor/lightning/alarm.py`; Test `tests/test_alarm.py`

**Interfaces — Consumes:** `distance_km`, `bearing_deg` (Task 1). **Produces:**
- `Strike(lat: float, lon: float, age_s: float = 0.0)`
- `Level`: `NONE`, `ATTENTION`, `ALARM`; `Event`: `ATTENTION_STARTED`, `ALARM_STARTED`, `ALARM_CLEARED`, `DATA_LOST`
- `Snapshot`: `level`, `display` (`"clear" | "observing" | "attention" | "alarm" | "unavailable"`), `source_ok: bool`, `observing_left_s: int`, `last_distance_km`, `last_bearing_deg`, `last_age_s` (`None` se assenti)
- `AlarmMachine(attention_km, alarm_km, window_s=1800, lost_after_s=60)` con `configure(qth, attention_km, alarm_km, now)`, `set_source(ok: bool, now) -> list[Event]`, `on_strike(strike, now) -> list[Event]`, `tick(now) -> list[Event]`, `restore(level, now)`, `snapshot(now) -> Snapshot`

`now` è sempre `time.monotonic()`, mai l'ora di sistema. Le distanze derivano dai fulmini conservati per 30 minuti, così `configure` li rivaluta.

- [ ] **Step 1: Test che falliscono**

```python
QTH = (42.0, 12.5)
NEAR, MID, FAR = (42.09, 12.5), (42.36, 12.5), (43.0, 12.5)   # circa 10, 40, 111 km

def machine(ok=True):
    m = AlarmMachine(50, 20)
    m.configure(QTH, 50, 20, now=0)
    if ok: m.set_source(True, 0)
    return m

def test_never_clear_without_full_observation():
    assert machine(ok=False).snapshot(9999).display == "unavailable"
    m = machine()
    assert m.snapshot(1799).display == "observing"
    assert m.snapshot(1800).display == "clear"

def test_reconnection_restarts_observation():
    m = machine(); m.set_source(False, 2000); m.set_source(True, 2010)
    assert m.snapshot(2011).display == "observing"

def test_levels():
    m = machine()
    assert m.on_strike(Strike(*FAR), 10) == []
    assert m.on_strike(Strike(*MID), 20) == [Event.ATTENTION_STARTED]
    assert m.on_strike(Strike(*NEAR), 30) == [Event.ALARM_STARTED]
    assert m.on_strike(Strike(*NEAR), 40) == []

def test_clear_after_last_near_strike():
    m = machine(); m.on_strike(Strike(*NEAR), 10); m.on_strike(Strike(*NEAR), 1000)
    assert m.tick(2799) == []
    assert m.tick(2800) == [Event.ALARM_CLEARED]

def test_alarm_falls_back_to_attention():
    m = machine(); m.on_strike(Strike(*NEAR), 0); m.on_strike(Strike(*MID), 1000)
    assert m.tick(1800) == [Event.ALARM_CLEARED]
    assert m.snapshot(1800).display == "attention"

def test_data_loss_never_clears_and_warns_once():
    m = machine(); m.on_strike(Strike(*NEAR), 0); m.set_source(False, 100)
    assert m.tick(159) == [] and m.tick(160) == [Event.DATA_LOST] and m.tick(9999) == []
    s = m.snapshot(9999)
    assert s.level is Level.ALARM and not s.source_ok
    m.set_source(True, 10000)
    assert m.tick(11799) == [] and m.tick(11800) == [Event.ALARM_CLEARED]

def test_data_loss_when_quiet_is_silent():
    m = machine(); m.set_source(False, 100)
    assert m.tick(500) == []

def test_restore_survives_restart():
    m = AlarmMachine(50, 20); m.configure(QTH, 50, 20, 0); m.restore(Level.ALARM, 0)
    assert m.tick(5000) == [Event.DATA_LOST]
    m.set_source(True, 6000)
    assert m.tick(7799) == [] and m.tick(7800) == [Event.ALARM_CLEARED]

def test_moving_qth_reevaluates_recent_strikes():
    m = machine(); m.on_strike(Strike(*FAR), 10)
    m.configure(FAR, 50, 20, 20)
    assert m.snapshot(20).level is Level.ALARM

def test_narrowing_threshold_during_alarm_keeps_it():
    m = machine(); m.on_strike(Strike(*NEAR), 10); m.configure(QTH, 60, 5, 20)
    assert m.tick(1809) == [] and m.snapshot(1809).level is Level.ALARM
    assert m.tick(1810) == [Event.ALARM_CLEARED]

def test_late_strike_counts_from_its_real_time():
    m = machine(); m.on_strike(Strike(*NEAR, age_s=600), 1000)
    assert m.tick(2200) == [Event.ALARM_CLEARED]
```

- [ ] **Step 2:** `.venv/bin/pytest tests/test_alarm.py`. Atteso: FAIL.
- [ ] **Step 3:** Implementare `alarm.py`, senza I/O. `configure` può alzare il livello subito; lo abbassa solo `tick`, 30 minuti dopo l'ultimo fulmine che lo ha causato (istante conservato a parte, non ricalcolato con le nuove soglie) e con almeno 30 minuti di osservazione continua. Fulmini più vecchi della finestra: ignorati. Senza QTH: `display` è `"unavailable"`.
- [ ] **Step 4:** `make check`. Atteso: verde.
- [ ] **Step 5:** Commit «Aggiunge la macchina a stati dell'allarme fulmini».

### Task 4: Ciclo delle fonti, terremoti e meteo spaziale

**Files:** Create `storm_monitor/feeds.py`, `storm_monitor/sources/{__init__,quakes,space_weather}.py`, `tests/fixtures/*`; Test `tests/test_feeds.py`, `tests/test_quakes.py`, `tests/test_space_weather.py`

**Interfaces — Produces:**
- `Feed(name: str, interval_s: int, fetch: Callable[[httpx.AsyncClient], Awaitable[T]])` con `.value: T | None`, `.updated_at: datetime | None` (UTC), `.error: str | None`, `.stale: bool`, `async refresh(client) -> bool`, `async run(client, on_change)`, `next_delay_s() -> float`
- `Quake(id, time, lat, lon, depth_km, magnitude, place)`; `parse_ingv(text) -> list[Quake]`, `parse_usgs(data) -> list[Quake]`, `merge_quakes(ingv, usgs, now) -> list[Quake]`
- `SpaceWeather(sfi, a_index, k_index, ssn, xray_class, kp_forecast: list[tuple[datetime, float]])`; `parse_wwv(text) -> dict`, `xray_class(flux: float) -> str`, `parse_kp_forecast(data) -> list[tuple[datetime, float]]`, `parse_ssn(data) -> int`

- [ ] **Step 1:** Salvare le risposte reali di INGV, USGS, `wwv.txt`, raggi X, previsione Kp e SSN in `tests/fixtures/`, ridotte a pochi elementi.
- [ ] **Step 2: Test che falliscono**

```python
@pytest.mark.parametrize("body", ["<html>errore</html>", "{", "{}"])
async def test_bad_reply_keeps_last_value(body):
    # prima risposta valida, seconda `body` con stato 200
    feed, client = usgs_feed_replying(VALID_USGS, body)
    await feed.refresh(client); before, when = feed.value, feed.updated_at
    assert await feed.refresh(client) is False
    assert feed.value == before and feed.updated_at == when and feed.error

def test_stale_after_three_intervals():        # interval_s=60: a 180 s False, a 181 s True
def test_backoff_doubles_and_is_capped():      # errori: 60, 120, 240 ... massimo 900 s; dopo un successo 60

def test_merge_quakes():
    # INGV entro 35-48°N, 6-19°E da M 2.0; altrove solo USGS da M 5.0; solo ultime 24 h; nessun doppione
def test_wwv():
    assert parse_wwv(WWV) == {"sfi": 105, "a_index": 6, "k_index": 3.0}
def test_xray_class():
    assert [xray_class(f) for f in (5e-8, 2.5e-7, 1e-6, 3.2e-5, 1.2e-4)] == ["A5.0", "B2.5", "C1.0", "M3.2", "X1.2"]
def test_kp_forecast_excludes_observed():      # tutte le righe rese hanno observed == "predicted"
def test_ssn_uses_latest_date():               # righe in ordine sparso: vince la Obsdate più recente
```

- [ ] **Step 3:** `.venv/bin/pytest tests/test_feeds.py tests/test_quakes.py tests/test_space_weather.py`. Atteso: FAIL.
- [ ] **Step 4:** Implementare con URL e intervalli della tabella «Fonti dati» della spec. Timeout 15 s, risposta massima 10 MB. Per i raggi X usare `energy == "0.1-0.8nm"`. `User-Agent` generico: `storm-monitor/1.0`. Le etichette dei luoghi restano testo semplice.
- [ ] **Step 5:** `make check`. Atteso: verde. Commit «Aggiunge il ciclo delle fonti, terremoti e meteo spaziale».

### Task 5: Server, pagina base e mappa

**Files:** Create `storm_monitor/app.py`, `storm_monitor/static/**`, `tools/build_basemap.py`; Test `tests/test_app.py`, `tests/test_connection.mjs`

**Interfaces — Consumes:** `SettingsStore`, `Feed`, `merge_quakes`. **Produces:**
- `create_app(data_dir: Path, start_feeds: bool = True) -> FastAPI`; avvio: `uvicorn --factory storm_monitor.app:main_app --host 0.0.0.0 --port 8080`
- `GET /api/state`; `WS /ws` invia lo stesso oggetto a ogni variazione e almeno ogni 5 s: `{server_time, clock_synced, settings, lightning, quakes, space_weather, feeds: {nome: {updated_at, stale, error}}}`
- `PUT /api/settings`, protetto dalla dipendenza `local_only`, riusata da ogni rotta che modifica
- JS: `connectionState(lastMessageMs, nowMs) -> "ok" | "lost"` in `js/main.js`; `registerPage(name, {show, update})`

- [ ] **Step 1: Test che falliscono**

```python
def test_lan_can_read_but_not_write(app):
    lan = TestClient(app, client=("192.168.1.50", 5000))
    assert lan.get("/api/state").status_code == 200
    assert lan.put("/api/settings", json={"volume": 10}).status_code == 403
def test_forwarded_header_does_not_bypass(app):      # X-Forwarded-For: 127.0.0.1 dalla LAN -> 403
def test_foreign_host_or_origin_rejected(app):       # da loopback, Host o Origin diversi da localhost/127.0.0.1 -> 403
def test_local_update(app):                          # 200, e /api/state riflette il valore
def test_invalid_update_is_422(app):                 # alarm_km 60 -> 422, stato invariato
def test_lan_state_hides_precise_qth(app):           # dalla LAN qth_lat/qth_lon arrotondati a 1 decimale
def test_no_external_assets():                       # nessun src/href http(s) in static/index.html
```

```js
test("connessione persa dopo 15 s", () => {
  assert.equal(connectionState(0, 14999), "ok");
  assert.equal(connectionState(0, 15001), "lost");
});
```

- [ ] **Step 2:** `.venv/bin/pytest tests/test_app.py & node --test tests/test_connection.mjs & wait`. Atteso: FAIL.
- [ ] **Step 3:** Implementare `app.py`. Uvicorn senza `--proxy-headers`. `clock_synced` legge `timedatectl show -p NTPSynchronized` ogni 60 s.
- [ ] **Step 4:** `tools/build_basemap.py` scarica da Natural Earth (pubblico dominio) confini, province e città 1:10m per 30-60°N, 10°O-30°E, e i confini mondiali 1:110m; scrive GeoJSON in `static/basemap/`, meno di 3 MB in tutto. I file generati si includono nel repository.
- [ ] **Step 5:** Pagina: barra inferiore da 56 px con le quattro voci, tema scuro, livelli e zoom come nello schizzo della spec, cerchi alle due soglie, zoom iniziale su 150 km attorno al QTH, pulsante ⌖, terremoti con raggio per magnitudo e colore per età. Ritorno alla Mappa dopo 2 minuti senza tocchi. Leaflet in `vendor/`, `preferCanvas: true`. Testi esterni solo con `textContent`.
- [ ] **Step 6:** Pagina Impostazioni: QTH da locator, coordinate o tocco sulla mappa; soglie, volume, notte, stato delle fonti, attribuzioni; tastiera a schermo propria. Si apre da sola se manca il QTH. Dalla LAN i campi sono in sola lettura.
- [ ] **Step 7:** `make check` esteso con `node --test tests/*.mjs`. Atteso: verde. Aprire la pagina a 800×480: nessuno scorrimento orizzontale, nessun bersaglio sotto 48 px, «CONNESSIONE PERSA» fermando il server.
- [ ] **Step 8:** Commit «Aggiunge server, mappa e impostazioni».

### Task 6: Radar

**Files:** Create `storm_monitor/sources/radar_dpc.py`, `storm_monitor/sources/rainviewer.py`; Modify `storm_monitor/app.py`, `static/js/map.js`; Test `tests/test_radar.py`

**Interfaces — Produces:**
- `render_sri(tiff: bytes) -> RadarFrame`; `RadarFrame(png: bytes, bounds: tuple[float, float, float, float])` (sud, ovest, nord, est, da applicare in EPSG:3857)
- `RadarHistory` con al massimo 13 fotogrammi (un'ora più l'attuale); `sample_mm_h(tiff: bytes, lat, lon) -> float | None`
- `dpc_covers(lat, lon) -> bool`; `parse_rainviewer(data) -> list[tuple[datetime, str]]` (ora, modello URL delle tile)
- `GET /api/radar` → `{provider: "dpc" | "rainviewer", frames: [{time, url, bounds?}]}`; `GET /api/radar/{epoch_ms}.png`

- [ ] **Step 1: Test che falliscono**

```python
# synthetic_sri(): GeoTIFF 1200×1400 con i tag osservati, -9999 ovunque, 0 in un rettangolo, 10 mm/h nella cella su (42.0, 12.5)
def test_known_point_lands_in_place():
    frame = render_sri(synthetic_sri())
    assert alpha_at(frame, 42.0, 12.5) > 0
    assert alpha_at(frame, 42.1, 12.5) == 0
def test_nodata_differs_from_no_rain():
    assert sample_mm_h(synthetic_sri(), *NODATA_POINT) is None
    assert sample_mm_h(synthetic_sri(), *DRY_POINT) == 0
def test_unexpected_projection_is_refused():     # origine diversa da 42/12.5 -> ValueError
def test_oversized_tiff_is_refused():            # 20000×20000 -> ValueError, prima della decodifica
def test_download_url_host_is_checked():         # URL non https su *.amazonaws.com -> ValueError
def test_fallback_when_dpc_stale_or_outside():   # provider == "rainviewer"
def test_rainviewer_max_zoom_is_7():
```

- [ ] **Step 2:** `.venv/bin/pytest tests/test_radar.py`. Atteso: FAIL.
- [ ] **Step 3:** Implementare. Per ogni pixel di uscita in EPSG:3857 si calcola la cella sorgente con `pyproj` (`+proj=tmerc +lat_0=42 +lon_0=12.5 +ellps=WGS84`), vicino più prossimo; la griglia di indici si calcola una volta sola. Elaborazione in un thread. Scala: trasparente sotto 0.1 mm/h, poi soglie 0.1, 1, 2, 5, 10, 20, 50, 100. Zona senza dato: velatura grigia leggera.
- [ ] **Step 4:** All'avvio scaricare i fotogrammi dell'ultima ora a passi di 5 minuti, due per volta. In `map.js` riproduzione con ora del fotogramma, pausa di 2 s sull'ultimo e nome del fornitore. Le tile RainViewer le chiede il browser, con `maxNativeZoom: 7`.
- [ ] **Step 5:** `make check`, poi confronto a vista con `mappe.protezionecivile.gov.it` nello stesso istante. Commit «Aggiunge il radar con riserva RainViewer».

### Task 7: Allarme completo con suono e telefono

**Files:** Create `storm_monitor/lightning/{source,service}.py`, `storm_monitor/{sound,notify}.py`, `tools/make_sounds.py`, `storm_monitor/sounds/{alarm,data_lost}.wav`, `static/js/alarm.js`; Modify `storm_monitor/app.py`, `static/js/{map,settings}.js`; Test `tests/test_alarm_service.py`, `tests/test_sound.py`, `tests/test_notify.py`

**Interfaces — Consumes:** `AlarmMachine`, `Event`, `Snapshot`, `Strike`, `SettingsStore`. **Produces:**
- `LightningSource` (Protocol): `async run(on_strike: Callable[[Strike], None], on_status: Callable[[bool], None])`; `UnavailableSource` (stato sempre `False`)
- `AlarmService(settings, source, sound, notifier, state_path)` con `async run()`, `silence()`, `async test()`, `state() -> dict`
- `SoundPlayer.play(name: Literal["alarm", "data_lost"], volume: int)`; `AlarmSchedule.due(now) -> bool`
- `TelegramNotifier(credentials: Path, client)` con `async send(text: str) -> bool`, `.last_error: str | None`
- `POST /api/alarm/silence`, `POST /api/alarm/test`, `POST /api/notify/test`, tutte con `local_only`

- [ ] **Step 1: Test che falliscono**

```python
def test_schedule():                       # suona a 0, 120, 240, 360, 480 s; mai da 600 s in poi
def test_silence_lasts_until_cleared():    # nuovi fulmini non riattivano il suono; dopo cessato e nuovo allarme sì
def test_night_sound_off():                # night_sound False e notte: nessun suono, banner e telefono attivi
def test_level_survives_restart():         # nuovo AlarmService sullo stesso state_path: livello ALARM
def test_corrupt_state_file_starts():      # parte, senza eccezioni, display mai "clear"
def test_player_failure_does_not_stop_service():   # aplay assente: errore nello stato, banner attivo
def test_drill_never_touches_real_state(): # test(): "drill": True, livello reale invariato, messaggio che inizia con "PROVA"
def test_drill_refused_during_real_alarm():        # 409

def test_messages():
    assert alarm_text(12.4, 315) == "⚡ ALLARME: fulmine a 12 km, direzione NO. Stacca le antenne se puoi farlo in sicurezza."
    assert CLEARED_TEXT == "Cessato allarme: nessun fulmine entro la soglia da 30 minuti."
    assert LOST_TEXT == "Dati fulmini interrotti durante un'allerta. Assenza di avvisi non significa sereno."
def test_no_coordinates_or_locator_in_messages():
def test_token_never_in_error_or_log(caplog):      # errore HTTP con URL contenente il token
def test_retry_stops_after_10_minutes():
def test_expired_alarm_message_is_dropped():       # allarme cessato prima dell'invio: non parte
def test_no_notification_for_attention_only():
```

- [ ] **Step 2:** `.venv/bin/pytest tests/test_alarm_service.py tests/test_sound.py tests/test_notify.py`. Atteso: FAIL.
- [ ] **Step 3:** Implementare. Suono: `aplay` lanciato senza shell, WAV di 10 s (allarme) e 1,5 s (dati persi), volume applicato ai campioni. Credenziali: JSON `{"token", "chat_id"}` nel percorso indicato da `STORM_TELEGRAM_FILE`; il logger di `httpx` va a `WARNING`. Stato su disco solo ai cambi di livello. `tick` ogni secondo.
- [ ] **Step 4:** Interfaccia: i cinque stati nella barra in alto; bordo giallo per attenzione; banner rosso con distanza, direzione, «Silenzia» e «Riduci»; fulmini degli ultimi 30 minuti colorati per età; «PROVA» ben visibile. Se la connessione è persa si mostra «DATI FULMINI NON DISPONIBILI», e un allarme già visibile resta. Di notte tema molto scuro; con l'allarme, tema pieno.
- [ ] **Step 5:** `make check`, poi prova dal pulsante a 800×480: banner, suono e fine prova dopo 30 s. Commit «Aggiunge allarme fulmini con suono e notifiche».

### Task 8: Satelliti

**Files:** Create `storm_monitor/sources/satellites.py`, `storm_monitor/passes.py`, `static/js/satellites.js`; Modify `storm_monitor/app.py`; Test `tests/test_passes.py`, `tests/test_satellites.py`

**Interfaces — Produces:**
- `parse_omm(data) -> dict[int, dict]`; `parse_transmitters(data) -> list[Transmitter]` (`description, uplink_hz, downlink_hz, mode`, solo `alive` e `status == "active"`)
- `Pass(norad_id, name, rise, culmination, set, max_elevation, rise_azimuth, set_azimuth, track: list[tuple[datetime, float, float]])`
- `next_passes(elements, lat, lon, start, hours=24, min_elevation=10) -> list[Pass]`; `look_angle(elements, lat, lon, when) -> tuple[float, float]`; `subpoint(elements, when) -> tuple[float, float]`
- `GET /api/passes`, `GET /api/satellites`

- [ ] **Step 1: Test che falliscono**

```python
def test_passes_against_reference():
    # elementi ISS salvati e passaggi di riferimento da fonte indipendente per la stessa epoca, in fixtures/iss_reference.json
    # sorgere e tramonto entro 30 s, elevazione massima entro 1°
def test_low_passes_excluded():           # nessun max_elevation < 10
def test_pass_in_progress_is_included():  # start a metà passaggio: il passaggio compare
def test_geostationary_does_not_break():  # sempre visibile: nessuna eccezione, nessun passaggio
def test_old_elements_are_flagged():      # epoca oltre 7 giorni: elements_old == True
def test_cached_elements_used_offline(tmp_path):
def test_inactive_transmitters_hidden():
```

- [ ] **Step 2:** `.venv/bin/pytest tests/test_passes.py tests/test_satellites.py`. Atteso: FAIL.
- [ ] **Step 3:** Implementare con Skyfield (`EarthSatellite.from_omm`, `load.timescale(builtin=True)`: nessun download). Sorgere e tramonto a 0°. Elementi su disco una volta al giorno; ricalcolo in un thread ogni 10 minuti e a ogni cambio di QTH o selezione. Frequenze chieste solo per i satelliti seguiti.
- [ ] **Step 4:** Pagina: elenco a sinistra; a destra polar plot SVG, azimut, elevazione, countdown e frequenze; lista per scegliere i satelliti. Avviso discreto 5 minuti prima, senza suono e mai sopra il banner di allarme.
- [ ] **Step 5:** `make check`. Commit «Aggiunge i passaggi dei satelliti».

### Task 9: Pagina Radio

**Files:** Create `storm_monitor/propagation.py`, `static/js/radio.js`; Modify `storm_monitor/app.py`; Test `tests/test_propagation.py`, `tests/test_greyline.mjs`

**Interfaces — Consumes:** `SpaceWeather`, `subpoint`. **Produces:** `band_conditions(sfi: float | None, k: float | None) -> dict[str, dict[str, str]] | None` (chiavi `"80-40"`, `"30-20"`, `"17-15"`, `"12-10"`; `"day"` e `"night"`; valori `"good" | "fair" | "poor"`); JS `terminator(date) -> [lat, lon][]`

Regole. Base per SFI (<90, 90-119, 120-149, ≥150), giorno / notte:

| Banda | <90 | 90-119 | 120-149 | ≥150 |
|---|---|---|---|---|
| 80-40 | fair/good | fair/good | poor/good | poor/good |
| 30-20 | fair/fair | good/fair | good/good | good/good |
| 17-15 | poor/poor | fair/poor | good/fair | good/fair |
| 12-10 | poor/poor | poor/poor | fair/poor | good/poor |

K pari a 4 abbassa tutto di un livello; K da 5 in su porta tutto a `poor`.

- [ ] **Step 1: Test che falliscono**

```python
def test_table():
    assert band_conditions(105, 3)["30-20"] == {"day": "good", "night": "fair"}
    assert band_conditions(105, 4)["30-20"] == {"day": "fair", "night": "poor"}
    assert band_conditions(200, 5)["12-10"] == {"day": "poor", "night": "poor"}
    assert band_conditions(150, 0)["12-10"]["day"] == "good"
def test_missing_data_gives_no_estimate():
    assert band_conditions(None, 2) is None and band_conditions(120, None) is None
```

JS: il 21 giugno alle 12 UTC il Polo Nord è illuminato e il Polo Sud no; all'equinozio nessun valore `NaN`.

- [ ] **Step 2:** `.venv/bin/pytest tests/test_propagation.py & node --test tests/test_greyline.mjs & wait`. Atteso: FAIL.
- [ ] **Step 3:** Implementare calcolo e pagina: ora UTC e locale, locator, mappa mondo 1:110m con greyline e ISS, SFI, K, A, SSN, raggi X, tabella con etichetta «stima» (simboli diversi, non solo colori), previsione Kp a 3 giorni a barre.
- [ ] **Step 4:** `make check`. Commit «Aggiunge la pagina Radio».

### Task 10: Installazione sul Raspberry

**Files:** Create `deploy/storm-monitor.service`, `deploy/storm-kiosk.service`, `deploy/install.sh`, `deploy/README.md`

Prerequisiti dall'utente: indirizzo IP, nome utente, chiave SSH installata con `ssh-copy-id`. I comandi `sudo` li lancia l'utente.

- [ ] **Step 0:** `deploy/clean-os.sh`: senza argomenti simula con `apt -s` ed elenca; rimuove solo con `--apply`. Toglie desktop (`rpd-*`, lightdm), VLC, MKVToolNix, rpi-imager, guida, RealVNC, rpi-connect, compilatori, CUPS, Bluetooth, `rpcbind`/NFS. Si ferma se la simulazione tocca NetworkManager, wpasupplicant, firmware Wi-Fi, ssh, sudo, kernel, `raspi-firmware`, ALSA, cloud-init/netplan, cage o Chromium. Si esegue dopo aver provato il kiosk; l'elenco simulato si mostra all'utente, che lancia lui `--apply`.
- [ ] **Step 1: Ricognizione in sola lettura:** `cat /etc/os-release /proc/device-tree/model; free -h; ls /sys/class/backlight; cat /sys/class/drm/*/modes; aplay -l; systemctl get-default; timedatectl`. Annotare modello del monitor, RAM e uscita audio in `deploy/README.md`.
- [ ] **Step 2:** `storm-monitor.service`: utente dedicato `storm` nel gruppo `audio`, `StateDirectory=storm-monitor`, `Restart=always`, `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `LoadCredential=telegram:/etc/storm-monitor/telegram.json` (file `root`, modo 600). Senza file, le notifiche risultano non configurate e il servizio parte comunque.
- [ ] **Step 3:** `storm-kiosk.service`: `cage` su tty1 con Chromium `--kiosk http://localhost:8080`, profilo in `/run`, `Restart=always`, avvio quando il backend risponde. Lo schermo non va mai in risparmio energetico.
- [ ] **Step 4:** `install.sh` ripetibile: copia in `/opt/storm-monitor`, crea il venv e abilita le unità. Conserva impostazioni e credenziali; la versione precedente resta in `/opt/storm-monitor.prev`. Verifica: `bash -n` e `systemd-analyze verify deploy/*.service`.
- [ ] **Step 5:** Se esiste `/sys/class/backlight/*`, aggiungere la riduzione notturna della retroilluminazione, con ritorno al massimo durante l'allarme. Altrimenti resta il tema scuro.
- [ ] **Step 6: Prove sul dispositivo:** touch allineato; suono udibile; notifica di prova ricevuta; `kill -9` di backend e Chromium con ripartenza entro 30 s; riavvio completo; cavo di rete staccato con dati segnalati come vecchi; `curl -X PUT` dalla LAN respinto con 403.
- [ ] **Step 7:** Dopo 24 ore: RAM stabile, temperatura sotto 80 °C, nessuna limitazione (`vcgencmd get_throttled` uguale a `0x0`).
- [ ] **Step 8:** Disattivare la password SSH solo dopo un accesso con chiave da una seconda sessione, tenendo aperta la prima. Commit «Aggiunge installazione e kiosk».

### Task 11: Fulmini da EUMETSAT

Blitzortung vieta l'uso dei propri dati per gli avvisi di temporale: al suo posto `storm_monitor/lightning/eumetsat.py`. Da verificare con l'accesso: lettura di un prodotto vero e tenuta per 24 ore.

### Task 12: Pagine a 1024×600 (da eseguire dopo il Task 7 e prima del Task 8)

**Files:** Modify `storm_monitor/static/index.html`, `static/css/app.css`, `static/js/{main,map,radar,alarm,settings,keyboard}.js`; Test `tests/test_layout.mjs`; Create `tools/check_layout.mjs`

**Interfaces — Produces:** variabili CSS condivise da tutte le pagine: `--touch: 60px`, `--bar-top`, `--bar-bottom`, `--rail`; `tools/check_layout.mjs URL CARTELLA` apre ogni pagina e stato in Chromium a 1024×600, salva le schermate ed esce con errore se un bersaglio visibile è sotto 60×60 px, se due bersagli si sovrappongono o se qualcosa esce dallo schermo.

- [ ] **Step 1:** Scrivere `tools/check_layout.mjs` ed eseguirlo sulle pagine attuali. Atteso: FAIL per i bersagli da 48 px.
- [ ] **Step 2:** Reimpaginare a 1024×600 scala 1. Lo spazio in più va soprattutto alla mappa. Barra in alto e in basso da almeno 60 px; testo minimo 16 px, dati principali più grandi, leggibili a 1,5 m. Zoom iniziale sempre su 150 km attorno al QTH, con legende e controlli che non coprono il QTH né i cerchi.
- [ ] **Step 3:** Impostazioni senza scorrimento a 1024×600, tranne con la fascia d'allarme ridotta; tastiera a schermo con tasti da almeno 60 px.
- [ ] **Step 4:** Allarme: banner pieno, ridotto, silenziato, senza suono, dati assenti e connessione persa, tutti leggibili e senza sovrapposizioni.
- [ ] **Step 5:** Dalla LAN la pagina resta usabile su finestre più grandi. Nessun cambiamento di comportamento: i test esistenti restano verdi senza modifiche alle attese.
- [ ] **Step 6:** `make check` e `tools/check_layout.mjs`. Atteso: tutto verde. Commit «Adegua le pagine allo schermo 1024×600».
