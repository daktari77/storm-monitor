# Altitudini sulla mappa: piano di realizzazione

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Colorare la terra della pagina Mappa per fasce di quota, con ombreggiatura leggera, senza rete e senza disturbare il radar.

**Architecture:** Uno script lanciato a mano trasforma i GeoTIFF ETOPO 2022 in riquadri WebP trasparenti sul mare, inclusi nell'app. La mappa li mostra con un normale `L.tileLayer` tra la terra e i confini. Il tema notte li attenua con l'opacità del riquadro (pane), senza una seconda serie di immagini.

**Tech Stack:** Python 3.13, numpy, Pillow, httpx (già dipendenze), Leaflet (già incluso). Nessuna dipendenza nuova.

**Spec:** `docs/superpowers/specs/2026-12-30-rilievo-mappa-design.md`

## Global Constraints

- Copertura: 30-60° N, 10° O-30° E. Altrove la terra resta a tinta unita. Il mare non cambia.
- Limiti delle fasce: 0, 200, 500, 1000, 2000, 3000 m.
- Giallo e rosso restano riservati ad attenzione e allarme.
- Funziona senza rete e resta fluida sul Raspberry Pi 4.
- `storm_monitor/static/css/app.css` contiene modifiche dell'utente non committate: aggiungere righe, non cambiare quelle esistenti.
- Nessun commit o push senza richiesta esplicita dell'utente: per questo i task non hanno un passo di commit.
- Testi, commenti e nomi dei test JS in italiano, come nel resto del progetto. Nessuna scritta sotto 16 px.

## Review Focus

1. Pioggia debole (`#88ddee`) sopra le cime chiare: deve restare distinguibile. Test nel Task 1.
2. Terra sotto il livello del mare (Paesi Bassi): deve avere la prima fascia, non un buco. Test nel Task 1.
3. Riquadri di solo mare: devono esistere, trasparenti, o la pagina riceve una serie di 404. Test nei Task 1 e 2.
4. Zoom oltre il dettaglio disponibile (9-11): il rilievo si ingrandisce, non sparisce. Test nel Task 3.
5. Tema notte: rilievo attenuato e legenda coerente. Test nel Task 3, screenshot nel Task 4.

---

### Task 1: Generatore dei riquadri

**Files:**
- Create: `tools/build_relief.py`
- Test: `tests/test_relief.py` (importare lo script con `importlib.util.spec_from_file_location`: `tools` non è un pacchetto)

**Interfaces, prodotte in `tools/build_relief.py`:**
- `BOUNDS = (-10.0, 30.0, 30.0, 60.0)` (ovest, sud, est, nord)
- `ZOOMS = range(2, 9)`; al livello 8 un pixel vale circa 430 m a 45° N, come i dati
- `BANDS = ((0, "#1d3d3f"), (200, "#2b4a41"), (500, "#434f3c"), (1000, "#4b545b"), (2000, "#636c74"), (3000, "#76838f"))`; la prima tinta è uguale a `--land`, così la costa non mostra giunte
- `SHADE = (0.8, 1.2)`
- `tile_range(zoom: int) -> tuple[range, range]`: colonne e righe Web Mercator che toccano `BOUNDS`, escluse quelle che lo toccano solo sul bordo
- `colorize(elevation: np.ndarray, shade: np.ndarray) -> np.ndarray`: RGB `uint8`; tinta della fascia moltiplicata per `shade`
- `hillshade(elevation: np.ndarray, pixel_m: np.ndarray, zoom: int) -> np.ndarray`: valori dentro `SHADE`, 1.0 in pianura
- `land_mask(land: dict, zoom: int, x: int, y: int) -> np.ndarray`: alfa `uint8` 256×256
- `main()`: opzioni `--source CARTELLA` (GeoTIFF già scaricati) e `--output CARTELLA` (predefinita `storm_monitor/static/basemap/relief`)

- [ ] **Step 1: Scrivere i test**

```python
def test_bands_follow_the_elevation():
    heights = np.array([[-5, 0, 199, 200, 999, 1000, 2999, 3000, 4800]], dtype=np.float32)
    rgb = relief.colorize(heights, np.ones_like(heights))
    colors = [tuple(bytes.fromhex(color[1:])) for _, color in relief.BANDS]
    assert [tuple(map(int, p)) for p in rgb[0]] == [colors[i] for i in (0, 0, 0, 1, 2, 3, 4, 5, 5)]


def test_flat_ground_has_no_shade_and_slopes_stay_in_range():
    pixel = np.full((64, 1), 430.0)
    assert np.allclose(relief.hillshade(np.full((64, 64), 700.0), pixel, 8), 1.0)
    rows, columns = np.mgrid[0:64, 0:64]
    # Luce da nord-ovest: la parete che guarda a nord-ovest è più chiara di quella opposta.
    rising = relief.hillshade((rows + columns) * 100.0, pixel, 8)
    falling = relief.hillshade(-(rows + columns) * 100.0, pixel, 8)
    assert rising.mean() > 1 > falling.mean()
    assert min(rising.min(), falling.min()) >= relief.SHADE[0]
    assert max(rising.max(), falling.max()) <= relief.SHADE[1]


def test_sea_is_transparent_and_land_is_opaque():
    land = json.loads((STATIC / "basemap/land.geojson").read_text(encoding="utf-8"))
    assert relief.land_mask(land, 8, *tile_at(8, 40.0, 6.5)).max() == 0  # mare a ovest della Sardegna
    assert relief.land_mask(land, 8, *tile_at(8, 47.0, 20.0)).min() == 255  # Ungheria


@pytest.mark.parametrize("shade", [0.8, 1.0, 1.2])
def test_rain_stands_out_on_every_band(shade):
    for _, band in relief.BANDS:
        ground = np.clip(rgb(band) * shade, 0, 255)
        assert np.hypot(*lab(ground)[1:]) < 15  # mai una tinta accesa
        for _, rain in SCALE:
            mixed = 0.75 * rgb(rain) + 0.25 * ground  # OPACITY di radar.js
            assert np.linalg.norm(lab(mixed) - lab(ground)) >= 20
```

`SCALE` viene da `storm_monitor.sources.radar_dpc`. Nel file di test: `tile_at(zoom, lat, lon) -> (x, y)`, `rgb(hex) -> np.ndarray`, `lab(rgb) -> np.ndarray` (sRGB in CIELAB, bianco D65).

- [ ] **Step 2: Verificare che falliscano**

Run: `.venv/bin/pytest -q tests/test_relief.py`
Expected: FAIL, `tools/build_relief.py` non esiste.

- [ ] **Step 3: Scrivere `tools/build_relief.py`**

- Sorgente: `https://www.ngdc.noaa.gov/mgg/global/relief/ETOPO2022/data/15s/15s_surface_elev_gtif/ETOPO_2022_v1_15s_{nome}_surface.tif`, con nomi `N60W015`, `N60E000`, `N60E015`, `N45W015`, `N45E000`, `N45E015`. Ogni file ha 3600×3600 `float32`, 240 pixel per grado, con l'angolo di nord-ovest nel nome. Pillow li legge.
- Scaricare al massimo 3 file insieme, in una cartella temporanea nuova. Rifiutare un file se la dimensione non è 3600×3600.
- Mosaico delle quote al livello 8 con campionamento bilineare; ogni livello inferiore è la media 2×2 di quello sopra.
- Ombreggiatura sull'intero mosaico del livello, prima del taglio, così non ci sono giunte tra i riquadri. Luce da 315°, altezza 45°. `pixel_m` è la misura del pixel riga per riga (dipende dalla latitudine). Esagerazione `1.5 * 2 ** ((8 - zoom) / 2)`. Formula: `1 + 0.35 * (luce / luce_in_piano - 1)`, limitata a `SHADE`.
- `land_mask`: poligoni di `land.geojson` disegnati con `ImageDraw` a 4× e ridotti, per un bordo morbido.
- Scrivere `{zoom}/{x}/{y}.webp`, RGBA, qualità 80. Scrivere anche i riquadri di solo mare. Codifica con un `ThreadPoolExecutor` di 3 thread, per lasciare un core al Raspberry.
- Generare in una cartella temporanea accanto a `--output` e sostituire quella vecchia solo alla fine.
- Docstring iniziale come `build_basemap.py`: fonte, pubblico dominio, comando.

- [ ] **Step 4: Verificare che passino**

Run: `.venv/bin/pytest -q tests/test_relief.py && .venv/bin/ruff check tools tests`
Expected: PASS, nessun avviso.

### Task 2: Riquadri inclusi nell'app

**Files:**
- Create: `storm_monitor/static/basemap/relief/**/*.webp` (generati)
- Test: `tests/test_relief.py`

**Interfaces:**
- Consumes: `tile_range`, `ZOOMS`, `main` dal Task 1
- Produces: `/static/basemap/relief/{z}/{x}/{y}.webp`, serie completa per i livelli 2-8

- [ ] **Step 1: Scrivere il test**

```python
def test_tiles_are_complete_and_small():
    folder = STATIC / "basemap/relief"
    expected = {
        f"{zoom}/{x}/{y}.webp"
        for zoom in relief.ZOOMS
        for x in relief.tile_range(zoom)[0]
        for y in relief.tile_range(zoom)[1]
    }
    files = {path.relative_to(folder).as_posix(): path for path in folder.rglob("*.webp")}
    assert set(files) == expected
    assert sum(path.stat().st_size for path in files.values()) < 12_000_000
```

- [ ] **Step 2: Verificare che fallisca**

Run: `.venv/bin/pytest -q tests/test_relief.py::test_tiles_are_complete_and_small`
Expected: FAIL, insieme vuoto.

- [ ] **Step 3: Generare**

I sei GeoTIFF sono già in `/tmp/claude-1001/s/517652420464/scratchpad/etopo`. Controllare prima che le dimensioni in byte siano queste; se la cartella manca o un file è diverso, omettere `--source`.

| File | Byte |
|---|---|
| N60W015 | 29134265 |
| N60E000 | 33233231 |
| N60E015 | 36324897 |
| N45W015 | 29841889 |
| N45E000 | 25195718 |
| N45E015 | 24525720 |

Run: `.venv/bin/python tools/build_relief.py --source /tmp/claude-1001/s/517652420464/scratchpad/etopo`
Expected: circa 1.250 riquadri, meno di 12 MB. `package-data` li include già (`static/**/*`).

- [ ] **Step 4: Verificare che passi**, con il comando dello Step 2. Expected: PASS.

### Task 3: Rilievo e legenda sulla mappa

**Files:**
- Modify: `storm_monitor/static/js/basemap.js` (riquadri e `addBasemap`)
- Modify: `storm_monitor/static/js/radar.js:101` (`zIndex` da 204 a 205)
- Modify: `storm_monitor/static/index.html` (`#map-legend`)
- Modify: `storm_monitor/static/css/app.css` (solo righe nuove)
- Test: `tests/test_map.mjs`, `tests/test_relief.py`

**Interfaces:**
- Consumes: riquadri del Task 2; `BANDS` del Task 1
- Produces: pane `relief`; `RELIEF_URL` e `RELIEF_OPTIONS` esportati da `basemap.js`; paragrafo `.relief-key`

- [ ] **Step 1: Scrivere i test**

In `tests/test_map.mjs`:

```js
test("il rilievo è locale e si ingrandisce oltre il suo dettaglio", async () => {
  const { RELIEF_URL, RELIEF_OPTIONS } = await import("../storm_monitor/static/js/basemap.js");
  assert.equal(RELIEF_URL, "/static/basemap/relief/{z}/{x}/{y}.webp");
  assert.deepEqual(RELIEF_OPTIONS, {
    pane: "relief",
    bounds: [[30, -10], [60, 30]],
    maxNativeZoom: 8,
    maxZoom: 11,
    keepBuffer: 1,
  });
});
```

In `tests/test_relief.py`:

```python
def test_legend_matches_the_tiles():
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    key = re.search(r'<p class="relief-key">(.*?)</p>', page, re.S)[1]
    shown = re.findall(r'<i style="background: (#\w{6})"></i>(\d+)', key)
    assert shown == [(color, str(limit)) for limit, color in relief.BANDS]


def test_night_dims_the_relief():
    css = (STATIC / "css/app.css").read_text(encoding="utf-8")
    assert "body.night .leaflet-relief-pane, body.night .relief-key i { opacity: 0.3; }" in css
```

- [ ] **Step 2: Verificare che falliscano**

Run in parallelo: `node --test tests/test_map.mjs` e `.venv/bin/pytest -q tests/test_relief.py`
Expected: FAIL solo sui tre test nuovi.

- [ ] **Step 3: Modificare la pagina**

- `basemap.js`: pane `world` 201, `land` 202, `relief` 203, `lines` 204, `cities` 450. Aggiungere `L.tileLayer(RELIEF_URL, RELIEF_OPTIONS)` alla mappa in `addBasemap`. `RELIEF_OPTIONS.bounds` usa `DETAIL_BOUNDS`. Se un riquadro manca, sotto resta la terra a tinta unita: non serve altro codice.
- `index.html`: terzo paragrafo in fondo a `#map-legend`, con la scritta «Quota, m» e sei `<span class="age"><i style="background: #…"></i>LIMITE</span>`, nell'ordine di `BANDS`.
- `app.css`, dopo le regole di `.legend`: `.relief-key i` è un rettangolo di 18×12 px; poi la riga della notte, identica a quella del test.

- [ ] **Step 4: Verificare che passino**, con i comandi dello Step 2. Expected: PASS.

### Task 4: Controllo a schermo e prova finale

**Files:**
- Modify: `tools/check_layout.mjs` (pioggia di prova e due schermate)

- [ ] **Step 1: Aggiungere le schermate**

`radarReply` accetta `radar.weak`: quando è vero, il fotogramma DPC ha una sola ellisse `#88ddee` e `bounds: [44, 6, 48, 14]`, cioè le Alpi. Schermate nuove, con QTH a 46.0 N 10.0 E:
`mappa-alpi-pioggia-debole` (giorno) e `mappa-alpi-pioggia-debole-notte`.

- [ ] **Step 2: Avviare il server di prova**

Usare una porta libera e una cartella dati temporanea, come fa `deploy/check_build.py`. Non toccare un servizio già attivo. Alla fine fermare solo questo processo.

- [ ] **Step 3: Eseguire tutte le schermate**

`check_layout.mjs` accetta i nomi delle schermate dopo URL e cartella. Dividere l'elenco completo in 2 gruppi eseguiti insieme, con cartelle diverse: 2 Chromium lasciano margine ai 4 core.
Expected: `N schermate a posto su N` in entrambi i gruppi; la somma è il totale di `SCREENS`.

- [ ] **Step 4: Guardare le immagini**

Aprire `mappa`, `mappa-notte`, `mappa-fulmini-tagliati-interrotti` e le due nuove. Criteri: pioggia debole visibile sulle cime; città e confini leggibili; nessuna giunta tra riquadri o lungo la costa; legenda senza sovrapposizioni. Se la legenda non entra, togliere il paragrafo `.relief-key`, la sua regola CSS e il suo test: la spec la vuole solo se c'è posto. Se una tinta non va, cambiarla in `BANDS` e nella legenda, poi rigenerare i riquadri.

- [ ] **Step 5: Prova completa**

Run: `make check` (esegue già lint, test Python e test JS in parallelo)
Expected: tutto verde.

- [ ] **Step 6: Consegna**

Controllare con `git diff storm_monitor/static/css/app.css` che le modifiche dell'utente siano intatte. Riferire esito, peso dei riquadri e file modificati. Commit solo se l'utente lo chiede.
