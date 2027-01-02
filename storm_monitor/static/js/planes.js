// Pagina Aerei: voli attorno alla posizione, chiesti solo mentre la pagina è aperta.

import { compassPoint } from "./alarm.js";
import { addBasemap, themeColor } from "./basemap.js";
import { localTime } from "./format.js";

const POLL_MS = 10_000;
const MOVE_MS = 1000;
// Oltre questa età la posizione stimata non è più credibile: l'aereo resta fermo.
const MAX_GUESS_S = 60;
const KM_PER_DEGREE = 111.2;
const VIEW_RADIUS_KM = 100;
const DEFAULT_VIEW = { center: [42.3, 12.5], zoom: 6 };
// Sotto questa variazione, in m/s, il volo è livellato.
const LEVEL_MS = 1.5;
// Sagoma di un aereo che vola verso nord, in pixel dal centro.
const PLANE = [
  [0, -13], [2, -9], [2, -4], [13, 4], [13, 7], [2, 3], [2, 9], [5, 12], [5, 14],
  [0, 12], [-5, 14], [-5, 12], [-2, 9], [-2, 3], [-13, 7], [-13, 4], [-2, -4], [-2, -9],
];

const byId = (id) => document.getElementById(id);
const whole = (value) => Math.round(value).toLocaleString("it-IT", { useGrouping: "always" });

export const planeName = ({ flight, registration, hex }) => flight ?? registration ?? hex.toUpperCase();

export function climbText(climb) {
  if (climb === null) return "n.d.";
  if (Math.abs(climb) < LEVEL_MS) return "in quota";
  return `${climb > 0 ? "sale" : "scende"}, ${whole(Math.abs(climb))} m/s`;
}

/** Punti della sagoma ruotata di `track` gradi in senso orario. */
export function planeShape(track) {
  const angle = ((track ?? 0) * Math.PI) / 180;
  const [sin, cos] = [Math.sin(angle), Math.cos(angle)];
  return PLANE.map(([x, y]) => [x * cos - y * sin, x * sin + y * cos]);
}

/** Posizione stimata dopo `seconds`, a rotta e velocità costanti. */
export function movedPlane({ lat, lon, track, speed_kmh }, seconds) {
  if (track === null || speed_kmh === null) return [lat, lon];
  const km = (speed_kmh * Math.min(Math.max(seconds, 0), MAX_GUESS_S)) / 3600;
  const angle = (track * Math.PI) / 180;
  const perLon = KM_PER_DEGREE * Math.max(Math.cos((lat * Math.PI) / 180), 0.01);
  return [lat + (km * Math.cos(angle)) / KM_PER_DEGREE, lon + (km * Math.sin(angle)) / perLon];
}

/** L'aereo toccato, finché si vede; altrimenti il più vicino. */
export function shownPlane(planes, chosen) {
  const followed = planes.find(({ hex }) => hex === chosen);
  if (followed) return followed;
  return planes.reduce((near, p) => (near && near.distance_km <= p.distance_km ? near : p), null);
}

export function planesStatus({ status, updated_at, aircraft }) {
  if (status === "no_qth") return "POSIZIONE NON IMPOSTATA";
  if (status !== "ready") return "AEREI: DATI ASSENTI";
  const count = aircraft.length === 1 ? "1 aereo" : `${aircraft.length} aerei`;
  return `${count}, dati delle ${localTime(updated_at)}`;
}

async function requestPlanes() {
  const response = await fetch("/api/aircraft", { signal: AbortSignal.timeout(20_000) });
  if (!response.ok) throw new Error(`aerei: ${response.status}`);
  return response.json();
}

export function createPlanesPage() {
  // La mappa nasce alla prima apertura: all'avvio peserebbe senza servire.
  let view = null;
  let qth = null;
  let night = null;
  let chosen = null;
  let reply = null;
  let open = false;
  let timer = null;
  let mover = null;
  let turn = 0;
  // Quando è arrivata la risposta, e i simboli disegnati da muovere.
  let receivedAt = 0;
  let drawn = [];

  function createView() {
    const map = L.map("planes-map", {
      preferCanvas: true,
      zoomControl: false,
      attributionControl: false,
      minZoom: 5,
      maxZoom: 11,
      zoomSnap: 0.5,
      ...DEFAULT_VIEW,
    });
    const basemap = addBasemap(map);
    map.createPane("planes").style.zIndex = 460;
    const renderer = L.canvas({ pane: "planes", tolerance: 14 });
    const PlaneMarker = L.CircleMarker.extend({
      _updatePath() {
        const context = this._renderer._ctx;
        if (!this._renderer._drawing || this._empty()) return;
        context.beginPath();
        for (const [x, y] of this.options.shape) context.lineTo(this._point.x + x, this._point.y + y);
        context.closePath();
        context.lineWidth = 4;
        context.lineJoin = "round";
        context.strokeStyle = this.options.outline;
        context.stroke();
        context.fillStyle = this.options.color;
        context.fill();
      },
    });
    const position = L.layerGroup().addTo(map);
    const planes = L.layerGroup().addTo(map);
    return { map, basemap, renderer, PlaneMarker, position, planes };
  }

  function recenter() {
    if (!view || !view.map.getSize().y) return;
    if (!qth) {
      view.map.setView(DEFAULT_VIEW.center, DEFAULT_VIEW.zoom);
      return;
    }
    const bounds = L.latLng(qth).toBounds(VIEW_RADIUS_KM * 2000);
    view.map.setView(qth, view.map.getBoundsZoom(bounds));
  }

  function drawPosition() {
    view.position.clearLayers();
    if (!qth) return;
    const icon = L.divIcon({
      className: "qth-mark",
      html: '<svg class="icon"><use href="#i-target"/></svg>',
      iconSize: [40, 40],
    });
    L.marker(qth, { icon, interactive: false, keyboard: false }).addTo(view.position);
  }

  function showDetails(plane) {
    byId("plane-empty").hidden = Boolean(plane);
    byId("plane-details").hidden = !plane;
    if (!plane) {
      byId("plane-empty").textContent =
        { ready: "Nessun aereo in zona", no_qth: "Imposta la posizione dall'ingranaggio" }[reply?.status]
        ?? (reply ? "Dati non disponibili: nuovo tentativo tra poco" : "Aerei in caricamento");
      return;
    }
    const unit = (value, text) => (value === null ? "n.d." : `${whole(value)} ${text}`);
    const texts = {
      "plane-which": plane.hex === chosen ? "Aereo scelto" : "Il più vicino",
      "plane-name": planeName(plane),
      "plane-type": plane.type ?? "n.d.",
      "plane-registration": plane.registration ?? "n.d.",
      "plane-altitude": unit(plane.altitude_m, "m"),
      "plane-climb": climbText(plane.climb_ms),
      "plane-speed": unit(plane.speed_kmh, "km/h"),
      "plane-track": plane.track === null
        ? "n.d."
        : `${compassPoint(plane.track).short} ${Math.round(plane.track) % 360}°`,
      "plane-distance": `${whole(plane.distance_km)} km`,
    };
    for (const [id, text] of Object.entries(texts)) byId(id).textContent = text;
  }

  /** L'aereo dove dovrebbe essere adesso, con la distanza. */
  function guess(plane) {
    const since = (performance.now() - receivedAt) / 1000;
    const [lat, lon] = movedPlane(plane, since + (reply.age_s ?? 0) + (plane.seen_s ?? 0));
    const distance_km = qth ? L.latLng(qth).distanceTo([lat, lon]) / 1000 : 0;
    return { ...plane, lat, lon, distance_km };
  }

  /** Fra un dato e l'altro sposta i simboli, senza rifarli né chiedere nulla. */
  function move() {
    for (const { marker, plane, main } of drawn) {
      const now = guess(plane);
      marker.setLatLng([now.lat, now.lon]);
      if (main) showDetails(now);
    }
  }

  function draw() {
    if (!view) return;
    const sources = new Map((reply?.aircraft ?? []).map((plane) => [plane.hex, plane]));
    const planes = [...sources.values()].map(guess);
    const shown = shownPlane(planes, chosen);
    // Un aereo uscito dalla zona non torna scelto da solo.
    if (reply?.status === "ready" && shown?.hex !== chosen) chosen = null;
    view.planes.clearLayers();
    drawn = [];
    // Per ultimo quello mostrato, che resta sopra.
    for (const plane of [...planes.filter((p) => p !== shown), ...(shown ? [shown] : [])]) {
      const marker = new view.PlaneMarker([plane.lat, plane.lon], {
        renderer: view.renderer,
        radius: 15,
        shape: planeShape(plane.track),
        color: themeColor(plane === shown ? "--accent" : "--text"),
        outline: themeColor("--shadow"),
      })
        .on("click", () => {
          chosen = plane.hex;
          draw();
        })
        .addTo(view.planes);
      drawn.push({ marker, plane: sources.get(plane.hex), main: plane === shown });
    }
    byId("planes-status").textContent = reply ? planesStatus(reply) : "AEREI IN CARICAMENTO";
    showDetails(shown);
  }

  async function poll() {
    clearTimeout(timer);
    const mine = (turn += 1);
    let next;
    try {
      next = await requestPlanes();
    } catch {
      next = { status: "error", updated_at: null, aircraft: [] };
    }
    // Nel frattempo la pagina può essere stata chiusa o riaperta.
    if (!open || mine !== turn) return;
    reply = next;
    receivedAt = performance.now();
    timer = setTimeout(poll, POLL_MS);
    draw();
  }

  byId("planes-in").addEventListener("click", () => view?.map.zoomIn());
  byId("planes-out").addEventListener("click", () => view?.map.zoomOut());
  byId("planes-recenter").addEventListener("click", recenter);

  return {
    show() {
      open = true;
      // Le posizioni dell'ultima visita sono vecchie.
      reply = null;
      if (!view) {
        view = createView();
        new ResizeObserver(() => view.map.invalidateSize()).observe(byId("planes-map"));
      }
      view.map.invalidateSize();
      recenter();
      drawPosition();
      draw();
      poll();
      clearInterval(mover);
      mover = setInterval(move, MOVE_MS);
    },
    hide() {
      open = false;
      chosen = null;
      turn += 1;
      clearTimeout(timer);
      clearInterval(mover);
    },
    update({ settings, night: dark }) {
      const next = settings.qth_lat === null ? null : [settings.qth_lat, settings.qth_lon];
      const moved = String(next) !== String(qth);
      const themeChanged = night !== dark;
      qth = next;
      night = dark;
      if (!view) return;
      if (themeChanged) view.basemap.restyle();
      if (moved) {
        recenter();
        drawPosition();
        if (open) poll();
      }
      if (moved || themeChanged) draw();
    },
  };
}
