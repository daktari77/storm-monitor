// Pagina Impostazioni: posizione, soglie, suono, notte, notifiche, stato delle fonti.

import { notificationStatus, postCommand } from "./alarm.js";
import { feedStatus, feedTime, parseCoordinate, shiftTime } from "./format.js";
import { askText, closeKeyboard } from "./keyboard.js";
import { latLonToLocator, locatorToLatLon } from "./locator.js";
import { createWifiPanel } from "./wifi.js";

const SAVE_DELAY_MS = 600;

const FEED_NAMES = {
  dpc: "Radar Italia (DPC)",
  weather_alert: "Allerta (Prot. Civile)",
  rainviewer: "Radar di riserva (RainViewer)",
  ingv: "Terremoti Italia (INGV)",
  usgs: "Terremoti mondo (USGS)",
  weather: "Meteo locale (Open-Meteo)",
  air: "Qualità aria (Open-Meteo)",
  air_map: "Mappa aria (Open-Meteo)",
  wind: "Vento (Open-Meteo)",
  wwv: "Indici SFI, A, K (NOAA)",
  xray: "Raggi X (NOAA)",
  kp_forecast: "Previsione Kp (NOAA)",
  ssn: "Macchie solari (NOAA)",
  celestrak: "Orbite (CelesTrak)",
  satnogs: "Frequenze (SatNOGS)",
};

const clamp = (value, min, max) => Math.min(Math.max(value, min), max);

// `next` calcola il valore dopo un tocco: direction vale -1 o 1.
// 0 vale «tutti» e viene dopo la distanza più grande.
const QUAKE_DISTANCES = [100, 200, 300, 500, 1000, 2000, 0];

/** Distanza successiva nell'elenco; un valore che non c'è passa al più vicino. */
export function nextDistance(value, direction) {
  const order = (km) => km || Infinity;
  const candidates = QUAKE_DISTANCES.filter((km) =>
    direction > 0 ? order(km) > order(value) : order(km) < order(value));
  return (direction > 0 ? candidates[0] : candidates.at(-1)) ?? value;
}

const STEPPERS = {
  attention_km: {
    name: "soglia di attenzione",
    text: (value) => `${value} km`,
    next: (value, direction, now) => clamp(value + 5 * direction, now.alarm_km, 300),
  },
  alarm_km: {
    name: "soglia di allarme",
    text: (value) => `${value} km`,
    next: (value, direction, now) => clamp(value + 5 * direction, 5, now.attention_km),
  },
  air_limit: {
    name: "soglia dell'aria",
    text: (value) => String(value),
    next: (value, direction) => clamp(value + 10 * direction, 10, 200),
  },
  volume: {
    name: "volume",
    text: (value) => `${value}%`,
    next: (value, direction) => clamp(value + 10 * direction, 0, 100),
  },
  quake_min: {
    name: "magnitudo minima dei terremoti",
    text: (value) => `M ${value.toLocaleString("it-IT", { minimumFractionDigits: 1 })}`,
    next: (value, direction) => clamp(value + 0.5 * direction, 2, 6),
  },
  quake_km: {
    name: "distanza dei terremoti",
    text: (value) => (value ? `${value} km` : "Tutti"),
    next: (value, direction) => nextDistance(value, direction),
  },
  night_start: {
    name: "inizio della notte",
    text: (value) => value,
    next: (value, direction) => shiftTime(value, 30 * direction),
  },
  night_end: {
    name: "fine della notte",
    text: (value) => value,
    next: (value, direction) => shiftTime(value, 30 * direction),
  },
};

const byId = (id) => document.getElementById(id);

/**
 * Locator da mostrare e sua nota. Il centro esatto di un quadrato di 4 caratteri viene
 * da un locator di 4 caratteri: scriverne 6 farebbe sembrare precisa la posizione.
 */
export function positionLabel({ qth_lat, qth_lon }, locator) {
  // In LAN il server manda 4 caratteri e una posizione arrotondata, che può
  // cadere sul centro per caso.
  if (qth_lat !== null && locator?.length !== 4) {
    const square = latLonToLocator(qth_lat, qth_lon).slice(0, 4);
    const center = locatorToLatLon(square);
    const same = (a, b) => Math.abs(a - b) < 1e-9;
    if (same(center.lat, qth_lat) && same(center.lon, qth_lon)) {
      return { locator: square, note: "centro del quadrato" };
    }
  }
  return { locator: locator ?? "", note: "" };
}

/** Salva alcune impostazioni; rende quelle nuove oppure il testo dell'errore. */
export async function putSettings(changes) {
  try {
    const response = await fetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(changes),
      signal: AbortSignal.timeout(10_000),
    });
    const reply = await response.json();
    if (response.ok) return { settings: reply };
    return { error: typeof reply.detail === "string" ? reply.detail : "Modifica non salvata" };
  } catch {
    return { error: "Modifica non salvata: il server non risponde" };
  }
}

export function createSettingsPage({ pickPoint }) {
  const page = byId("page-settings");
  let state = null;
  // Modifiche mostrate subito e inviate dopo l'ultimo tocco.
  let pending = {};
  let timer = null;
  let saving = Promise.resolve();

  const current = () => ({ ...state.settings, ...pending });
  const say = (text) => {
    byId("settings-message").textContent = text;
  };

  async function flush() {
    const changes = pending;
    const { settings, error } = await putSettings(changes);
    if (settings) state.settings = settings;
    // Restano in attesa solo i campi toccati di nuovo durante il salvataggio.
    pending = Object.fromEntries(
      Object.entries(pending).filter(([name, value]) => changes[name] !== value),
    );
    say(error ?? "Salvato");
    render();
  }

  function change(changes, delay = SAVE_DELAY_MS) {
    if (!state?.editable) return;
    pending = { ...pending, ...changes };
    say("");
    render();
    clearTimeout(timer);
    timer = setTimeout(() => {
      saving = saving.then(flush);
    }, delay);
  }

  const setPosition = ({ lat, lon }) => change({ qth_lat: lat, qth_lon: lon }, 0);

  async function askLocator() {
    const text = await askText({
      title: "Locator",
      layout: "locator",
      maxLength: 6,
      confirm: "Salva",
      validate: (value) =>
        locatorToLatLon(value) ? null : "Servono 4 o 6 caratteri, per esempio JN61 o JN61FV",
    });
    if (text !== null) setPosition(locatorToLatLon(text));
  }

  async function askCallsign() {
    const text = await askText({
      title: "Nominativo (vuoto: nessuno)",
      layout: "callsign",
      maxLength: 12,
      confirm: "Salva",
      validate: () => null,
    });
    if (text !== null) change({ callsign: text }, 0);
  }

  async function askCoordinates() {
    const ask = (title, limit, confirm) =>
      askText({
        title,
        layout: "number",
        maxLength: 10,
        confirm,
        validate: (value) =>
          parseCoordinate(value, limit) === null ? `Serve un numero da -${limit} a ${limit}` : null,
      });
    const lat = await ask("Latitudine", 90, "Avanti");
    if (lat === null) return;
    const lon = await ask("Longitudine", 180, "Salva");
    if (lon === null) return;
    setPosition({ lat: parseCoordinate(lat, 90), lon: parseCoordinate(lon, 180) });
  }

  async function askOnMap() {
    const point = await pickPoint();
    if (point) setPosition(point);
  }

  const steppers = [...page.querySelectorAll(".stepper")].map((box) => {
    const field = box.dataset.field;
    const { name, text, next } = STEPPERS[field];
    const output = document.createElement("output");
    const button = (direction, icon, verb) => {
      const element = document.createElement("button");
      element.type = "button";
      element.setAttribute("aria-label", `${verb} ${name}`);
      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.classList.add("icon");
      const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
      use.setAttribute("href", icon);
      svg.append(use);
      element.append(svg);
      element.addEventListener("click", () => {
        const now = current();
        change({ [field]: next(now[field], direction, now) });
      });
      return element;
    };
    const less = button(-1, "#i-minus", "Riduci");
    const more = button(1, "#i-plus", "Aumenta");
    box.append(less, output, more);
    return (settings) => {
      const value = settings[field];
      output.textContent = text(value);
      less.disabled = !state.editable || next(value, -1, settings) === value;
      more.disabled = !state.editable || next(value, 1, settings) === value;
    };
  });

  function renderFeeds() {
    byId("feed-rows").replaceChildren(
      ...Object.entries(state.feeds).map(([name, feed]) => {
        const row = document.createElement("tr");
        const time = feedTime(feed, Date.parse(state.server_time));
        for (const text of [FEED_NAMES[name] ?? name, time, feedStatus(feed)]) {
          row.insertCell().textContent = text;
        }
        return row;
      }),
    );
  }

  function renderAlarm(settings) {
    const { sound, notifications, drill } = state.lightning;
    byId("sound-error").hidden = !sound.error;
    byId("sound-error").textContent = `AUDIO NON DISPONIBILE (${sound.error})`;
    byId("alarm-test").disabled = !state.editable || drill;
    const on = settings.notifications;
    byId("notifications").textContent = on ? "ACCESE" : "SPENTE";
    byId("notifications").setAttribute("aria-pressed", String(on));
    byId("notify-status").textContent = notificationStatus(notifications);
    byId("notify-test").disabled = !state.editable || !state.settings.notifications;
  }

  function render() {
    const settings = current();
    const known = settings.qth_lat !== null;
    const degrees = (value) => value.toLocaleString("it-IT", { maximumFractionDigits: 4 });
    const { locator, note } = positionLabel(settings, state.locator);
    byId("qth-locator").textContent = known ? locator : "Posizione non impostata";
    byId("qth-note").textContent = note;
    byId("qth-locator").classList.toggle("unset", !known);
    byId("qth-coordinates").textContent = known
      ? `Latitudine ${degrees(settings.qth_lat)}, longitudine ${degrees(settings.qth_lon)}`
      : "Serve per centrare la mappa e per calcolare la distanza dei fulmini.";
    byId("callsign").textContent = settings.callsign || (state.editable ? "Imposta" : "Riservato");
    for (const renderStepper of steppers) renderStepper(settings);
    byId("night-sound").textContent = settings.night_sound ? "ACCESO" : "SPENTO";
    byId("night-sound").setAttribute("aria-pressed", String(settings.night_sound));
    for (const button of page.querySelectorAll("[data-edit]")) button.disabled = !state.editable;
    renderAlarm(settings);
    if (!state.editable) say("Sola lettura: le modifiche si fanno dal monitor");
    renderFeeds();
  }

  // «Annulla» prende il posto di «Spegni»: un doppio tocco non spegne il monitor.
  function askPowerOff(asking) {
    byId("power-ask").textContent = asking ? "Annulla" : "Spegni il monitor";
    byId("power-confirm").hidden = !asking;
  }

  function selectTab(name) {
    askPowerOff(false);
    for (const tab of page.querySelectorAll("[data-tab]")) {
      tab.setAttribute("aria-selected", String(tab.dataset.tab === name));
    }
    for (const panel of page.querySelectorAll("[data-panel]")) {
      panel.hidden = panel.dataset.panel !== name;
    }
  }

  for (const tab of page.querySelectorAll("[data-tab]")) {
    tab.addEventListener("click", () => {
      selectTab(tab.dataset.tab);
      if (state?.editable) say("");
    });
  }
  createWifiPanel({ say });
  byId("callsign").addEventListener("click", askCallsign);
  byId("qth-by-locator").addEventListener("click", askLocator);
  byId("qth-by-coordinates").addEventListener("click", askCoordinates);
  byId("qth-by-map").addEventListener("click", askOnMap);
  byId("night-sound").addEventListener("click", () =>
    change({ night_sound: !current().night_sound }),
  );

  byId("notifications").addEventListener("click", () =>
    change({ notifications: !current().notifications }),
  );
  byId("alarm-test").addEventListener("click", async () => {
    say((await postCommand("/api/alarm/test")) ?? "");
  });
  byId("notify-test").addEventListener("click", async () => {
    say((await postCommand("/api/notify/test")) ?? "Messaggio di prova in partenza");
  });

  byId("power-ask").addEventListener("click", () => {
    say("");
    askPowerOff(byId("power-confirm").hidden);
  });
  byId("power-confirm").addEventListener("click", async () => {
    askPowerOff(false);
    say("Spegnimento in corso");
    const error = await postCommand("/api/power-off");
    if (error) say(error);
  });

  return {
    show() {
      if (state?.editable) say("");
    },
    update(next) {
      state = next;
      render();
    },
    hide() {
      askPowerOff(false);
      closeKeyboard();
    },
  };
}
