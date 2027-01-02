// Controlla l'impaginazione in Chromium: node tools/check_layout.mjs URL CARTELLA
//
// Apre ogni schermata a 1024×600, salva l'immagine nella cartella ed esce con errore
// se un bersaglio è sotto 60×60 px, se due elementi si sovrappongono o se qualcosa
// esce dallo schermo. Dal server prende solo i file della pagina e la forma dello
// stato: posizione, fulmini, radar e satelliti sono inventati qui, i comandi non lo raggiungono.

import { spawn } from "node:child_process";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const CHROMIUM = "/usr/bin/chromium";
const SCREEN = { width: 1024, height: 600 };
const MIN_TARGET = 60;
const MIN_FONT = 16;
// Tolleranza per le misure frazionarie.
const EPSILON = 0.5;
// Schermate controllate insieme.
const TABS = 6;

// --- Geometria ---

const intersection = (a, b) => {
  const x = Math.max(a.x, b.x);
  const y = Math.max(a.y, b.y);
  return {
    x,
    y,
    width: Math.min(a.x + a.width, b.x + b.width) - x,
    height: Math.min(a.y + a.height, b.y + b.height) - y,
  };
};
const isVisible = ({ width, height }) => width > EPSILON && height > EPSILON;
const overlap = (a, b) => isVisible(intersection(a, b));
const contains = (outer, inner) =>
  inner.x >= outer.x - EPSILON &&
  inner.y >= outer.y - EPSILON &&
  inner.x + inner.width <= outer.x + outer.width + EPSILON &&
  inner.y + inner.height <= outer.y + outer.height + EPSILON;

/**
 * Elenca i difetti di una schermata. Ogni riquadro ha `x`, `y`, `width`, `height` e:
 * - `role`: `target` è un bersaglio, gli altri nomi servono solo ad `avoid`;
 * - `avoid`: ruoli con cui non deve sovrapporsi, salvo gli elementi che lo contengono;
 * - `parents`: id degli elementi che lo contengono; `within`: id di quello da cui non esce;
 * - `clip`: zona visibile di un contenitore che scorre;
 * - `layer` e `cover`: un riquadro opaco nasconde ciò che gli sta tutto sotto.
 */
export function layoutProblems(boxes, screen = SCREEN) {
  const problems = [];
  const covers = boxes.filter((box) => box.cover && isVisible(box));
  const above = (cover, box) => cover.layer > box.layer && !box.parents.includes(cover.id);
  const shown = boxes
    .map((box) => ({ ...box, seen: box.clip ? intersection(box, box.clip) : box }))
    .filter(({ seen }) => isVisible(seen))
    .filter((box) => !covers.some((cover) => above(cover, box) && contains(cover, box.seen)));

  for (const { name, role, width, height, seen } of shown) {
    if (role === "target" && Math.min(width, height) < MIN_TARGET - EPSILON) {
      problems.push(`«${name}» è troppo piccolo: ${Math.round(width)}×${Math.round(height)}`);
    }
    if (!contains({ x: 0, y: 0, ...screen }, seen)) problems.push(`«${name}» esce dallo schermo`);
  }
  for (const box of shown) {
    const holder = box.within && shown.find(({ id }) => id === box.within);
    if (holder && !contains(holder, box.seen)) problems.push(`«${box.name}» esce da «${holder.name}»`);
    for (const cover of covers) {
      if (box.role === "target" && above(cover, box) && overlap(cover, box.seen)) {
        problems.push(`«${cover.name}» copre in parte «${box.name}»`);
      }
    }
  }
  shown.forEach((a, index) => {
    for (const b of shown.slice(index + 1)) {
      if (a.layer !== b.layer || a.parents.includes(b.id) || b.parents.includes(a.id)) continue;
      const [first, second] = a.avoid.includes(b.role) ? [a, b] : [b, a];
      if (first.avoid.includes(second.role) && overlap(a.seen, b.seen)) {
        problems.push(`«${first.name}» si sovrappone a «${second.name}»`);
      }
    }
  });
  return problems;
}

// --- Stati inventati ---

const minutesAgo = (minutes) => new Date(Date.now() - minutes * 60_000).toISOString();
const QTH = { qth_lat: 41.5, qth_lon: 13 };
const FAR_STRIKE = { last_distance_km: 34.2, last_bearing_deg: 315, last_age_s: 130 };
const NEAR_STRIKE = { last_distance_km: 12.4, last_bearing_deg: 225, last_age_s: 200 };
const STRIKES = Array.from({ length: 24 }, (_, i) => ({
  lat: 41.72 + 0.09 * Math.sin(i * 2.4) + i * 0.015,
  lon: 12.72 + 0.12 * Math.cos(i * 2.4) - i * 0.02,
  age: i * 75,
}));
const QUAKES = [
  { id: "a", lat: 42.4, lon: 13.3, magnitude: 3.4, depth_km: 9.6, place: "5 km NO L'Aquila (AQ)" },
  { id: "b", lat: 40.8, lon: 14.1, magnitude: 2.1, depth_km: 2.3, place: "Campi Flegrei" },
].map((quake, i) => ({ ...quake, time: minutesAgo(30 + i * 500) }));
/** Elenco più lungo dello schermo, con il caso di testo più largo in testa. */
const QUAKE_LIST = Array.from({ length: 14 }, (_, i) => ({
  ...QUAKES[i % 2],
  id: `elenco-${i}`,
  magnitude: i ? 2 + i / 10 : 4.6,
  place: i ? QUAKES[i % 2].place : "Costa Calabra sud-occidentale (Reggio di Calabria)",
  distance_km: i ? 40 * i : 249.6,
  bearing_deg: 315,
  time: minutesAgo(12 + i * 95),
}));

const AIR = {
  aqi: 40, level: "fair", pm2_5: 12.9, pm10: 17.8, nitrogen_dioxide: 8.4, ozone: 61, time: minutesAgo(20),
};
const WARNING = {
  level: "orange",
  zone: "Valle d'Aosta centrale, Valle del Gran San Bernardo da Aosta a Valpelline, Valle di Saint-Barthélemy e Valtournenche",
  issued: "2027-01-02T15:54",
  today: { storms: "yellow", hydraulic: null, hydrogeological: "none" },
  tomorrow: { storms: "orange", hydraulic: "orange", hydrogeological: "yellow" },
};
const AIR_MAP = {
  time: minutesAgo(20),
  url: `data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" width="416" height="535"><defs><linearGradient id="g" x2="0.6" y2="1"><stop stop-color="%237b2cbf"/><stop offset=".3" stop-color="%23ff9f1c"/><stop offset=".5" stop-color="%23ffe66d"/><stop offset="1" stop-color="%232ec4b6"/></linearGradient></defs><rect width="416" height="535" fill="url(%23g)"/></svg>`,
  bounds: [36, 6, 47.9, 19],
  scale: [[0, "#2ec4b6"], [20, "#8fe3d0"], [40, "#ffe66d"], [60, "#ff9f1c"], [80, "#b95fa8"], [100, "#7b2cbf"]],
};
// Un vortice sull'Italia: tutte le direzioni e tutte le forze.
const WIND = {
  time: minutesAgo(20), bounds: [36, 6, 47.9, 19], rows: 11, columns: 11,
  vectors: Array.from({ length: 121 }, (_, i) => [(5 - Math.floor(i / 11)) * 9, ((i % 11) - 5) * 9]),
};
// Attorno a dove il monitor è di prova: il primo è il più vicino e ha i testi più lunghi.
const PLANES = {
  status: "ready", updated_at: minutesAgo(0),
  aircraft: [[0.1, 0.1, 135], [0.5, -0.7, 20], [-0.4, 0.9, 270], [0.6, 0.8, null], [-0.5, -0.9, 200], [0.2, 1.1, 310]]
    .map(([lat, lon, track], i) => ({
      hex: `4ca0${i}`, flight: i ? `ITY${100 + i}` : "EJU62UDW", registration: "OE-IZJ", type: "A320",
      lat: 41.9 + lat, lon: 12.5 + lon, altitude_m: 10_400, speed_kmh: 1035, track, climb_ms: i ? 0 : -15.2,
    })),
};
const BAD_AIR = { ...AIR, aqi: 128, level: "extreme", pm2_5: 151.2, pm10: 288.6, nitrogen_dioxide: null };

/** Elenco tagliato: 500 fulmini sparsi attorno al QTH. */
const MANY_STRIKES = {
  strikes_cut: true,
  strikes: Array.from({ length: 500 }, (_, i) => ({
    lat: 41.7 + 1.3 * Math.sin(i * 2.4) * Math.sqrt(i / 500),
    lon: 13 + 1.7 * Math.cos(i * 2.4) * Math.sqrt(i / 500),
    age: (i * 37) % 1800,
  })),
};

const attention = { display: "attention", level: 1, trend: "closer", ...FAR_STRIKE };
const alarm = { display: "alarm", level: 2, id: "allarme", count: 124, trend: "away", ...NEAR_STRIKE };
const down = { source_ok: false };
const muted = { sound: { error: null, problem: "off" } };
const broken = { sound: { error: "aplay terminato con codice 1", problem: "unavailable" } };
const unsent = {
  notifications: {
    configured: true,
    sending: false,
    last_error: "bot bloccato o senza permesso (HTTP 403), invio abbandonato",
    last_sent_at: null,
  },
};
const notifying = { settings: { notifications: true } };
const drill = {
  drill: true,
  drill_alarm: { id: "prova", silenced: false, ...NEAR_STRIKE, last_distance_km: 10 },
};
const FEED_ERRORS = {
  dpc: { stale: true, error: "risposta HTTP 503" },
  wwv: { stale: true, data_at: minutesAgo(3 * 1440) },
  rainviewer: { stale: false, error: "server delle tile non ammesso" },
  usgs: { stale: true, error: "nessun evento USGS leggibile" },
};

const bandLevels = (text) =>
  Object.fromEntries(
    text.split(" ").map((pair, i) => {
      const [day, night] = [...pair].map((key) => ({ g: "good", f: "fair", p: "poor" })[key]);
      return [["80-40", "30-20", "17-15", "12-10"][i], { day, night }];
    }),
  );

/** Stato della pagina Radio in un certo istante: indici, livelli per banda e Kp previsto. */
function radioState({ at = new Date().toISOString(), bands = "pg gg gf fp", kp = [2, 3, 4.33, 5.67, 6.33, 3, 1.67, 2], ...values } = {}) {
  const slot = 3 * 3_600_000;
  const start = Math.floor(Date.parse(at) / slot) * slot;
  return {
    server_time: at,
    bands: bands && bandLevels(bands),
    space_weather: {
      sfi: 142,
      a_index: 8,
      k_index: 2.33,
      ssn: 118,
      xray_class: "C3.2",
      kp_forecast: kp && Array.from({ length: 24 }, (_, i) => [new Date(start + i * slot).toISOString(), kp[(i + (i >> 3)) % kp.length]]),
      ...values,
    },
  };
}
const STORM = { bands: "pp pp pp pp", k_index: 6, a_index: 132, xray_class: "X12.4", kp: [6, 7.67, 8.33, 5, 4.67, 4] };
const MISSING = { bands: null, sfi: null, a_index: null, k_index: null, ssn: null, xray_class: null, kp_forecast: [] };
const RADIO_FEEDS = ["wwv", "xray", "kp_forecast", "ssn"];
const oldFeeds = Object.fromEntries(
  RADIO_FEEDS.map((name) => [name, { stale: true, updated_at: minutesAgo(5), data_at: minutesAgo(3 * 1440), error: null }]),
);
const absentFeeds = Object.fromEntries(
  RADIO_FEEDS.map((name) => [name, { stale: true, updated_at: null, error: "tempo scaduto" }]),
);
const ALPS = { qth_lat: 46, qth_lon: 10 };
const inHours = (hours) => new Date(Date.now() + hours * 3_600_000).toISOString();
const OUTLOOK = { storm_from: inHours(3), gust_from: inHours(5), gust_kmh: 105, peak_from: null, peak_kmh: null };
// La riga più lunga possibile: due cifre per ogni ora.
const at23 = new Date(new Date().setHours(23, 0, 0, 0)).toISOString();
const LONGEST = { storm_from: inHours(-1), gust_from: inHours(-1), gust_kmh: 55, peak_from: at23, peak_kmh: 105 };
/** Previsione che comincia all'ora data: temporali, raffiche forti e valori larghi. */
const forecastFrom = (hour) => Array.from({ length: 24 }, (_, i) => ({
  start: new Date(new Date().setHours(hour + i, 0, 0, 0)).toISOString(),
  storm: i > 4 && i < 9,
  gust_kmh: i > 4 && i < 9 ? 105 : 18 + i,
  rain_mm: i > 4 && i < 9 ? 3.4 * (i - 3) : 0,
  temperature_c: 9 - i,
  wind_kmh: 24,
  wind_deg: 315,
}));
const noPosition = { qth_lat: null, qth_lon: null };

// Passaggi: [satellite, minuti all'inizio, durata, elevazione massima, da, a].
const PASSES = [
  [25544, 42, 10, 78, 312, 128],
  [53109, 65, 95, 44, 190, 20],
  [47960, 130, 11, 23, 15, 95],
  [27607, 170, 13, 88, 350, 170],
  [25544, 134, 9, 31, 280, 80],
  [57172, 230, 10, 12, 200, 310],
  [47960, 260, 11, 65, 180, 5],
  [27607, 300, 13, 17, 90, 10],
];
const SATELLITE_NAMES = {
  25544: "ISS (ZARYA)",
  27607: "SAUDISAT 1C (SO-50)",
  47960: "CUBESX-HSE 3 (RS42S)",
  53109: "GREENCUBE (IO-117)",
  57172: "POLYTECH-UNIVERSE 3 (RS46S)",
};
const TRANSMITTERS = Array.from({ length: 41 }, (_, i) => ({
  description: ["Mode V/U FM - Voice Repeater with CTCSS 67 Hz", "Mode V APRS", "Ku Band Digital Data Downlink"][i % 3],
  uplink_hz: i % 3 === 2 ? null : 145_990_000,
  downlink_hz: i % 3 === 2 ? 15_003_400_000 : 437_812_500,
  mode: ["FM", "AFSK", "DVB-S2"][i % 3],
}));
const GROUP = [
  ...Object.entries(SATELLITE_NAMES).map(([id, name]) => ({ norad_id: Number(id), name, available: true })),
  ...Array.from({ length: 92 }, (_, i) => ({ norad_id: 60_000 + i, name: `SATELLITE DI PROVA ${i} (XX-${i})`, available: true })),
  { norad_id: 99_999, name: "NORAD 99999", available: false },
].sort((a, b) => a.name.localeCompare(b.name));

const tap = (selector) => `document.querySelector(${JSON.stringify(selector)}).click()`;
const type = (text) =>
  `for (const key of ${JSON.stringify([...text])})
     [...document.querySelectorAll("#keyboard-keys button")].find((b) => b.textContent === key).click()`;
const reduce = tap("#alarm-resize");
const lose = "layoutCheck.skip(16_000)";
const section = (name) => tap(`[data-tab="${name}"]`);

// La ricerca vera chiede NetworkManager: qui risponde la pagina stessa.
const wifiList = `window.fetch = async () => Response.json({ networks: [
  { ssid: "Stazione radio IK0 con un nome lungo", signal: 80, security: "psk", active: true },
  { ssid: "Ospiti", signal: 55, security: "open", active: false },
  { ssid: "Ufficio", signal: 40, security: "unsupported", active: false }] });
  document.querySelector("#wifi-scan").click()`;
const password = tap("#wifi-list button");
/**
 * Schermate da controllare. `page` è il nome della pagina nella barra in basso;
 * `lightning`, `settings` e gli altri campi cambiano lo stato; `steps` sono i tocchi.
 * `passes`: `shift` sposta i passaggi di alcuni minuti, `first` e `only` ne scelgono una
 * parte, `old`, `missing` e `silent` tolgono qualità, presenza e frequenze ai satelliti.
 * Una pagina nuova si aggiunge con una riga.
 */
const SCREENS = [
  { name: "mappa", page: "map" },
  { name: "mappa-dati-assenti", page: "map", lightning: { display: "unavailable", ...down }, radar: null, quakes: [] },
  { name: "mappa-avvisi", page: "map", lightning: { ...attention, ...down }, state: { clock_synced: false }, radar: { old: true } },
  { name: "mappa-osservazione", page: "map", lightning: { display: "observing", observing_left_s: 1800 } },
  { name: "mappa-attenzione", page: "map", lightning: { ...attention, last_distance_km: 0.4 } },
  { name: "mappa-scelta-punto", page: "settings", steps: [tap("#qth-by-map")] },
  { name: "mappa-connessione-persa", page: "map", state: { clock_synced: false }, steps: [lose] },
  { name: "mappa-rainviewer", page: "map", lightning: attention, radar: { provider: "rainviewer" } },
  { name: "mappa-rainviewer-vecchio", page: "map", lightning: { ...attention, ...down }, state: { clock_synced: false }, radar: { provider: "rainviewer", old: true } },
  { name: "mappa-rainviewer-notte", page: "map", state: { night: true }, radar: { provider: "rainviewer" } },
  { name: "mappa-rainviewer-lan", page: "map", state: { editable: false, locator: "JN61" }, radar: { provider: "rainviewer" } },
  { name: "mappa-fulmini-tagliati", page: "map", lightning: { ...attention, ...MANY_STRIKES } },
  { name: "mappa-fulmini-tagliati-interrotti", page: "map", lightning: { ...attention, ...MANY_STRIKES, ...down }, radar: { provider: "rainviewer", old: true } },
  { name: "mappa-guasta", page: "map", lightning: attention, state: { quakes: null } },
  { name: "mappa-guasta-allarme-ridotto", page: "map", lightning: alarm, state: { quakes: null }, steps: [reduce] },
  { name: "radio-guasta", page: "radio", state: { space_weather: null } },
  { name: "mappa-notte", page: "map", state: { night: true } },
  { name: "allerta", page: "map", state: { weather_alert: WARNING }, steps: [tap("#warning")] },
  { name: "allerta-rossa-notte", page: "map", state: { weather_alert: { ...WARNING, level: "red" }, night: true, outlook: LONGEST }, steps: [tap("#warning")] },
  { name: "allerta-gialla", page: "map", state: { weather_alert: { ...WARNING, level: "yellow", tomorrow: null }, outlook: LONGEST } },
  { name: "allerta-osservazione", page: "map", lightning: { display: "observing", observing_left_s: 2700 }, state: { weather_alert: WARNING, outlook: LONGEST } },
  { name: "allerta-senza-fulmini", page: "map", lightning: { display: "unavailable", ...down }, state: { weather_alert: WARNING } },
  { name: "allerta-assente", page: "map", state: { weather_alert: { level: null } }, steps: [tap("#warning")] },
  { name: "mappa-aria", page: "map", steps: [tap("#air")] },
  { name: "mappa-aria-pessima", page: "map", state: { air: BAD_AIR, outlook: LONGEST }, steps: [tap("#air")] },
  { name: "mappa-aria-osservazione", page: "map", lightning: { display: "observing", observing_left_s: 2700 }, state: { air: { ...AIR, aqi: 55, level: "moderate" }, outlook: LONGEST } },
  { name: "mappa-aria-senza-fulmini", page: "map", lightning: { display: "unavailable", ...down }, state: { air: { ...AIR, aqi: 55, level: "moderate" } } },
  { name: "mappa-livello-aria", page: "map", steps: [tap("#layer-air")] },
  { name: "mappa-livello-aria-notte", page: "map", state: { night: true }, steps: [tap("#layer-air")] },
  { name: "mappa-vento-assente", page: "map", state: { wind: null } },
  { name: "mappa-livello-aria-assente", page: "map", state: { air_map: null }, steps: [tap("#layer-air")] },
  { name: "mappa-livello-aria-avviso", page: "map", passes: { shift: -38 }, steps: [tap("#layer-air")] },
  { name: "mappa-aria-assente", page: "map", state: { air: null, outlook: LONGEST } },
  { name: "ridotto-aria", page: "map", lightning: alarm, steps: [reduce] },
  { name: "terremoti", page: "map", quakes: QUAKE_LIST, steps: [tap("#quake-open")] },
  { name: "terremoti-soglie-larghe", page: "map", quakes: QUAKE_LIST, settings: { attention_km: 80, alarm_km: 40, quake_km: 1000, quake_min: 2.5 }, state: { night: true }, steps: [tap("#quake-open")] },
  { name: "terremoti-nessuno", page: "map", quakes: [], steps: [tap("#quake-open")] },
  { name: "terremoti-scelto", page: "map", quakes: QUAKE_LIST, steps: [tap("#quake-open"), tap("#quake-rows button")] },
  { name: "terremoto-forte", page: "map", state: { quake_notice: QUAKE_LIST[0] }, passes: { shift: -38 } },
  { name: "terremoto-forte-attenzione", page: "map", lightning: attention, state: { quake_notice: QUAKE_LIST[0] } },
  { name: "previsione", page: "map", state: { forecast: forecastFrom(13), outlook: OUTLOOK }, steps: [tap("#lightning")] },
  { name: "previsione-mezzanotte-vicina", page: "map", state: { forecast: forecastFrom(22) }, steps: [tap("#lightning")] },
  { name: "previsione-notte", page: "map", state: { forecast: forecastFrom(23), night: true }, steps: [tap("#lightning")] },
  { name: "previsione-assente", page: "map", state: { forecast: null }, steps: [tap("#lightning")] },
  { name: "previsione-attenzione", page: "map", lightning: attention, state: { forecast: forecastFrom(0) }, steps: [tap("#lightning")] },
  { name: "previsione-soglie-larghe", page: "map", settings: { attention_km: 80, alarm_km: 40 }, state: { forecast: forecastFrom(13) }, steps: [tap("#lightning")] },
  { name: "previsione-allarme", page: "map", lightning: alarm, state: { forecast: forecastFrom(13) }, steps: [tap("#lightning")] },
  { name: "mappa-previsioni", page: "map", state: { outlook: OUTLOOK } },
  { name: "mappa-previsioni-osservazione", page: "map", lightning: { display: "observing", observing_left_s: 2700 }, state: { outlook: OUTLOOK } },
  { name: "mappa-previsioni-lunghe", page: "map", state: { outlook: LONGEST } },
  { name: "mappa-previsioni-assenti-lunghe", page: "map", lightning: down, state: { outlook: LONGEST } },
  { name: "mappa-previsioni-raffiche", page: "map", state: { outlook: { ...LONGEST, storm_from: null } } },
  { name: "mappa-previsioni-assenti", page: "map", lightning: down, state: { outlook: OUTLOOK } },
  { name: "mappa-previsioni-attenzione", page: "map", lightning: attention, state: { outlook: OUTLOOK } },
  { name: "mappa-alpi-pioggia-debole", page: "map", settings: ALPS, radar: { weak: true } },
  { name: "mappa-alpi-pioggia-debole-notte", page: "map", settings: ALPS, state: { night: true }, radar: { weak: true } },
  { name: "aerei", page: "planes" },
  { name: "aerei-notte", page: "planes", state: { night: true } },
  { name: "aerei-nessuno", page: "planes", planes: { ...PLANES, aircraft: [] } },
  { name: "aerei-assenti", page: "planes", planes: { status: "error", updated_at: null, aircraft: [] }, state: { clock_synced: false } },
  { name: "ridotto-aerei", page: "planes", lightning: alarm, steps: [reduce] },
  { name: "satelliti", page: "satellites" },
  { name: "satelliti-scelto-dal-nome-lungo", page: "satellites", passes: { first: 5 }, steps: [tap("#sat-rows button")] },
  { name: "satelliti-seconda-pagina", page: "satellites", steps: [tap("#sat-next"), tap("#sat-more")] },
  { name: "satelliti-in-corso", page: "satellites", passes: { shift: -46 } },
  { name: "satelliti-notte", page: "satellites", passes: { shift: -46 }, state: { night: true } },
  { name: "satelliti-elementi-vecchi", page: "satellites", passes: { old: true, missing: true }, state: { clock_synced: false } },
  { name: "satelliti-mancante", page: "satellites", passes: { only: 2, missing: true } },
  { name: "satelliti-senza-frequenze", page: "satellites", passes: { silent: true } },
  { name: "satelliti-nessun-passaggio", page: "satellites", passes: { only: 0, missing: true } },
  { name: "satelliti-in-calcolo", page: "satellites", passes: { status: "computing", only: 0 } },
  { name: "satelliti-ricalcolo", page: "satellites", passes: { status: "computing" } },
  { name: "satelliti-senza-elementi", page: "satellites", passes: { status: "no_elements", only: 0 } },
  {
    name: "satelliti-senza-posizione",
    page: "satellites",
    settings: { qth_lat: null, qth_lon: null },
    passes: { status: "no_qth", only: 0 },
  },
  { name: "satelliti-sola-lettura", page: "satellites", state: { editable: false } },
  { name: "satelliti-scelta", page: "satellites", steps: [tap("#sat-choose")] },
  { name: "satelliti-scelta-avanti", page: "satellites", steps: [tap("#sat-choose"), tap("#choice-next"), tap("#choice-rows button")] },
  { name: "satelliti-avviso", page: "satellites", passes: { shift: -38 } },
  { name: "satelliti-tutti-gli-avvisi", page: "satellites", passes: { shift: -38, old: true }, state: { clock_synced: false } },
  { name: "mappa-avviso-passaggio", page: "map", passes: { shift: -38 } },
  { name: "mappa-avviso-nome-lungo", page: "map", passes: { first: 5, shift: -226 } },
  { name: "mappa-avviso-chiuso", page: "map", passes: { shift: -38 }, steps: [tap("#pass-notice-close")] },
  { name: "allarme-avviso-passaggio", page: "map", lightning: alarm, passes: { shift: -38 } },
  { name: "posizione", page: "settings", settings: { qth_lat: 41.5208, qth_lon: 13.0417 } },
  { name: "posizione-nominativo", page: "settings", settings: { callsign: "WW0WWW/WWWWW" } },
  { name: "posizione-assente", page: "settings", settings: { qth_lat: null, qth_lon: null }, state: { locator: null } },
  {
    name: "posizione-quadrato",
    page: "settings",
    steps: [tap("#qth-by-locator"), type("JN61"), tap("#keyboard-confirm")],
  },
  { name: "soglie", page: "settings", steps: [section("thresholds")] },
  { name: "suono", page: "settings", lightning: broken, steps: [section("sound")] },
  { name: "telefono", page: "settings", lightning: unsent, ...notifying, steps: [section("phone")] },
  { name: "fonti", page: "settings", feeds: FEED_ERRORS, steps: [section("feeds")] },
  { name: "informazioni", page: "settings", steps: [section("about")] },
  { name: "spegnimento", page: "settings", steps: [section("power")] },
  { name: "spegnimento-conferma", page: "settings", steps: [section("power"), tap("#power-ask")] },
  { name: "sola-lettura", page: "settings", state: { editable: false }, steps: [section("sound")] },
  { name: "tastiera-locator", page: "settings", steps: [tap("#qth-by-locator"), type("JN6"), tap("#keyboard-confirm")] },
  { name: "tastiera-nominativo", page: "settings", steps: [tap("#callsign"), type("IU0XYZ/P")] },
  { name: "ridotto-tastiera-nominativo", page: "settings", lightning: alarm, steps: [reduce, tap("#callsign")] },
  { name: "tastiera-numeri", page: "settings", steps: [tap("#qth-by-coordinates"), type("-0,")] },
  { name: "allarme", page: "map", lightning: alarm },
  { name: "allarme-vicinissimo", page: "map", lightning: { ...alarm, last_distance_km: 0.4 } },
  { name: "allarme-distanza-ignota", page: "map", lightning: { ...alarm, last_distance_km: null } },
  { name: "allarme-silenziato", page: "map", lightning: { ...alarm, silenced: true } },
  { name: "allarme-senza-suono", page: "map", lightning: { ...alarm, ...muted } },
  { name: "allarme-dati-assenti", page: "map", lightning: { ...alarm, ...down } },
  { name: "allarme-connessione-persa", page: "map", lightning: alarm, steps: [lose] },
  { name: "allarme-notte", page: "map", lightning: alarm, state: { night: true } },
  { name: "allarme-lan", page: "map", lightning: alarm, state: { editable: false } },
  { name: "allarme-prova", page: "map", lightning: drill },
  {
    name: "allarme-tutti-gli-avvisi",
    page: "map",
    lightning: { ...alarm, ...broken, ...unsent },
    ...notifying,
    steps: [tap("#alarm-silence"), lose],
  },
  { name: "ridotto", page: "map", lightning: alarm, steps: [reduce] },
  { name: "ridotto-silenziato", page: "map", lightning: { ...alarm, silenced: true }, steps: [reduce] },
  { name: "ridotto-distanza-ignota", page: "map", lightning: { ...alarm, last_distance_km: null }, steps: [reduce] },
  { name: "ridotto-senza-suono", page: "map", lightning: { ...alarm, ...muted, last_distance_km: 0.4 }, steps: [reduce] },
  { name: "ridotto-dati-assenti", page: "map", lightning: { ...alarm, ...down }, steps: [reduce] },
  { name: "ridotto-prova", page: "map", lightning: drill, steps: [reduce] },
  { name: "ridotto-connessione-persa", page: "map", lightning: alarm, steps: [reduce, lose] },
  {
    name: "ridotto-silenzia-non-riuscito",
    page: "map",
    lightning: { ...alarm, ...broken },
    steps: [reduce, tap("#alarm-silence"), lose],
  },
  { name: "ridotto-satelliti", page: "satellites", lightning: alarm, passes: { shift: -46 }, steps: [reduce] },
  { name: "ridotto-satelliti-scelta", page: "satellites", lightning: alarm, steps: [reduce, tap("#sat-choose")] },
  { name: "ridotto-avviso-passaggio", page: "map", lightning: alarm, passes: { shift: -38 }, steps: [reduce] },
  { name: "ridotto-radio", page: "radio", lightning: alarm, steps: [reduce] },
  { name: "ridotto-suono", page: "settings", lightning: { ...alarm, ...broken }, steps: [reduce, section("sound")] },
  { name: "ridotto-fonti", page: "settings", lightning: alarm, feeds: FEED_ERRORS, steps: [reduce, section("feeds")] },
  { name: "wifi", page: "settings", steps: [section("wifi"), wifiList] },
  { name: "wifi-password", page: "settings", steps: [section("wifi"), wifiList, password, type("abcdefgh".repeat(7))] },
  { name: "ridotto-wifi-password", page: "settings", lightning: alarm, steps: [reduce, section("wifi"), wifiList, password] },
  { name: "ridotto-wifi-simboli", page: "settings", lightning: alarm, steps: [reduce, section("wifi"), wifiList, password, `[...document.querySelectorAll("#keyboard-keys button")].at(-1).click()`] },
  { name: "ridotto-tastiera", page: "settings", lightning: alarm, steps: [reduce, tap("#qth-by-locator")] },
  { name: "radio", page: "radio", state: radioState() },
  { name: "radio-nominativo", page: "radio", settings: { callsign: "IU0XYZ" }, state: radioState() },
  { name: "radio-nominativo-lungo", page: "radio", settings: { callsign: "WW0WWW/WWWWW" }, state: radioState() },
  { name: "ridotto-radio-nominativo", page: "radio", lightning: alarm, settings: { callsign: "WW0WWW/WWWWW" }, state: radioState(STORM), steps: [reduce] },
  { name: "radio-solstizio-giugno", page: "radio", state: radioState({ at: "2026-06-21T12:00:00Z" }) },
  { name: "radio-solstizio-dicembre", page: "radio", state: radioState({ at: "2026-12-21T20:50:00Z" }), iss: { start: 150 } },
  { name: "radio-equinozio", page: "radio", state: radioState({ at: "2026-03-20T14:46:00Z" }) },
  { name: "radio-sera", page: "radio", state: radioState({ at: "2026-12-30T21:30:00Z" }), iss: { start: 10 } },
  { name: "radio-iss-al-bordo", page: "radio", state: radioState(), iss: { start: 162 } },
  { name: "radio-tempesta", page: "radio", state: radioState(STORM) },
  { name: "radio-senza-dati", page: "radio", state: radioState(MISSING), feeds: absentFeeds, iss: { missing: true } },
  { name: "radio-blackout-moderato", page: "radio", state: radioState({ sfi: 288, a_index: 400, k_index: 5.67, xray_class: "M5.0" }) },
  { name: "radio-dati-vecchi", page: "radio", state: radioState(STORM), feeds: oldFeeds, iss: { old: true } },
  { name: "radio-una-fonte-vecchia", page: "radio", state: radioState(), feeds: { xray: oldFeeds.xray } },
  { name: "radio-senza-posizione", page: "radio", settings: noPosition, state: { ...radioState(), locator: null, sun: null } },
  { name: "radio-lan", page: "radio", state: { ...radioState(), editable: false, locator: "JN61" } },
  { name: "radio-notte", page: "radio", state: { ...radioState(STORM), night: true } },
  { name: "radio-notte-vecchi", page: "radio", state: { ...radioState(), night: true }, feeds: oldFeeds },
  { name: "radio-avvisi", page: "radio", state: { ...radioState(STORM), clock_synced: false }, feeds: oldFeeds, passes: { shift: -39 }, steps: [lose] },
  { name: "ridotto-radio", page: "radio", lightning: alarm, state: radioState(STORM), steps: [reduce] },
  { name: "ridotto-radio-vecchi", page: "radio", lightning: { ...alarm, ...down }, state: radioState(STORM), feeds: oldFeeds, steps: [reduce] },
];

/** Stato completo di una schermata, a partire da quello vero del server. */
function screenState(real, { settings, lightning, feeds, state, quakes = QUAKES, radar = {} }) {
  const now = new Date().toISOString();
  const healthy = Object.keys(real.feeds).map((name) => [
    name,
    { updated_at: now, data_at: null, stale: false, error: null },
  ]);
  const feed = Object.fromEntries(healthy);
  if (!quakes.length) feed.ingv = feed.usgs = { updated_at: null, stale: true, error: null };
  for (const [name, changes] of Object.entries(feeds ?? {})) Object.assign(feed[name], changes);
  return {
    ...real,
    server_time: now,
    clock_synced: true,
    night: false,
    pressure: { hpa: 1021.2, change_hpa: -2.5, trend: "falling" },
    outlook: null,
    air: AIR,
    weather_alert: null,
    air_map: AIR_MAP,
    wind: WIND,
    editable: true,
    locator: "JN61mm",
    sun: { rise: new Date(2026, 11, 30, 7, 38).toISOString(), set: new Date(2026, 11, 30, 16, 48).toISOString() },
    quakes,
    feeds: feed,
    radar: { provider: radar && (radar.provider ?? "dpc"), latest: now, frames: radar ? 2 : 0, old: Boolean(radar?.old) },
    ...state,
    // Come il server: da un bollettino vecchio non si ricava una stima.
    ...(feed.wwv.stale && { bands: null }),
    settings: { ...real.settings, ...QTH, ...settings },
    lightning: {
      ...real.lightning,
      display: "clear",
      level: 0,
      source_ok: true,
      data_until: new Date(Date.now() - 4 * 60_000).toISOString(),
      strikes: lightning?.level ? STRIKES : [],
      ...lightning,
    },
  };
}

// Come SCALE in radar_dpc.py: un server appena avviato può usare RainViewer, che non ha scala.
const RAIN_SCALE = [
  [0.1, "#2ec4b6"], [1, "#8fe3d0"], [2, "#e6f7a8"], [5, "#ffe66d"],
  [10, "#ff9f1c"], [20, "#ff2e2e"], [50, "#da2366"], [100, "#b5179e"],
];

/** Risposta di /api/radar: una perturbazione disegnata e una zona senza dato attorno. */
function radarReply(real, { radar = {} }) {
  if (!radar) return { ...real, provider: null, frames: [] };
  const rain = [["8fe3d0", 90], ["ffe66d", 55], ["ff2e2e", 25]]
    .map(([color, r]) => `<ellipse cx="330" cy="330" rx="${r}" ry="${r * 0.6}" fill="%23${color}"/>`)
    .join("");
  const weak = `<ellipse cx="400" cy="400" rx="300" ry="200" fill="%232ec4b6"/>`;
  const image = `data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" width="800" height="800">${radar.weak ? weak : rain}</svg>`;
  if (radar.provider === "rainviewer") {
    // Tile disegnate qui: nessuna richiesta a RainViewer.
    const tile = (minutes) =>
      `data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"><ellipse cx="90" cy="120" rx="50" ry="30" fill="%2300a3e0"/></svg><!--${minutes}-->`;
    const tiles = [10, 0].map((minutes) => ({ time: minutesAgo(minutes), url: tile(minutes) }));
    return { ...real, provider: "rainviewer", old: Boolean(radar.old), frames: tiles, scale: [] };
  }
  const frames = [10, 5].map((minutes) => ({
    time: minutesAgo(minutes),
    url: `${image}<!--${minutes}-->`,
    bounds: radar.weak ? [44, 6, 48, 14] : [38, 9, 46, 17],
  }));
  return { ...real, provider: "dpc", old: Boolean(radar.old), frames, scale: RAIN_SCALE };
}

/** Risposta di /api/passes, con tracce verosimili. */
function passesReply({ passes = {} }) {
  const { status = "ready", shift = 0, first = 0, only = PASSES.length, old, missing, silent } = passes;
  const chosen = PASSES.slice(first).slice(0, only);
  const now = Date.now();
  const view = ([norad_id, start, minutes, top, from, to]) => {
    const rise = now + (start + shift) * 60_000;
    const turn = ((to - from + 540) % 360) - 180;
    const track = Array.from({ length: minutes * 6 + 1 }, (_, i) => {
      const part = i / (minutes * 6);
      return [rise + i * 10_000, (from + turn * part + 360) % 360, top * Math.sin(Math.PI * part), -7 * Math.cos(Math.PI * part)];
    });
    const at = (part) => new Date(rise + part * minutes * 60_000).toISOString();
    return {
      norad_id,
      name: SATELLITE_NAMES[norad_id],
      rise: at(0),
      culmination: at(0.5),
      set: at(1),
      max_elevation: top,
      rise_azimuth: from,
      set_azimuth: to,
      track,
    };
  };
  const satellites = Object.entries(SATELLITE_NAMES).map(([id, name], i) => ({
    norad_id: Number(id),
    name,
    available: true,
    elements_old: Boolean(old) && i > 1,
    transmitters: silent ? [] : TRANSMITTERS,
  }));
  if (missing) {
    satellites.push({ norad_id: 99_999, name: "NORAD 99999", available: false, elements_old: false, transmitters: [] });
  }
  return { status, elements_old: Boolean(old), satellites, passes: chosen.map(view) };
}

/** Risposta di /api/iss: un'orbita circolare dal punto `start` dell'equatore. */
function issReply({ iss = {}, state }) {
  const { start = -60, old, missing } = iss;
  const from = Date.parse(state?.server_time ?? new Date()) - 5 * 60_000;
  const track = Array.from({ length: 107 }, (_, i) => {
    const turn = (2 * Math.PI * i) / 93;
    const along = Math.atan2(Math.sin(turn) * Math.cos(0.9006), Math.cos(turn));
    const lon = start + (along * 180) / Math.PI - i / 4;
    return {
      time: new Date(from + i * 60_000).toISOString(),
      lat: (Math.asin(Math.sin(turn) * Math.sin(0.9006)) * 180) / Math.PI,
      lon: ((((lon + 180) % 360) + 360) % 360) - 180,
    };
  });
  return { track: missing ? [] : track, elements_old: Boolean(old) };
}

// --- Nella pagina ---

/** Da eseguire prima della pagina: sostituisce collegamento, comandi e orologio. */
function installFakes(state, radar, passes, group, iss, planes) {
  let skipped = 0;
  let sent = false;
  const clock = performance.now.bind(performance);
  performance.now = () => clock() + skipped;
  window.layoutCheck = {
    skip(ms) {
      skipped += ms;
    },
  };
  window.WebSocket = class {
    static CLOSED = 3;
    readyState = 1;
    constructor() {
      // Un solo messaggio: il collegamento successivo resta muto, come se fosse perso.
      if (!sent) setTimeout(() => this.onmessage?.({ data: JSON.stringify(state) }), 50);
      sent = true;
    }
    close() {}
  };
  const files = window.fetch.bind(window);
  const reply = (body, status = 200) => new Response(JSON.stringify(body), { status });
  window.fetch = async (path, options) => {
    if (path === "/api/radar") return reply(radar);
    if (path === "/api/passes") return reply(passes);
    if (path === "/api/iss") return reply(iss);
    if (path === "/api/aircraft") return reply(planes);
    if (path === "/api/satellites") return reply({ satellites: group });
    if (path === "/api/settings") {
      Object.assign(state.settings, JSON.parse(options.body));
      return reply(state.settings);
    }
    if (String(path).startsWith("/api/")) throw new TypeError("server irraggiungibile");
    return files(path, options);
  };
}

/** Da eseguire nella pagina: riquadri di bersagli e testi, e testi troppo piccoli. */
function collectBoxes(minFont) {
  const ids = new Map();
  const id = (element) => {
    if (!ids.has(element)) ids.set(element, ids.size + 1);
    return ids.get(element);
  };
  const plain = ({ x, y, width, height }) => ({ x, y, width, height });
  const ancestors = (element) => {
    const list = [];
    for (let e = element.parentElement; e; e = e.parentElement) list.push(e);
    return list;
  };
  const scrolls = (e) => /auto|scroll|hidden/.test(getComputedStyle(e).overflowY) && e !== document.body;
  const layerOf = (e) => {
    const holder = e.closest("#alarm, dialog, #air-box, #warning-box, #forecast, #quake-list");
    return holder ? Number(getComputedStyle(holder).zIndex) : 0;
  };
  // Un testo può stare in più contenitori che tagliano: conta la parte visibile in tutti.
  const visiblePart = (elements) =>
    elements.filter(scrolls).map((e) => plain(e.getBoundingClientRect())).reduce((a, b) => {
      if (!a) return b;
      const x = Math.max(a.x, b.x);
      const y = Math.max(a.y, b.y);
      return {
        x,
        y,
        width: Math.max(0, Math.min(a.x + a.width, b.x + b.width) - x),
        height: Math.max(0, Math.min(a.y + a.height, b.y + b.height) - y),
      };
    }, null);
  const describe = (element, rect, changes) => {
    const parents = ancestors(element);
    const clip = visiblePart(parents);
    return {
      id: id(element),
      name: element.getAttribute("aria-label") || element.textContent.trim().slice(0, 40) || element.id,
      ...plain(rect),
      layer: layerOf(element),
      parents: parents.map(id),
      clip,
      avoid: [],
      cover: false,
      ...changes,
    };
  };

  const boxes = [];
  const problems = [];
  for (const element of document.querySelectorAll("button, a[href], input, select")) {
    boxes.push(
      describe(element, element.getBoundingClientRect(), { role: "target", avoid: ["target", "text"] }),
    );
  }
  for (const element of document.querySelectorAll("#alarm, dialog, #air-box, #warning-box, #forecast, #quake-list")) {
    boxes.push(
      describe(element, element.getBoundingClientRect(), { role: "cover", name: element.id, cover: true }),
    );
  }
  for (const element of document.querySelectorAll(".legend, .pick-bar")) {
    boxes.push(
      describe(element, element.getBoundingClientRect(), { role: "panel", name: element.className }),
    );
  }

  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const element = walker.currentNode.parentElement;
    if (!walker.currentNode.data.trim() || !element.checkVisibility()) continue;
    if (element.closest("script")) continue;
    const text = walker.currentNode.data.trim().slice(0, 40);
    if (parseFloat(getComputedStyle(element).fontSize) < minFont) {
      problems.push(`«${text}» è scritto troppo piccolo`);
    }
    // Le scritte della mappa possono uscire dal bordo: si controllano a parte.
    if (element.closest("#map")) continue;
    const range = document.createRange();
    range.selectNodeContents(walker.currentNode);
    const button = element.closest("button");
    const box = describe(element, range.getBoundingClientRect(), { role: "text", name: text });
    box.parents.push(id(element));
    box.clip = visiblePart([element, ...ancestors(element)]);
    // Un testo può dividere l'elemento con altri: gli serve un nome proprio.
    boxes.push({ ...box, id: `testo ${boxes.length}`, within: button && id(button) });
  }

  // Con la fascia dell'allarme ridotto lo spazio cala e le impostazioni possono scorrere.
  if (!document.body.classList.contains("alarm-reduced")) {
    for (const element of document.querySelectorAll(".panel, .tabs")) {
      if (element.scrollHeight > element.clientHeight + 1) {
        problems.push(`«${element.getAttribute("aria-label")}» non ci sta senza scorrere`);
      }
    }
  }
  if (document.querySelector(".leaflet-zoom-anim")) problems.push("la mappa è ancora in movimento");

  const rings = [...document.querySelectorAll(".ring-label span")];
  const cities = [...document.querySelectorAll(".city-name")];
  for (const element of cities) {
    boxes.push(describe(element, element.getBoundingClientRect(), { role: "city", clip: plain(document.getElementById("map").getBoundingClientRect()) }));
  }
  for (const element of rings) {
    boxes.push(
      describe(element, element.getBoundingClientRect(), { role: "ring", avoid: ["city", "panel"] }),
    );
  }
  const mark = document.querySelector(".qth-mark");
  if (mark?.checkVisibility() && rings.length) {
    // I cerchi sono disegnati sul canvas: il raggio si ricava dalla scritta più lontana.
    const { x, y, width, height } = mark.getBoundingClientRect();
    const center = { x: x + width / 2, y: y + height / 2 };
    const radius = Math.max(
      ...rings.map((e) => {
        const rect = e.getBoundingClientRect();
        return Math.min(Math.abs(rect.top - center.y), Math.abs(rect.bottom - center.y));
      }),
    );
    const area = { x: center.x - radius, y: center.y - radius, width: 2 * radius, height: 2 * radius };
    // I riquadri aperti a richiesta non devono coprire la stazione né i cerchi.
    for (const element of document.querySelectorAll("#forecast, #quake-list")) {
      const box = element.getBoundingClientRect();
      const apart = box.x >= area.x + area.width || area.x >= box.x + box.width
        || box.y >= area.y + area.height || area.y >= box.y + box.height;
      if (box.width && !apart) problems.push(`«${element.id}» copre i cerchi attorno al QTH`);
    }
    boxes.push(describe(mark, area, { role: "rings", name: "cerchi attorno al QTH", avoid: ["panel"] }));
  }
  return { boxes, problems };
}

// --- Chromium ---

/** Avvia Chromium senza finestra; `openTab` apre una scheda e il suo protocollo di controllo. */
async function openBrowser(host) {
  const profile = await mkdtemp(join(tmpdir(), "check-layout-"));
  const browser = spawn(
    CHROMIUM,
    [
      "--headless=new",
      "--no-first-run",
      "--mute-audio",
      "--hide-scrollbars",
      "--disable-gpu",
      "--disable-background-networking",
      // Le schede in secondo piano devono disegnare e animare come quella davanti.
      "--disable-background-timer-throttling",
      "--disable-backgrounding-occluded-windows",
      "--disable-renderer-backgrounding",
      `--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE ${host}`,
      "--remote-debugging-port=0",
      `--user-data-dir=${profile}`,
      "about:blank",
    ],
    { stdio: "ignore" },
  );
  const exited = new Promise((resolve) => browser.once("close", resolve));
  const stop = async () => {
    browser.kill();
    await exited;
    await rm(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
  };
  try {
    let failure = null;
    browser.once("error", (error) => (failure = error));
    let port = null;
    for (let i = 0; i < 150 && !port; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 100));
      if (failure) throw failure;
      const file = await readFile(join(profile, "DevToolsActivePort"), "utf8").catch(() => "");
      port = file.split("\n")[0];
    }
    if (!port) throw new Error("Chromium non risponde");
    const openTab = async () => {
      const reply = await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: "PUT" });
      const socket = new WebSocket((await reply.json()).webSocketDebuggerUrl);
      await new Promise((resolve, reject) => {
        socket.onopen = resolve;
        socket.onerror = () => reject(new Error("Collegamento a Chromium non riuscito"));
      });
      return createClient(socket);
    };
    return { openTab, stop };
  } catch (error) {
    await stop();
    throw error;
  }
}

function createClient(socket) {
  const waiting = new Map();
  const listeners = new Set();
  let last = 0;
  socket.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    if (message.id) {
      const { resolve, reject } = waiting.get(message.id);
      waiting.delete(message.id);
      if (message.error) reject(new Error(message.error.message));
      else resolve(message.result);
    } else {
      for (const listener of listeners) listener(message);
    }
  };
  const send = (method, params = {}) =>
    new Promise((resolve, reject) => {
      last += 1;
      waiting.set(last, { resolve, reject });
      socket.send(JSON.stringify({ id: last, method, params }));
    });
  const evaluate = async (expression) => {
    const { result, exceptionDetails } = await send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description ?? expression);
    return result.value;
  };
  return { send, evaluate, onEvent: (listener) => listeners.add(listener) };
}

/** Aspetta la fine dello zoom animato: a metà le scritte della mappa sono altrove. */
const MAP_STILL = `(async () => {
  for (let i = 0; i < 60 && document.querySelector(".leaflet-zoom-anim"); i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
})()`;

/** Aspetta, al più 5 secondi, il rilievo della mappa visibile; restituisce i riquadri mancanti. */
const RELIEF_MISSING = `(async () => {
  const missing = () => [...document.querySelectorAll(".leaflet-relief-pane img")]
    .filter((tile) => tile.checkVisibility() && !(tile.complete && tile.naturalWidth)).length;
  for (let i = 0; i < 100 && missing(); i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  // La dissolvenza di Leaflet dura 200 ms.
  await new Promise((resolve) => setTimeout(resolve, 250));
  return missing();
})()`;

/** Aspetta, al più 5 secondi, che il radar della mappa visibile finisca di caricarsi. */
const RADAR_READY = `(async () => {
  const name = document.getElementById("radar-name");
  for (let i = 0; i < 100 && name.checkVisibility() && name.textContent === "RADAR IN CARICAMENTO"; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
})()`;

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** Apre una schermata, la fotografa e rende i suoi difetti. */
async function checkScreen({ send, evaluate }, screen, { url, folder, state, radar }) {
  const fakes = [
    screenState(state, screen),
    radarReply(radar, screen),
    passesReply(screen),
    GROUP,
    issReply(screen),
    screen.planes ?? PLANES,
  ].map((value) => JSON.stringify(value));
  const { identifier } = await send("Page.addScriptToEvaluateOnNewDocument", {
    source: `(${installFakes})(${fakes.join(", ")})`,
  });
  await send("Page.navigate", { url });
  await send("Page.removeScriptToEvaluateOnNewDocument", { identifier });
  for (let i = 0; i < 100; i += 1) {
    // Pronta quando lo stato è arrivato e le città sono sulla mappa (se non è guasta).
    if (await evaluate(`Boolean(window.layoutCheck && document.querySelector(".city, #page-map[hidden], #page-map.broken")
      && document.querySelector("#link.ok"))`).catch(() => false)) break;
    if (i === 99) return ["la pagina non si è aperta"];
    await pause(50);
  }
  await evaluate(`layoutCheck.skip(1000); ${tap(`[data-page="${screen.page}"]`)}`);
  for (const step of screen.steps ?? []) {
    await evaluate(`{ ${step} } layoutCheck.skip(1000)`);
    await pause(100);
  }
  // Un giro del controllo periodico, il salvataggio e il ridisegno della mappa.
  await pause(1200);
  await evaluate(MAP_STILL);
  await evaluate(RADAR_READY);
  const missing = await evaluate(RELIEF_MISSING);
  const { boxes, problems } = await evaluate(`(${collectBoxes})(${MIN_FONT})`);
  const { data } = await send("Page.captureScreenshot", { format: "png" });
  await writeFile(join(folder, `${screen.name}.png`), Buffer.from(data, "base64"));
  if (missing) problems.push(`rilievo: ${missing} riquadri non caricati`);
  return [...problems, ...layoutProblems(boxes)];
}

async function main([url, folder, ...only]) {
  if (!folder) {
    console.error("Uso: node tools/check_layout.mjs URL CARTELLA [SCHERMATA...]");
    return 2;
  }
  const screens = SCREENS.filter(({ name }) => !only.length || only.includes(name));
  await mkdir(folder, { recursive: true });
  const [state, radar] = await Promise.all(
    ["/api/state", "/api/radar"].map(async (path) => (await fetch(new URL(path, url))).json()),
  );
  const browser = await openBrowser(new URL(url).hostname);
  const queue = [...screens];
  let failed = 0;
  /** Una scheda prende una schermata dopo l'altra. */
  async function work() {
    const tab = await browser.openTab();
    const errors = [];
    tab.onEvent(({ method, params }) => {
      if (method === "Runtime.exceptionThrown") {
        errors.push(`errore nella pagina: ${params.exceptionDetails.exception?.description}`);
      }
    });
    await tab.send("Page.enable");
    await tab.send("Runtime.enable");
    await tab.send("Emulation.setFocusEmulationEnabled", { enabled: true });
    await tab.send("Emulation.setDeviceMetricsOverride", {
      ...SCREEN,
      deviceScaleFactor: 1,
      mobile: false,
    });
    for (let screen = queue.shift(); screen; screen = queue.shift()) {
      const found = await checkScreen(tab, screen, { url, folder, state, radar });
      const problems = [...new Set([...found, ...errors.splice(0)])];
      if (problems.length) failed += 1;
      console.log(`${problems.length ? "FAIL" : "ok  "} ${screen.name}`);
      for (const problem of problems) console.log(`       ${problem}`);
    }
  }
  try {
    await Promise.all(Array.from({ length: TABS }, work));
  } finally {
    await browser.stop();
  }
  console.log(`${screens.length - failed} schermate a posto su ${screens.length}`);
  return failed ? 1 : 0;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  process.exitCode = await main(process.argv.slice(2));
}
