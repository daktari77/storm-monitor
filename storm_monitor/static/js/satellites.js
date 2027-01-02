// Pagina Satelliti: prossimi passaggi, grafico polare, frequenze, scelta dei satelliti
// e avviso cinque minuti prima. La posizione in tempo reale si ricava dalla traccia.

import { compassPoint } from "./alarm.js";
import { localTime } from "./format.js";
import { putSettings } from "./settings.js";

const ISS = 25544;
const NOTICE_MS = 5 * 60_000;
// Dopo un ricalcolo il sorgere si sposta di secondi; due passaggi distano oltre un'ora.
const SAME_PASS_MS = 20 * 60_000;
const SAVE_DELAY_MS = 600;
const ROW_PX = 66;
const CHOICE_COLUMNS = 3;
const FREQUENCY_ROWS = 3;
const LIGHT_KM_S = 299_792.458;
const POLAR_RADIUS = 100;

const byId = (id) => document.getElementById(id);

// --- Calcoli ---

/** Direzione e velocità radiale a un istante, fra i punti [ms, azimut, elevazione, km/s]; null se fuori. */
export function positionAt(track, ms) {
  const next = track.findIndex(([time]) => time >= ms);
  if (next < 0 || ms < track[0][0]) return null;
  const [time, azimuth, elevation, speed] = track[next];
  if (time === ms) return { azimuth, elevation, speed };
  const [time0, azimuth0, elevation0, speed0] = track[next - 1];
  const part = (ms - time0) / (time - time0);
  // Attraverso il nord si gira dalla parte più corta.
  const turn = ((azimuth - azimuth0 + 540) % 360) - 180;
  return {
    azimuth: (azimuth0 + turn * part + 360) % 360,
    elevation: elevation0 + (elevation - elevation0) * part,
    speed: speed0 + (speed - speed0) * part,
  };
}

/** Punto del grafico polare: zenit al centro, orizzonte sul bordo, nord in alto, est a destra. */
export function polarPoint(azimuth, elevation, radius) {
  const distance = radius * (1 - Math.max(elevation, 0) / 90);
  const angle = (azimuth * Math.PI) / 180;
  return { x: distance * Math.sin(angle), y: -distance * Math.cos(angle) };
}

/** «m:ss» o «h:mm:ss»; il secondo già iniziato conta per intero. */
export function countdownText(ms) {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const two = (value) => String(value).padStart(2, "0");
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor(total / 60) % 60;
  return hours ? `${hours}:${two(minutes)}:${two(total % 60)}` : `${minutes}:${two(total % 60)}`;
}

/** Frequenza in MHz con almeno tre decimali, quattro se servono. */
export function frequencyText(hertz) {
  if (!hertz) return "–";
  return (hertz / 1e6).toLocaleString("it-IT", {
    minimumFractionDigits: 3,
    maximumFractionDigits: 4,
    useGrouping: false,
  });
}

/** Frequenza di discesa da sintonizzare: più alta in avvicinamento, più bassa in allontanamento. */
export const dopplerHz = (hertz, speed) => hertz && hertz * (1 - speed / LIGHT_KM_S);

/** Frequenza che cambia ogni secondo: cifre fisse, perché la colonna non si muova. */
export function movingFrequencyText(hertz) {
  if (!hertz) return "–";
  const digits = hertz < 1e9 ? 4 : 3;
  return (hertz / 1e6).toLocaleString("it-IT", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    useGrouping: false,
  });
}

export function upcomingPasses(passes, now) {
  return passes.filter((pass) => Date.parse(pass.set) > now);
}

export function isSamePass(a, b) {
  return (
    a?.norad_id === b?.norad_id &&
    Math.abs(Date.parse(a?.rise) - Date.parse(b?.rise)) < SAME_PASS_MS
  );
}

/** Il passaggio toccato finché è in elenco, altrimenti il primo; null se non ce ne sono. */
export function selectedPass(passes, chosen) {
  return passes.find((pass) => isSamePass(pass, chosen)) ?? passes[0] ?? null;
}

/** Passaggio da annunciare: il primo che comincia entro 5 minuti e non è stato chiuso. */
export function passNotice(passes, now, closed) {
  const isNear = (pass) => {
    const left = Date.parse(pass.rise) - now;
    return left > 0 && left <= NOTICE_MS;
  };
  return passes.find((p) => isNear(p) && !closed.some((c) => isSamePass(p, c))) ?? null;
}

export function pageCount(length, size) {
  return Math.max(1, Math.ceil(length / size));
}

// --- Richiesta dei passaggi ---

/**
 * Rende la funzione che aggiorna i passaggi, da chiamare a ogni cambiamento: chiede
 * finché la risposta non è quella dello stato attuale (`key`), una richiesta per volta.
 * Se nel frattempo cambia `place` la risposta vale per un altro posto e si scarta.
 */
export function createPassLoader({ place, key, request, accept }) {
  let loaded = null;
  let loading = false;
  return async () => {
    if (loading) return;
    loading = true;
    try {
      while (loaded !== key()) {
        const asked = { place: place(), key: key() };
        const reply = await request();
        if (place() !== asked.place) continue;
        loaded = asked.key;
        accept(reply);
      }
    } catch {
      // Si riprova al prossimo messaggio; i passaggi già noti restano validi.
    } finally {
      loading = false;
    }
  };
}

// --- Elementi ---

function element(tag, text, className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

/** Nome di un satellite; la sigla fra parentesi non si spezza a capo. */
function nameElement(name) {
  const node = element("span", "", "sat-name");
  const [, start, code] = /^(.*?)(\([^()]*\))?$/.exec(name) ?? [null, name];
  node.append(start);
  if (code) node.append(element("span", code, "sat-code"));
  return node;
}

const direction = (azimuth) => compassPoint(azimuth).short;
const degrees = (value) => `${Math.round(value)}°`;
const heading = (azimuth) => `${direction(azimuth)} ${Math.round(azimuth) % 360}°`;

/** Quante righe entrano in un contenitore. */
const rowsIn = (box) => Math.max(1, Math.floor(box.clientHeight / ROW_PX));

/** Elenco a pagine, con due pulsanti grandi al posto dello scorrimento. */
function createPager(prefix, onChange) {
  let page = 0;
  let count = 1;
  const turn = (step) => () => {
    page += step;
    onChange();
  };
  byId(`${prefix}-previous`).addEventListener("click", turn(-1));
  byId(`${prefix}-next`).addEventListener("click", turn(1));
  return {
    /** Parte dell'elenco da mostrare; aggiorna numero di pagina e pulsanti. */
    slice(items, size) {
      count = pageCount(items.length, size);
      page = Math.min(Math.max(page, 0), count - 1);
      byId(`${prefix}-page`).textContent = `${page + 1} di ${count}`;
      byId(`${prefix}-previous`).disabled = page === 0;
      byId(`${prefix}-next`).disabled = page === count - 1;
      return items.slice(page * size, (page + 1) * size);
    },
    reset() {
      page = 0;
    },
  };
}

// --- Scelta dei satelliti ---

function createChoice({ onClose }) {
  const box = byId("sat-choice");
  let group = [];
  let chosen = new Set([ISS]);
  let state = null;
  let timer = null;
  let saving = 0;
  let queue = Promise.resolve();

  const say = (text) => {
    byId("choice-message").textContent = text;
  };
  const pager = createPager("choice", render);

  async function save() {
    saving += 1;
    const { settings, error } = await putSettings({ satellites: [...chosen] });
    saving -= 1;
    if (settings) state.settings = settings;
    // Un tocco arrivato durante il salvataggio ne ha già programmato un altro.
    if (error && timer === null) chosen = new Set(state.settings.satellites);
    say(error ?? "Salvato");
    render();
  }

  function flush() {
    if (timer === null) return;
    clearTimeout(timer);
    timer = null;
    queue = queue.then(save);
  }

  function toggle(id) {
    if (!chosen.delete(id)) chosen.add(id);
    say("");
    render();
    clearTimeout(timer);
    timer = setTimeout(flush, SAVE_DELAY_MS);
  }

  function render() {
    if (box.hidden) return;
    const rows = byId("choice-rows");
    rows.replaceChildren(
      ...pager.slice(group, CHOICE_COLUMNS * rowsIn(rows)).map(({ norad_id, name, available }) => {
        const button = document.createElement("button");
        button.type = "button";
        button.append(nameElement(name));
        if (norad_id === ISS) button.append(element("small", "sempre attiva"));
        else if (!available) button.append(element("small", "dati non disponibili"));
        button.setAttribute("aria-pressed", String(chosen.has(norad_id)));
        button.disabled = norad_id === ISS;
        button.addEventListener("click", () => toggle(norad_id));
        return button;
      }),
    );
  }

  async function open() {
    box.hidden = false;
    pager.reset();
    say(group.length ? "" : "Elenco in arrivo");
    if (timer === null && !saving) chosen = new Set(state.settings.satellites);
    render();
    try {
      const response = await fetch("/api/satellites");
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      group = (await response.json()).satellites;
      say("");
    } catch {
      say("Elenco non aggiornato: il server non risponde");
    }
    render();
  }

  function close() {
    flush();
    box.hidden = true;
    onClose();
  }

  byId("choice-done").addEventListener("click", close);
  new ResizeObserver(render).observe(byId("choice-rows"));
  return {
    open,
    close,
    update(next) {
      state = next;
    },
    get isOpen() {
      return !box.hidden;
    },
  };
}

// --- Pagina ---

const MESSAGES = {
  no_qth: ["POSIZIONE NON IMPOSTATA", "Si imposta in Impostazioni, sezione Posizione"],
  no_elements: ["ELEMENTI ORBITALI NON DISPONIBILI", "I passaggi compaiono dopo il primo scaricamento"],
  computing: ["CALCOLO IN CORSO", ""],
  ready: ["Nessun passaggio nelle prossime 24 ore", ""],
};

export function createSatellitesPage() {
  const page = byId("page-satellites");
  let state = null;
  // Ultima risposta di /api/passes.
  const NO_DATA = { status: "computing", elements_old: false, satellites: [], passes: [] };
  let data = NO_DATA;
  let now = Date.now();
  let touched = null;
  let frequencyPage = 0;
  let drawnList = "";
  let drawnDetail = "";
  const closed = [];

  const choice = createChoice({
    onClose() {
      byId("sat-view").hidden = false;
      render();
    },
  });
  const pager = createPager("sat", () => render());

  const isRunning = (pass) => Date.parse(pass.rise) <= now;

  // --- Dati ---

  /** Cambia quando la risposta di /api/passes può essere cambiata. */
  function dataKey() {
    const { settings, passes, feeds } = state;
    return JSON.stringify([
      passes.version,
      settings.qth_lat,
      settings.qth_lon,
      settings.satellites,
      feeds.celestrak?.updated_at,
      feeds.satnogs?.updated_at,
    ]);
  }

  const load = createPassLoader({
    place: () => JSON.stringify([state.settings.qth_lat, state.settings.qth_lon]),
    key: dataKey,
    async request() {
      const response = await fetch("/api/passes", { signal: AbortSignal.timeout(10_000) });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    },
    accept(reply) {
      data = reply;
      render();
      renderNotice();
    },
  });

  // --- Elenco ---

  function passRow(pass, selected) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "sat-row";
    button.append(
      nameElement(pass.name),
      element("span", isRunning(pass) ? "ORA" : localTime(pass.rise), "sat-time"),
      element("span", degrees(pass.max_elevation)),
      element("span", `${direction(pass.rise_azimuth)} - ${direction(pass.set_azimuth)}`),
    );
    if (isSamePass(pass, selected)) button.setAttribute("aria-current", "true");
    button.addEventListener("click", () => {
      touched = pass;
      frequencyPage = 0;
      render();
    });
    return button;
  }

  function missingRow({ name }) {
    const row = element("p", "", "sat-row sat-missing");
    row.append(nameElement(name), element("span", "dati non disponibili"));
    return row;
  }

  function renderList(passes, selected) {
    const missing = data.satellites.filter(({ available }) => !available);
    const empty = !passes.length;
    const waiting = data.status !== "ready";
    const [title, note] = MESSAGES[data.status];
    byId("sat-message").hidden = !empty && !waiting;
    byId("sat-message-title").textContent = title;
    byId("sat-message-note").textContent = note;
    byId("sat-view").classList.toggle("empty", empty);
    byId("sat-head").hidden = empty;

    const old = data.satellites.filter(({ elements_old }) => elements_old);
    byId("sat-old").hidden = !old.length;
    byId("sat-old-names").textContent =
      old.length < data.satellites.length ? `: ${old.map(({ name }) => name).join(", ")}` : "";
    byId("sat-clock").hidden = state?.clock_synced !== false;
    byId("sat-choose").hidden = !state?.editable;

    const box = byId("sat-rows");
    // Senza elementi orbitali mancano tutti: basta il messaggio.
    const listed = [...passes, ...(waiting ? [] : missing)];
    box.hidden = !listed.length;
    const shown = pager.slice(listed, rowsIn(box));
    // Si ridisegna solo se cambia: un tocco in corso non deve perdere il suo pulsante.
    const drawn = JSON.stringify([
      shown.map(({ norad_id, rise }) => [norad_id, rise]),
      shown.map((item) => item.rise && isRunning(item)),
      selected && [selected.norad_id, selected.rise],
    ]);
    if (drawn === drawnList) return;
    drawnList = drawn;
    box.replaceChildren(
      ...shown.map((item) => (item.rise ? passRow(item, selected) : missingRow(item))),
    );
  }

  // --- Dettaglio ---

  function drawTrack(pass) {
    const points = pass.track.map(([, az, el]) => polarPoint(az, el, POLAR_RADIUS));
    const path = points.map(({ x, y }) => `${x.toFixed(1)} ${y.toFixed(1)}`).join("L");
    byId("polar-track").setAttribute("d", `M${path}`);
    moveTo(byId("polar-rise"), points[0]);
  }

  function moveTo(circle, { x, y }) {
    circle.setAttribute("cx", x.toFixed(1));
    circle.setAttribute("cy", y.toFixed(1));
  }

  function renderFrequencies(transmitters) {
    const count = pageCount(transmitters.length, FREQUENCY_ROWS);
    frequencyPage %= count;
    const first = frequencyPage * FREQUENCY_ROWS;
    byId("sat-frequencies").replaceChildren(
      ...transmitters.slice(first, first + FREQUENCY_ROWS).map((item) => {
        const row = document.createElement("tr");
        const cells = [
          item.description,
          frequencyText(item.uplink_hz),
          frequencyText(item.downlink_hz),
          item.mode ?? "–",
        ];
        for (const text of cells) row.insertCell().append(element("span", text));
        row.dataset.downlink = item.downlink_hz ?? "";
        return row;
      }),
    );
    byId("sat-frequency-table").hidden = !transmitters.length;
    byId("sat-no-frequencies").hidden = Boolean(transmitters.length);
    byId("sat-more").hidden = count < 2;
    byId("sat-more").textContent = `Altre ${frequencyPage + 1}/${count}`;
  }

  function renderDetail(pass) {
    byId("sat-detail").hidden = !pass;
    if (!pass) return;
    const transmitters =
      data.satellites.find(({ norad_id }) => norad_id === pass.norad_id)?.transmitters ?? [];
    const drawn = JSON.stringify([pass.norad_id, pass.rise, pass.set, frequencyPage, transmitters]);
    if (drawn === drawnDetail) return;
    drawnDetail = drawn;
    const minutes = Math.round((Date.parse(pass.set) - Date.parse(pass.rise)) / 60_000);
    byId("sat-title").textContent = pass.name;
    byId("sat-rise").textContent = localTime(pass.rise);
    byId("sat-rise-azimuth").textContent = heading(pass.rise_azimuth);
    byId("sat-top").textContent = localTime(pass.culmination);
    byId("sat-elevation").textContent = degrees(pass.max_elevation);
    byId("sat-set").textContent = localTime(pass.set);
    byId("sat-set-azimuth").textContent = heading(pass.set_azimuth);
    byId("sat-duration").textContent = `${minutes} min`;
    drawTrack(pass);
    renderFrequencies(transmitters);
  }

  /** Ciò che cambia ogni secondo: conto alla rovescia e posizione. */
  function renderLive(pass) {
    if (!pass) return;
    const running = isRunning(pass);
    byId("sat-phase").textContent = running ? "In corso, finisce tra" : "Inizia tra";
    byId("sat-countdown").textContent = countdownText(
      Date.parse(running ? pass.set : pass.rise) - now,
    );
    const position = positionAt(pass.track, now);
    byId("sat-live").hidden = !position;
    byId("polar-now").toggleAttribute("hidden", !position);
    byId("sat-downlink").textContent = position ? "Discesa ora" : "Discesa";
    for (const row of byId("sat-frequencies").children) {
      const hertz = Number(row.dataset.downlink);
      row.cells[2].firstChild.textContent = position
        ? movingFrequencyText(dopplerHz(hertz, position.speed))
        : frequencyText(hertz);
    }
    if (!position) return;
    byId("sat-live").textContent = `Azimut ${Math.round(position.azimuth) % 360}°, elev. ${degrees(position.elevation)}`;
    moveTo(byId("polar-now"), polarPoint(position.azimuth, position.elevation, POLAR_RADIUS));
  }

  function render() {
    if (page.hidden || choice.isOpen) return;
    const passes = upcomingPasses(data.passes, now);
    const pass = selectedPass(passes, touched);
    renderList(passes, pass);
    renderDetail(pass);
    renderLive(pass);
  }

  // --- Avviso ---

  let announced = null;
  let alarmActive = false;

  function renderNotice() {
    // Un allarme o un terremoto forte hanno la precedenza sui passaggi.
    announced = alarmActive ? null : passNotice(data.passes, now, closed);
    byId("pass-notice").hidden = !announced;
    if (!announced) return;
    byId("pass-notice-name").textContent = announced.name;
    byId("pass-notice-time").textContent = countdownText(Date.parse(announced.rise) - now);
    byId("pass-notice-elevation").textContent = degrees(announced.max_elevation);
  }

  byId("pass-notice-close").addEventListener("click", () => {
    if (announced) closed.push(announced);
    renderNotice();
  });
  byId("sat-more").addEventListener("click", () => {
    frequencyPage += 1;
    render();
  });
  byId("sat-choose").addEventListener("click", () => {
    byId("sat-view").hidden = true;
    choice.open();
  });
  new ResizeObserver(render).observe(page);

  return {
    show() {
      render();
    },
    hide() {
      if (choice.isOpen) choice.close();
      touched = null;
      frequencyPage = 0;
      pager.reset();
    },
    update(next) {
      const moved = ["qth_lat", "qth_lon"].some(
        (name) => state && state.settings[name] !== next.settings[name],
      );
      // I passaggi visti da un'altra posizione non valgono più, nemmeno per un attimo.
      if (moved) data = NO_DATA;
      state = next;
      choice.update(next);
      render();
      load();
    },
    /** Da chiamare ogni secondo con l'ora del server. */
    tick(serverNow, alarm) {
      now = serverNow;
      alarmActive = alarm;
      renderNotice();
      render();
    },
  };
}
