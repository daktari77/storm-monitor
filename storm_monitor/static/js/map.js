// Pagina Mappa: posizione, cerchi delle soglie, radar, fulmini, terremoti e scelta di un punto.

import { createAirMap } from "./airmap.js";
import { addBasemap, themeColor } from "./basemap.js";
import { ageText, localTime, quakeDataStatus } from "./format.js";
import { latLonToLocator } from "./locator.js";
import { createQuakeList } from "./quakes.js";
import { createRadar } from "./radar.js";
import { createWind } from "./wind.js";

const VIEW_RADIUS_KM = 150;
const KM_PER_DEGREE = 111.2;
const MIN_LABELED_RADIUS_PX = 20;
const DEFAULT_VIEW = { center: [42.3, 12.5], zoom: 5 };
// Misure in pixel delle scritte dei cerchi e del simbolo della posizione.
const RING_LABEL = [70, 22];
const MARK = [40, 40];
const HOUR_MS = 3_600_000;
// Età massima in ore di ogni fascia; il riempimento cala insieme al colore.
const QUAKE_AGES = [
  { hours: 1, color: "--quake-0", fillOpacity: 0.85 },
  { hours: 6, color: "--quake-1", fillOpacity: 0.4 },
  { hours: Infinity, color: "--quake-2", fillOpacity: 0 },
];

// Età massima in minuti; come per i terremoti, l'età si legge anche dal riempimento.
const STRIKE_AGES = [
  { minutes: 10, color: "--strike-0", fillOpacity: 1 },
  { minutes: 20, color: "--strike-1", fillOpacity: 0.5 },
  { minutes: Infinity, color: "--strike-2", fillOpacity: 0 },
];
const BOLT = [[3, -12], [-8, 3], [-1, 3], [-3, 12], [8, -3], [1, -3]];

const byId = (id) => document.getElementById(id);

const quakeRadius = (magnitude) => Math.min(7 + (magnitude - 2) * 5, 40);
const quakeAge = (ms) => QUAKE_AGES.find(({ hours }) => ms < hours * HOUR_MS);

export const strikeAge = (seconds) =>
  STRIKE_AGES.findIndex(({ minutes }) => seconds < minutes * 60);

/** Riga della legenda: una mappa senza fulmini non deve sembrare tranquilla per errore. */
export function strikeStatusText({ source_ok, strikes, strikes_cut: cut }, visible) {
  if (!visible) return "FULMINI NASCOSTI";
  if (source_ok) return cut ? `Fulmini: solo ${strikes.length}, prima i vicini` : "Fulmini";
  if (!strikes.length) return "FULMINI: DATI ASSENTI";
  return `FULMINI: DATI INTERROTTI${cut ? `, SOLO ${strikes.length}` : ""}`;
}

const formatNumber = (value) => value.toLocaleString("it-IT", { maximumFractionDigits: 1 });

function quakeDetails(quake, age) {
  const box = document.createElement("div");
  const depth = quake.depth_km === null ? "" : `, profondità ${formatNumber(quake.depth_km)} km`;
  for (const text of [
    `M ${formatNumber(quake.magnitude)}, ${ageText(age)}`,
    quake.place,
    `Ore ${localTime(quake.time)}${depth}`,
  ]) {
    const line = document.createElement("p");
    line.textContent = text;
    box.append(line);
  }
  return box;
}

function quakeStatusText({ kind, updatedAt }) {
  if (kind === "missing") return "TERREMOTI: DATI ASSENTI";
  const time = localTime(updatedAt);
  if (kind === "stale") return `TERREMOTI: DATI VECCHI, ${time}`;
  if (kind === "partial") return `TERREMOTI: DATI PARZIALI, ${time}`;
  return `Terremoti ${time}`;
}

function targetIcon() {
  return L.divIcon({
    className: "qth-mark",
    html: '<svg class="icon"><use href="#i-target"/></svg>',
    iconSize: MARK,
  });
}

export function createMapPage() {
  const map = L.map("map", {
    preferCanvas: true,
    zoomControl: false,
    attributionControl: false,
    minZoom: 2,
    maxZoom: 11,
    // Mezzi livelli: i 150 km attorno al QTH riempiono meglio lo schermo.
    zoomSnap: 0.5,
    maxBounds: [[-85, -200], [85, 200]],
    ...DEFAULT_VIEW,
  });
  // Zone che i nomi delle città lasciano libere: punto, misure e ancoraggio.
  let reserved = [];
  const basemap = addBasemap(map, () =>
    reserved.map(({ point, size: [width, height], anchor }) => {
      const { x, y } = map.latLngToContainerPoint(point);
      return { x: x - anchor[0], y: y - anchor[1], width, height };
    }),
  );
  const position = L.layerGroup().addTo(map);
  map.createPane("quakes").style.zIndex = 420;
  // La tolleranza allarga la zona sensibile dei cerchi piccoli.
  const quakeRenderer = L.canvas({ pane: "quakes", tolerance: 14 });
  const quakeLayer = L.layerGroup().addTo(map);

  map.createPane("strikes").style.zIndex = 430;
  const strikeRenderer = L.canvas({ pane: "strikes" });
  const strikeLayer = L.layerGroup().addTo(map);
  // Un fulmine disegnato sul canvas: 500 icone nella pagina peserebbero troppo.
  const StrikeMarker = L.CircleMarker.extend({
    _updatePath() {
      const context = this._renderer._ctx;
      if (!this._renderer._drawing || this._empty()) return;
      context.beginPath();
      for (const [x, y] of BOLT) context.lineTo(this._point.x + x, this._point.y + y);
      context.closePath();
      // Il contorno scuro stacca il simbolo dai colori del radar.
      context.lineWidth = 5;
      context.strokeStyle = this.options.outline;
      context.stroke();
      this._renderer._fillStroke(context, this);
    },
  });

  let qth = null;
  let thresholds = null;
  let night = null;
  let drawnPosition = "";
  let drawnQuakes = "";
  const quakeMarkers = new Map();
  let drawnStrikes = "";
  let lightning = null;
  let pick = null;
  let clockOffset = 0;
  let centered = false;
  // Chi guarda dalla LAN può avere un'ora diversa da quella del monitor.
  const serverNow = () => Date.now() + clockOffset;
  const airMap = createAirMap(map);
  const wind = createWind(map);
  // Pioggia e aria si escludono: due strati colorati insieme non si leggono.
  const radar = createRadar(map, { onToggle: (on) => on && airMap.setOn(false) });

  function showAirMap(on) {
    airMap.setOn(on);
    radar.setOn(!on);
  }

  function recenter() {
    // A pagina nascosta la mappa non ha dimensioni: si centra appena ricompare.
    centered = map.getSize().y > 0;
    if (!centered) return;
    if (!qth) {
      map.setView(DEFAULT_VIEW.center, DEFAULT_VIEW.zoom);
      return;
    }
    const bounds = L.latLng(qth).toBounds(VIEW_RADIUS_KM * 2000);
    // Un'area leggermente più stretta evita di scendere di un livello per pochi pixel.
    map.setView(qth, map.getBoundsZoom(bounds.pad(-0.1)));
  }

  function drawPosition() {
    position.clearLayers();
    reserved = [];
    if (qth) drawRings();
    basemap.relabel();
  }

  function drawRings() {
    const { attention_km, alarm_km } = thresholds;
    // Le scritte stanno fuori dai cerchi, una sotto e una sopra, per non toccarsi.
    const rings = [
      { km: attention_km, dashArray: "3 6", side: -1, iconAnchor: [35, -2] },
      { km: alarm_km, dashArray: null, side: 1, iconAnchor: [35, 24] },
    ];
    const center = map.project(qth);
    for (const { km, dashArray, side, iconAnchor } of rings) {
      // Linea sottile e velata, per non coprire la mappa; l'alone scuro la stacca dalla pioggia.
      for (const line of [
        { color: themeColor("--shadow"), weight: 4, opacity: 0.25 },
        { color: themeColor("--ring"), weight: 1.5, opacity: 0.7, dashArray },
      ]) {
        L.circle(qth, { radius: km * 1000, fill: false, interactive: false, ...line }).addTo(position);
      }
      const edge = [qth[0] + (side * km) / KM_PER_DEGREE, qth[1]];
      if (Math.abs(map.project(edge).y - center.y) < MIN_LABELED_RADIUS_PX) continue;
      const label = document.createElement("span");
      label.textContent = `${km} km`;
      const icon = L.divIcon({ className: "ring-label", html: label, iconSize: RING_LABEL, iconAnchor });
      L.marker(edge, { icon, interactive: false, keyboard: false }).addTo(position);
      reserved.push({ point: edge, size: RING_LABEL, anchor: iconAnchor });
    }
    reserved.push({ point: qth, size: MARK, anchor: [MARK[0] / 2, MARK[1] / 2] });
    L.marker(qth, { icon: targetIcon(), interactive: false, keyboard: false }).addTo(position);
  }

  function drawQuakes(quakes, now) {
    quakeLayer.clearLayers();
    quakeMarkers.clear();
    // Prima i più vecchi, così i recenti restano sopra.
    for (const quake of quakes.toReversed()) {
      const { color, fillOpacity } = quakeAge(now - Date.parse(quake.time));
      const marker = L.circleMarker([quake.lat, quake.lon], {
        renderer: quakeRenderer,
        radius: quakeRadius(quake.magnitude),
        color: themeColor(color),
        weight: 2.5,
        fillOpacity,
      })
        .bindPopup(() => quakeDetails(quake, serverNow() - Date.parse(quake.time)), {
          closeButton: false,
          maxWidth: 520,
        })
        .addTo(quakeLayer);
      quakeMarkers.set(quake.id, marker);
    }
  }

  /** Dall'elenco: porta al centro il terremoto e ne apre il riquadro. */
  function showQuake({ id, lat, lon }) {
    byId("layer-quakes").setAttribute("aria-pressed", "true");
    showQuakes();
    map.setView([lat, lon], map.getZoom());
    quakeMarkers.get(id)?.openPopup();
  }
  const quakeList = createQuakeList(showQuake);

  function drawStrikes(strikes) {
    strikeLayer.clearLayers();
    const outline = themeColor("--shadow");
    // Prima i più vecchi, così i recenti restano sopra.
    for (const { lat, lon, age } of strikes.toReversed()) {
      const { color, fillOpacity } = STRIKE_AGES[strikeAge(age)];
      new StrikeMarker([lat, lon], {
        renderer: strikeRenderer,
        radius: 13,
        color: themeColor(color),
        outline,
        weight: 2,
        fillOpacity,
        interactive: false,
      }).addTo(strikeLayer);
    }
  }

  function showStrikes() {
    const button = byId("layer-lightning");
    const wanted = button.getAttribute("aria-pressed") === "true";
    if (wanted) strikeLayer.addTo(map);
    else strikeLayer.remove();
    byId("strike-status").textContent = strikeStatusText(lightning, wanted);
  }

  function update(state) {
    const { settings } = state;
    const now = Date.parse(state.server_time);
    clockOffset = now - Date.now();
    const themeChanged = night !== state.night;
    night = state.night;
    if (themeChanged) basemap.restyle();

    const next = settings.qth_lat === null ? null : [settings.qth_lat, settings.qth_lon];
    const moved = String(next) !== String(qth);
    qth = next;
    // Prima delle soglie: centrare la mappa ridisegna subito i cerchi.
    thresholds = settings;
    if (moved) recenter();
    const positionKey = JSON.stringify([qth, settings.attention_km, settings.alarm_km]);
    if (themeChanged || positionKey !== drawnPosition) drawPosition();
    drawnPosition = positionKey;

    // Si ridisegna solo se cambia qualcosa, per non chiudere il riquadro aperto.
    const quakesKey = JSON.stringify(
      state.quakes.map((q) => [q, quakeAge(now - Date.parse(q.time)).hours]),
    );
    if (themeChanged || quakesKey !== drawnQuakes) drawQuakes(state.quakes, now);
    drawnQuakes = quakesKey;

    lightning = state.lightning;
    const { strikes } = lightning;
    const strikesKey = strikes.map((s) => `${s.lat},${s.lon},${strikeAge(s.age)}`).join(" ");
    if (themeChanged || strikesKey !== drawnStrikes) drawStrikes(strikes);
    drawnStrikes = strikesKey;
    showStrikes();

    const quakeData = quakeDataStatus(state.feeds);
    byId("quake-status").textContent = quakeStatusText(quakeData);
    quakeList.update({
      quakes: state.quakes,
      settings: { quake_min: settings.quake_min, quake_km: settings.quake_km },
      missing: quakeData.kind === "missing",
      now,
    });
    // Con i fulmini vicini serve la pioggia: il livello dell'aria si chiude e non si apre.
    const danger = ["attention", "alarm"].includes(lightning.display);
    byId("layer-air").hidden = danger;
    if (danger && airMap.isOn()) showAirMap(false);
    airMap.update(state.air_map);
    wind.update(state.wind ?? null, night);
    radar.update(state);
  }

  function showQuakes() {
    // Durante la scelta di un punto i terremoti intercetterebbero i tocchi.
    const wanted = byId("layer-quakes").getAttribute("aria-pressed") === "true";
    if (wanted && !pick) quakeLayer.addTo(map);
    else quakeLayer.remove();
  }

  function finishPick(result) {
    if (!pick) return;
    const { resolve, marker } = pick;
    pick = null;
    marker?.remove();
    byId("pick-bar").hidden = true;
    byId("map-legend").hidden = false;
    showQuakes();
    resolve(result);
  }

  /** Fa scegliere un punto: vale {lat, lon}, null se si annulla, undefined se si esce. */
  function pickPoint() {
    byId("pick-text").textContent = "Tocca la tua posizione";
    byId("pick-confirm").disabled = true;
    byId("pick-bar").hidden = false;
    byId("map-legend").hidden = true;
    return new Promise((resolve) => {
      pick = { resolve, marker: null, point: null };
      showQuakes();
    });
  }

  map.on("click", ({ latlng }) => {
    if (!pick) return;
    const { lat, lng: lon } = latlng.wrap();
    pick.point = { lat: Number(lat.toFixed(4)), lon: Number(lon.toFixed(4)) };
    pick.marker ??= L.marker(latlng, { icon: targetIcon(), interactive: false }).addTo(map);
    pick.marker.setLatLng(latlng);
    byId("pick-text").textContent = latLonToLocator(pick.point.lat, pick.point.lon);
    byId("pick-confirm").disabled = false;
  });
  byId("pick-cancel").addEventListener("click", () => finishPick(null));
  byId("pick-confirm").addEventListener("click", () => finishPick(pick.point));

  map.on("zoomend", drawPosition);
  byId("zoom-in").addEventListener("click", () => map.zoomIn());
  byId("zoom-out").addEventListener("click", () => map.zoomOut());
  byId("recenter").addEventListener("click", recenter);
  byId("layer-quakes").addEventListener("click", ({ currentTarget }) => {
    const visible = currentTarget.getAttribute("aria-pressed") !== "true";
    currentTarget.setAttribute("aria-pressed", String(visible));
    showQuakes();
  });

  byId("layer-lightning").addEventListener("click", ({ currentTarget }) => {
    if (!lightning) return;
    const visible = currentTarget.getAttribute("aria-pressed") !== "true";
    currentTarget.setAttribute("aria-pressed", String(visible));
    showStrikes();
  });

  byId("layer-air").addEventListener("click", () => showAirMap(!airMap.isOn()));

  /** Rimette la vista di partenza: QTH al centro, la pioggia e gli altri livelli accesi. */
  function reset() {
    if (pick) return;
    quakeList.close();
    recenter();
    showAirMap(false);
    for (const id of ["layer-quakes", "layer-lightning"]) {
      byId(id).setAttribute("aria-pressed", "true");
    }
    showQuakes();
    if (lightning) showStrikes();
  }

  // Copre anche il ritorno alla pagina e la comparsa degli avvisi in alto.
  new ResizeObserver(() => {
    map.invalidateSize();
    if (!centered) recenter();
  }).observe(byId("map"));

  return {
    show: () => radar.setShown(true),
    update,
    hide() {
      radar.setShown(false);
      quakeList.close();
      finishPick(undefined);
    },
    pickPoint,
    reset,
  };
}
