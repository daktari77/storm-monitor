// Pagina Radio: orologi, mappa del mondo, indici, stima per banda e previsione del Kp.

import { dataTime, localClock, localTime, utcClock } from "./format.js";
import { sunAltitude } from "./greyline.js";
import { createPassLoader } from "./satellites.js";
import { positionLabel } from "./settings.js";
import { trackPosition } from "./track.js";
import { createWorldMap } from "./worldmap.js";

const REDRAW_MS = 10_000;
const KP_SLOT_MS = 3 * 3_600_000;
const KP_BARS = 24;
const KP_MAX = 9;
const KP_ACTIVE = 4;
const KP_STORM = 5;
// Sotto questo numero di barre il nome intero del giorno non ci sta.
const FULL_NAME_BARS = 6;

const DAYS = ["domenica", "lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato"];
const LEVELS = { good: "Buona", fair: "Discreta", poor: "Scarsa" };
// Soglie NOAA in W/m² diviso 1e-5: M1 vale 1, X1 vale 10.
const BLACKOUTS = [
  [200, "R5 estremo"],
  [100, "R4 severo"],
  [10, "R3 forte"],
  [5, "R2 moderato"],
  [1, "R1 lieve"],
];

const byId = (id) => document.getElementById(id);

// --- Testi ---

/** Numero con al più un decimale; «n.d.» se manca. */
export function numberText(value) {
  if (!Number.isFinite(value)) return "n.d.";
  return String(Math.round(value * 10) / 10).replace(".", ",");
}

/** Stato del campo geomagnetico; vuoto se K manca. */
export function fieldText(k) {
  if (!Number.isFinite(k)) return "";
  if (k >= KP_STORM) return "tempesta geomagnetica";
  return k >= KP_ACTIVE ? "campo attivo" : "campo quieto";
}

/** Effetto della classe X sulle HF, nella scala R della NOAA; vuoto se la classe manca. */
export function blackoutText(xray) {
  if (!xray) return "";
  const flux = Number(xray.slice(1)) * ({ M: 1, X: 10 }[xray[0]] ?? 0);
  const level = BLACKOUTS.find(([limit]) => flux >= limit);
  return level ? `blackout ${level[1]}` : "nessun blackout radio";
}

/** Colonna della stima che vale adesso al QTH: "day", "night", o null senza posizione. */
export function dayPeriod({ qth_lat, qth_lon }, now) {
  if (qth_lat === null || qth_lon === null) return null;
  return sunAltitude(qth_lat, qth_lon, new Date(now)) > 0 ? "day" : "night";
}

/** Previsione [ora, Kp][] in giorni locali, dalla fascia in corso: {name, max, bars}. */
export function forecastDays(forecast, now) {
  const days = new Map();
  const ahead = forecast.filter(([time]) => Date.parse(time) + KP_SLOT_MS > now);
  for (const [time, kp] of ahead.slice(0, KP_BARS)) {
    const date = new Date(time);
    const key = date.toDateString();
    if (!days.has(key)) days.set(key, { name: DAYS[date.getDay()], max: kp, bars: [] });
    const day = days.get(key);
    day.max = Math.max(day.max, kp);
    day.bars.push({ time, kp });
  }
  return [...days.values()];
}

// --- Pagina ---

export function createRadioPage() {
  const page = byId("page-radio");
  const world = createWorldMap();
  let state = null;
  let now = Date.now();
  let drawnAt = -Infinity;
  let iss = { track: [], elements_old: false };

  // La traccia cambia a ogni ricalcolo dei passaggi e non dipende dalla posizione.
  const loadTrack = createPassLoader({
    place: () => null,
    key: () => state.passes.version,
    async request() {
      const response = await fetch("/api/iss", { signal: AbortSignal.timeout(10_000) });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json();
    },
    accept({ track, elements_old }) {
      iss = {
        track: track.map((point) => ({ ...point, time: Date.parse(point.time) })),
        elements_old,
      };
      render();
    },
  });

  /** Attenua le parti di una fonte vecchia e scrive l'ora del dato; vero se è vecchia. */
  function markOld(name, ...parts) {
    const { stale, updated_at, data_at } = state.feeds[name];
    const old = stale && updated_at !== null;
    for (const id of parts) byId(id).classList.toggle("old-data", old);
    const note = byId(`${name}-old`);
    note.hidden = !old;
    note.textContent = old ? `DATI VECCHI, ${dataTime(data_at ?? updated_at, now)}` : "";
    return old;
  }

  function renderIndices() {
    const weather = state.space_weather;
    byId("radio-sfi").textContent = numberText(weather.sfi);
    byId("radio-a").textContent = numberText(weather.a_index);
    byId("radio-k").textContent = numberText(weather.k_index);
    byId("radio-xray").textContent = weather.xray_class ?? "n.d.";
    byId("radio-ssn").textContent = numberText(weather.ssn);
    const oldK = markOld("wwv", "radio-sun-indices", "radio-k-index", "radio-bands");
    byId("radio-field").textContent = oldK ? "" : fieldText(weather.k_index);
    markOld("ssn", "radio-ssn-index");
    // Un brillamento passa in fretta: col dato vecchio l'effetto non si dà per attuale.
    const old = markOld("xray", "radio-xray-index");
    byId("radio-blackout").textContent = old ? "" : blackoutText(weather.xray_class);
  }

  function renderBands() {
    const { bands } = state;
    const period = dayPeriod(state.settings, now);
    for (const time of ["day", "night"]) {
      byId(`radio-now-${time}`).hidden = time !== period;
    }
    for (const cell of page.querySelectorAll("[data-time]")) {
      cell.classList.toggle("now", cell.dataset.time === period);
    }
    for (const cell of page.querySelectorAll("td[data-band]")) {
      const level = bands?.[cell.dataset.band][cell.dataset.time];
      cell.dataset.level = level ?? "";
      cell.querySelector("span").textContent = LEVELS[level] ?? "n.d.";
    }
  }

  function renderForecast() {
    const days = forecastDays(state.space_weather.kp_forecast, now);
    byId("kp-empty").hidden = days.length > 0;
    byId("kp-plot").hidden = days.length === 0;
    markOld("kp_forecast", "kp-plot");
    byId("kp-days").replaceChildren(
      ...days.map(({ name, max, bars }) => {
        const day = document.createElement("div");
        day.className = "kp-day";
        day.style.flexGrow = bars.length;
        const columns = document.createElement("div");
        columns.className = "kp-bars";
        columns.append(
          ...bars.map(({ kp }) => {
            const bar = document.createElement("i");
            bar.style.height = `${(Math.min(kp, KP_MAX) / KP_MAX) * 100}%`;
            bar.classList.toggle("storm", kp >= KP_STORM);
            return bar;
          }),
        );
        const full = bars.length >= FULL_NAME_BARS;
        const label = document.createElement("p");
        label.textContent = `${full ? name : name.slice(0, 3)} `;
        const value = document.createElement("strong");
        value.textContent = numberText(max);
        label.append(value);
        day.append(columns, label);
        return day;
      }),
    );
  }

  function render() {
    if (page.hidden || !state) return;
    drawnAt = now;
    const { settings } = state;
    const known = settings.qth_lat !== null && settings.qth_lon !== null;
    byId("radio-locator").textContent = known
      ? positionLabel(settings, state.locator).locator
      : "n.d.";
    byId("radio-callsign").textContent = settings.callsign ?? "";
    byId("radio-callsign").hidden = !settings.callsign;
    byId("radio-station").classList.toggle("named", Boolean(settings.callsign));
    // Oltre i circoli polari il Sole può non sorgere o non tramontare: niente orari.
    const sun = state.sun?.rise ? state.sun : null;
    byId("radio-sun").hidden = !sun;
    byId("radio-rise").textContent = sun ? localTime(sun.rise) : "";
    byId("radio-set").textContent = sun ? localTime(sun.set) : "";
    renderIndices();
    renderBands();
    renderForecast();
    world.draw(now, { track: iss.track, qth: known ? [settings.qth_lat, settings.qth_lon] : null });
    const position = trackPosition(iss.track, now);
    byId("iss-note").hidden = Boolean(position) && !iss.elements_old;
    byId("iss-note").textContent = position
      ? "ISS: ELEMENTI ORBITALI VECCHI"
      : "ISS: posizione n.d.";
  }

  return {
    show: render,
    update(next) {
      state = next;
      now = Date.parse(state.server_time);
      render();
      loadTrack();
    },
    /** A ogni secondo, con l'ora del server. */
    tick(serverNow) {
      now = serverNow;
      byId("radio-utc").textContent = utcClock(now);
      byId("radio-local").textContent = localClock(now);
      if (Math.abs(now - drawnAt) >= REDRAW_MS) render();
    },
  };
}
