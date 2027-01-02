// Avvio della pagina: collegamento col server, orologio, navigazione.

import { createAlarmView } from "./alarm.js";
import { airLevelText, amountText, localTime, outlookText, pressureLabel, utcTime } from "./format.js";
import { createForecast } from "./forecast.js";
import { createMapPage } from "./map.js";
import { createPlanesPage } from "./planes.js";
import { createQuakeNotice } from "./quakes.js";
import { createRadioPage } from "./radio.js";
import { createSatellitesPage } from "./satellites.js";
import { createSettingsPage } from "./settings.js";
import { createWarning } from "./warning.js";

const LOST_AFTER_MS = 15_000;
const IDLE_MS = 2 * 60_000;
const TICK_MS = 1000;
// Accanto alla qualità dell'aria una previsione più lunga va su due righe.
const TIGHT_OUTLOOK = 45;

const byId = (id) => document.getElementById(id);

export function connectionState(lastMessageMs, nowMs) {
  return nowMs - lastMessageMs > LOST_AFTER_MS ? "lost" : "ok";
}

/**
 * Chiama `onLost` appena scade il tempo senza messaggi, senza aspettare il
 * controllo periodico; la funzione resa va chiamata a ogni messaggio.
 */
export function lostWatch(onLost) {
  let timer;
  return () => {
    clearTimeout(timer);
    // Il margine evita che il timer scatti un istante prima della soglia.
    timer = setTimeout(onLost, LOST_AFTER_MS + 50);
  };
}

/** Attesa prima di ricollegarsi: raddoppia a ogni tentativo, fino a 10 s. */
export function reconnectDelayMs(attempt) {
  return Math.min(1000 * 2 ** attempt, 10_000);
}

/** Pagina a cui si torna da soli: Impostazioni finché manca il QTH. */
export function homePage(state) {
  return state?.editable && state.settings.qth_lat === null ? "settings" : "map";
}

/** Pagina da aprire al primo stato; null se si resta dove si è. */
export function firstPage(state, current) {
  const home = homePage(state);
  return home === "settings" && current !== home ? home : null;
}

// --- Pagine ---

const pages = new Map();
let currentPage = "map";

/**
 * Registra una pagina, già presente nell'HTML come #page-<name>: `show` a ogni
 * apertura, `update(state)` a ogni messaggio, `hide` (facoltativa) all'uscita.
 */
export function registerPage(name, page) {
  pages.set(name, page);
}

// Per ogni pagina le funzioni il cui ultimo uso è fallito.
const failing = new Map();

/** Esegue una funzione di una pagina: un errore resta lì e la pagina lo dichiara. */
function guarded(name, step, run) {
  const faults = failing.get(name) ?? failing.set(name, new Set()).get(name);
  try {
    run();
    faults.delete(step);
  } catch (error) {
    console.error(`Pagina ${name}: ${step}`, error);
    faults.add(step);
  }
  const section = byId(`page-${name}`);
  if (faults.size && !section.classList.contains("broken")) {
    const text = document.createElement("p");
    text.className = "page-broken";
    text.textContent = "Pagina non disponibile";
    section.append(text);
  }
  section.classList.toggle("broken", faults.size > 0);
}

/** Usa una funzione della pagina, se la pagina esiste e ce l'ha. */
function call(name, step, ...args) {
  if (pages.get(name)?.[step]) guarded(name, step, () => pages.get(name)[step](...args));
}

/** Crea e registra una pagina; se non ci riesce le altre restano utilizzabili. */
function addPage(name, create) {
  registerPage(name, {});
  guarded(name, "creazione", () => registerPage(name, create()));
}

function showPage(name) {
  if (name !== currentPage) call(currentPage, "hide");
  currentPage = name;
  for (const key of pages.keys()) byId(`page-${key}`).hidden = key !== name;
  for (const button of document.querySelectorAll("[data-page]")) {
    if (button.dataset.page === name) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  call(name, "show");
}

// --- Avvio ---

function start() {
  let state = null;
  // Il conteggio parte dal caricamento: vale anche se non arriva mai un messaggio.
  let lastMessage = performance.now();
  let lastTouch = performance.now();
  let clockOffset = 0;
  let socket = null;
  let openedAt = 0;
  let attempt = 0;
  let retry = null;

  const armLostWatch = lostWatch(() => tick());
  // Per primo: un errore in una pagina non deve togliere l'allarme.
  const alarm = createAlarmView();
  alarm.onResize(() => tick());
  const warning = createWarning();
  const forecast = createForecast();
  const quakeNotice = createQuakeNotice();
  addPage("map", createMapPage);
  addPage("planes", createPlanesPage);
  addPage("satellites", createSatellitesPage);
  addPage("radio", createRadioPage);
  addPage("settings", () =>
    createSettingsPage({
      async pickPoint() {
        const { pickPoint } = pages.get("map");
        if (!pickPoint) return null;
        showPage("map");
        const point = await pickPoint();
        // undefined: si è usciti dalla mappa in altro modo, la pagina è già cambiata.
        if (point !== undefined) showPage("settings");
        return point;
      },
    }),
  );

  function receive(text) {
    const next = JSON.parse(text);
    const first = state === null;
    state = next;
    lastMessage = performance.now();
    armLostWatch();
    attempt = 0;
    clockOffset = Date.parse(state.server_time) - Date.now();
    alarm.update(state, lastMessage);
    // L'allarme riporta il tema pieno anche di notte.
    state.night = state.night && !alarm.active;
    document.body.classList.toggle("night", state.night);
    showPressure(state.pressure);
    forecast.update(state, alarm.active);
    showAir(state.air, state.lightning, state.settings.air_limit);
    const near = alarm.active || ["attention", "alarm"].includes(state.lightning.display);
    warning.update(state.weather_alert ?? null, near);
    tick();
    for (const name of pages.keys()) call(name, "update", state);
    const opening = first && firstPage(state, currentPage);
    if (opening) showPage(opening);
    tick();
  }

  function showPressure(pressure) {
    const element = byId("pressure");
    element.hidden = !pressure;
    if (!pressure) return;
    byId("pressure-value").textContent = Math.round(pressure.hpa);
    element.dataset.trend = pressure.trend;
    element.setAttribute("aria-label", pressureLabel(pressure));
  }

  function showAir(air, { display }, limit) {
    // Con i fulmini vicini tutta la fascia serve a loro.
    const visible = Boolean(air) && !alarm.active && !["attention", "alarm"].includes(display);
    byId("air").hidden = !visible;
    if (!visible) {
      openAir(false);
      return;
    }
    byId("air").dataset.level = byId("air-box").dataset.level = air.level;
    const over = air.aqi > limit;
    byId("air").classList.toggle("over", over);
    byId("air-over").hidden = !over;
    byId("air-over").textContent = over ? `Oltre la tua soglia di ${limit}` : "";
    byId("air-index").textContent = air.aqi;
    byId("air-level").textContent = airLevelText(air.level);
    byId("air-summary").textContent = `${airLevelText(air.level)}, indice ${air.aqi}`;
    for (const key of ["pm2_5", "pm10", "nitrogen_dioxide", "ozone"]) {
      byId(`air-${key}`).textContent = amountText(air[key]);
    }
    byId("air-time").textContent = localTime(air.time);
  }

  function openAir(open) {
    byId("air-box").hidden = !open;
    byId("air").setAttribute("aria-expanded", String(open));
  }

  function connect() {
    clearTimeout(retry);
    if (socket) {
      // Un collegamento muto può non chiudersi mai: si abbandona e se ne apre un altro.
      socket.onmessage = socket.onclose = null;
      socket.close();
    }
    const scheme = location.protocol === "https:" ? "wss:" : "ws:";
    socket = new WebSocket(`${scheme}//${location.host}/ws`);
    socket.onmessage = ({ data }) => receive(data);
    socket.onclose = () => {
      retry = setTimeout(connect, reconnectDelayMs(attempt));
      attempt += 1;
    };
    openedAt = performance.now();
  }

  function tick() {
    const now = performance.now();
    const connection = connectionState(lastMessage, now);
    const serverNow = Date.now() + clockOffset;
    byId("clock-local").textContent = localTime(serverNow);
    byId("clock-utc").textContent = utcTime(serverNow);
    alarm.render(connection, now);
    // Una sola striscia per volta: il terremoto forte precede i passaggi.
    const quakeShown = quakeNotice.render(state?.quake_notice ?? null, serverNow, alarm.active);
    call("satellites", "tick", serverNow, alarm.active || quakeShown);
    call("radio", "tick", serverNow);

    const linked = connection === "ok" && state !== null;
    byId("link").classList.toggle("ok", linked);
    const outlook = linked ? outlookText(state.outlook, serverNow) : "";
    byId("outlook").textContent = outlook;
    byId("outlook").hidden = !outlook;
    byId("lightning").classList.toggle("tight", outlook.length > TIGHT_OUTLOOK && !(byId("air").hidden && byId("warning").hidden));
    byId("link").setAttribute("aria-label", linked ? "Collegato al server" : "Non collegato");
    byId("notice-lost").hidden = connection === "ok";
    byId("last-data").textContent = state
      ? `, dati delle ${localTime(state.server_time)}`
      : ", nessun dato ricevuto";
    byId("notice-clock").hidden = state?.clock_synced !== false;

    const silent = connection === "lost" && connectionState(openedAt, now) === "lost";
    if (silent && socket.readyState !== WebSocket.CLOSED) connect();
    // Una prova dell'allarme in corso rimanda il ritorno: dura pochi secondi.
    const drill = linked && state.lightning.drill;
    if (now - lastTouch >= IDLE_MS && !drill) {
      lastTouch = now;
      // `hide` chiude anche la scelta di un punto rimasta aperta.
      openAir(false);
      warning.close();
      forecast.close();
      call(currentPage, "hide");
      showPage(homePage(state));
      call("map", "reset");
    }
  }

  for (const type of ["pointerdown", "keydown", "wheel"]) {
    document.addEventListener(
      type,
      () => {
        lastTouch = performance.now();
      },
      { capture: true, passive: true },
    );
  }
  for (const button of document.querySelectorAll("[data-page]")) {
    button.addEventListener("click", () => showPage(button.dataset.page));
  }
  byId("air").addEventListener("click", () => openAir(byId("air-box").hidden));
  // Un tocco altrove chiude il riquadro.
  document.addEventListener("click", ({ target }) => {
    if (!target.closest("#air, #air-box")) openAir(false);
    if (!target.closest("#warning, #warning-box")) warning.close();
  });
  document.addEventListener("contextmenu", (event) => event.preventDefault());

  connect();
  armLostWatch();
  setInterval(tick, TICK_MS);
  tick();
}

// I test importano questo modulo fuori dal browser.
if (typeof document !== "undefined") start();
