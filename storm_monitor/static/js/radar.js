// Livello radar della mappa: fotogrammi, animazione, ora, fornitore e legenda.

import { themeColor } from "./basemap.js";
import { localTime } from "./format.js";

const FRAME_MS = 500;
const LAST_FRAME_MS = 2000;
const RETRY_MS = 60_000;
// RainViewer concede 100 richieste al minuto per indirizzo, comune a tutta la stazione:
// 80 vanno al monitor e 15 a una pagina aperta dalla LAN. Il conto è di ogni pagina:
// più pagine LAN insieme possono ancora superare il limite.
const TILE_BUDGET = 80;
const LAN_TILE_BUDGET = 15;
const TILE_SIZE = 256;
const BUDGET_WINDOW_MS = 60_000;
// Pausa senza movimenti dopo la quale la mappa vale ferma.
const SETTLE_MS = 600;
const OPACITY = 0.75;
// Velatura dell'immagine (grigio, 80/255) resa fuori dai suoi limiti.
const VEIL_OPACITY = (80 / 255) * OPACITY;
const WORLD = [[-85, -360], [85, -360], [85, 360], [-85, 360]];
const NO_COVERAGE = "RainViewer: zone senza copertura non indicate";
const TOO_LARGE = "RainViewer: vista troppo ampia, ingrandisci la mappa";
const PROVIDERS = { dpc: "Pioggia", rainviewer: "RainViewer" };

/**
 * Cosa scrivere sul radar: mai una mappa senza pioggia senza dire perché.
 * `old` lo decide il server guardando il fotogramma più recente.
 */
export function radarCaption({ on, provider, frame, pending, old }) {
  if (!on) return { text: "RADAR SPENTO", time: null, old: false };
  if (frame) {
    return { text: PROVIDERS[provider], time: frame.time, old };
  }
  const text = pending ? "RADAR IN CARICAMENTO" : "RADAR NON DISPONIBILE";
  return { text, time: null, old: false };
}

export function nextFrame(index, count) {
  return (index + 1) % count;
}

export function frameDelayMs(index, count) {
  return index === count - 1 ? LAST_FRAME_MS : FRAME_MS;
}

/** Livello delle tile da chiedere: ai mezzi livelli il più basso, con tile più grandi. */
export function tileLevel(zoom, maxNativeZoom) {
  return Math.min(Math.floor(zoom), maxNativeZoom);
}

/** Quante tile chiede la vista attuale, con lo stesso conto di Leaflet. */
export function tilesPerView(map, maxNativeZoom) {
  const level = tileLevel(map.getZoom(), maxNativeZoom);
  const scale = 2 ** (map.getZoom() - level);
  const center = map.project(map.getCenter(), level);
  const size = map.getSize();
  // Prima e ultima tile toccate lungo un asse.
  const span = (axis) => {
    const middle = Math.floor(center[axis]);
    const half = size[axis] / (2 * scale);
    return [
      Math.floor((middle - half) / TILE_SIZE),
      Math.ceil((middle + half) / TILE_SIZE) - 1,
    ];
  };
  const [left, right] = span("x");
  const [top, bottom] = span("y");
  // In orizzontale il mondo si ripete, in verticale finisce.
  const rows = Math.min(bottom, 2 ** level - 1) - Math.max(top, 0) + 1;
  return (right - left + 1) * Math.max(rows, 0);
}

/** Conto delle tile chieste negli ultimi 60 secondi, entro `limit()`. */
function createBudget(now, limit) {
  let spent = [];
  const used = () => {
    const from = now() - BUDGET_WINDOW_MS;
    spent = spent.filter((entry) => entry.at > from);
    return spent.reduce((sum, entry) => sum + entry.tiles, 0);
  };
  return {
    available: () => limit() - used(),
    spend: (tiles) => spent.push({ at: now(), tiles }),
    /** Millisecondi fino a quando ci sarà posto per `tiles` richieste. */
    waitFor(tiles) {
      let excess = used() + tiles - limit();
      for (const entry of spent) {
        excess -= entry.tiles;
        if (excess <= 0) return entry.at + BUDGET_WINDOW_MS - now();
      }
      return BUDGET_WINDOW_MS;
    },
  };
}

const byId = (id) => document.getElementById(id);

export function createRadar(map, { now = () => performance.now(), onToggle = () => {} } = {}) {
  const pane = map.createPane("radar");
  // Sopra terra e confini, sotto terremoti e fulmini.
  pane.style.zIndex = 205;
  pane.style.pointerEvents = "none";

  let provider = null;
  let stale = false;
  let frames = [];
  let current = null;
  let veil = null;
  let veiled = "";
  let on = true;
  let shown = true;
  let playing = true;
  let asked = "";
  let request = 0;
  // Prima risposta non ancora arrivata.
  let waiting = true;
  let timer = null;
  let retry = null;
  // Vero sulle pagine aperte dalla LAN: un solo fotogramma e meno tile.
  let lan = false;
  const tileLimit = () => (lan ? LAN_TILE_BUDGET : TILE_BUDGET);
  const budget = createBudget(now, tileLimit);
  let maxNativeZoom = 0;
  let moving = false;
  let settling = null;
  let waking = null;

  // Leaflet arrotonda i mezzi livelli per eccesso: tile più piccole, quindi molte di più.
  const RadarTiles = L.TileLayer.extend({
    _setView(center, zoom, ...rest) {
      this._viewZoom = zoom;
      L.TileLayer.prototype._setView.call(this, center, zoom, ...rest);
    },
    _clampZoom(zoom) {
      const level = Math.min(zoom, Math.floor(this._viewZoom));
      return L.TileLayer.prototype._clampZoom.call(this, level);
    },
  });

  const ready = () => frames.filter((frame) => frame.status === "ready");

  function createFrame({ time, url, bounds }, maxNativeZoom) {
    // Le tile aspettano il loro turno; l'immagine unica si carica subito.
    const status = bounds ? "loading" : "idle";
    const frame = { url, time: Date.parse(time), bounds, status };
    const options = { pane: "radar", opacity: 0, className: "radar-frame" };
    frame.layer = bounds
      ? L.imageOverlay(url, [bounds.slice(0, 2), bounds.slice(2)], options)
      : new RadarTiles(url, { ...options, maxNativeZoom, maxZoom: 11, keepBuffer: 0 });
    const settle = (status) => {
      frame.status = status;
      if (status === "failed") retry ??= setTimeout(reload, RETRY_MS);
      render();
    };
    if (bounds) {
      frame.layer.on("load", () => settle("ready"));
      frame.layer.on("error", () => settle("failed"));
    } else {
      // Una tile mancante lascerebbe un buco che sembra «non piove». Leaflet non
      // la richiede più, quindi il guasto resta finché il livello non si ricrea.
      frame.layer.on("tileerror", () => settle("failed"));
      frame.layer.on("load", () => {
        if (frame.status === "loading") settle("ready");
      });
    }
    return frame;
  }

  function reload() {
    clearTimeout(retry);
    retry = null;
    asked = "";
    load();
  }

  async function load() {
    const number = ++request;
    let reply;
    try {
      const response = await fetch("/api/radar");
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      reply = await response.json();
    } catch (error) {
      // Restano i fotogrammi già presenti; si riprova al prossimo stato.
      console.error("Radar", error);
      if (number === request) asked = "";
      return;
    }
    if (number !== request) return;
    waiting = false;
    provider = reply.provider;
    stale = reply.old;
    maxNativeZoom = reply.max_native_zoom;
    byId("radar-scale").replaceChildren(
      ...reply.scale.map(([limit, color]) => {
        const step = document.createElement("span");
        step.textContent = limit.toLocaleString("it-IT");
        step.style.borderColor = color;
        return step;
      }),
    );
    const known = new Map(
      frames.filter((frame) => frame.status !== "failed").map((frame) => [frame.url, frame]),
    );
    // I fotogrammi della Protezione Civile vengono dal monitor e non hanno limiti.
    const wanted = lan && provider === "rainviewer" ? reply.frames.slice(-1) : reply.frames;
    const next = wanted.map(
      (frame) => known.get(frame.url) ?? createFrame(frame, maxNativeZoom),
    );
    for (const frame of frames) if (!next.includes(frame)) frame.layer.remove();
    frames = next;
    render();
  }

  /** Vela ciò che sta fuori dall'immagine: lì non si sa se piove. */
  function drawVeil(bounds) {
    const key = String(bounds ?? "");
    if (key === veiled) return;
    veiled = key;
    veil?.remove();
    veil = null;
    if (!bounds) return;
    const [south, west, north, east] = bounds;
    const hole = [[south, west], [south, east], [north, east], [north, west]];
    veil = L.polygon([WORLD, hole], {
      fillColor: themeColor("--nodata"),
      fillOpacity: VEIL_OPACITY,
      pane: "radar",
      stroke: false,
      interactive: false,
    });
    veil.addTo(map);
  }

  /** Toglie i livelli a tile: finché non tornano sulla mappa non chiedono nulla. */
  function detachTiles() {
    for (const frame of frames) {
      if (frame.bounds) continue;
      frame.layer.remove();
      if (frame.status !== "failed") frame.status = "idle";
    }
  }

  /** Vero se nemmeno un fotogramma a tile sta nel limite: non arriverà mai. */
  const tooLarge = () => tilesPerView(map, maxNativeZoom) > tileLimit();

  /**
   * Carica al più un fotogramma a tile: prima il più recente, poi gli altri,
   * che gli lasciano sempre il posto per una seconda richiesta.
   */
  function fetchTiles() {
    clearTimeout(waking);
    if (!on || !shown || moving || frames.some((item) => item.status === "loading")) return;
    const newest = frames.at(-1);
    if (!newest || newest.bounds) return;
    let frame = newest;
    if (newest.status === "ready") {
      frame = frames.findLast((item) => item.status === "idle");
    }
    if (frame?.status !== "idle") return;
    if (tooLarge()) return;
    const tiles = tilesPerView(map, maxNativeZoom);
    const needed = frame === newest ? tiles : 2 * tiles;
    if (budget.available() < needed) {
      waking = setTimeout(render, budget.waitFor(needed));
      return;
    }
    budget.spend(tiles);
    frame.status = "loading";
    frame.layer.addTo(map);
  }

  /** Mette sulla mappa i livelli che servono e mostra solo il fotogramma scelto. */
  function render() {
    if (!on) detachTiles();
    for (const frame of frames) {
      if (frame.bounds) {
        if (on && !map.hasLayer(frame.layer)) frame.layer.addTo(map);
        else if (!on) frame.layer.remove();
      } else if (frame.status === "failed") {
        frame.layer.remove();
      }
    }
    fetchTiles();
    const usable = ready();
    // Il fotogramma in mostra resta anche mentre ricarica le sue tile.
    let frame = frames.find((item) => item === current && item.status === "ready");
    frame ??= usable.at(-1) ?? null;
    current = frame;
    for (const item of frames) item.layer.setOpacity(on && item === frame ? OPACITY : 0);

    drawVeil(on ? frame?.bounds : undefined);

    // Il più recente che aspetta il suo turno è in arrivo, non mancante.
    const queued = frames.at(-1)?.status === "idle";
    const blocked = queued && tooLarge();
    const pending =
      waiting || frames.some((item) => item.status === "loading") || (queued && !blocked);
    const { text, time, old } = radarCaption({ on, provider, frame, pending, old: stale });
    byId("radar-time").textContent = time === null ? "" : localTime(time);
    byId("radar-name").textContent = text;
    byId("radar-old").hidden = !old;
    // La scala e il grigio «senza dato» valgono solo per i colori della Protezione Civile.
    const foreign = provider === "rainviewer";
    byId("radar-key").hidden = !frame || !on || foreign;
    byId("radar-nodata").hidden = byId("radar-key").hidden;
    byId("radar-note").hidden = !on || !(frame ? foreign : blocked && !pending);
    byId("radar-note").textContent = frame ? NO_COVERAGE : TOO_LARGE;
    byId("radar-play").hidden = !on || usable.length < 2;
    schedule();
  }

  function schedule() {
    const count = ready().length;
    if (!(on && shown && playing && count > 1)) {
      clearTimeout(timer);
      timer = null;
      return;
    }
    timer ??= setTimeout(step, frameDelayMs(ready().indexOf(current), count));
  }

  function step() {
    timer = null;
    const usable = ready();
    current = usable[nextFrame(usable.indexOf(current), usable.length)] ?? current;
    render();
  }

  byId("radar-play").addEventListener("click", ({ currentTarget }) => {
    playing = !playing;
    currentTarget.classList.toggle("paused", !playing);
    currentTarget.setAttribute("aria-label", playing ? "Ferma il radar" : "Avvia il radar");
    schedule();
  });
  function setOn(value) {
    on = value;
    byId("layer-radar").setAttribute("aria-pressed", String(on));
    render();
  }
  byId("layer-radar").addEventListener("click", () => {
    setOn(!on);
    onToggle(on);
  });

  // Zoom, trascinamenti e cambi di misura cambiano le tile: si riparte a mappa ferma.
  // «movestart» precede le richieste dello zoom animato; il ridimensionamento
  // della mappa manda solo «move».
  map.on("movestart move", () => {
    moving = true;
    clearTimeout(settling);
    detachTiles();
    render();
  });
  map.on("moveend", () => {
    clearTimeout(settling);
    settling = setTimeout(() => {
      moving = false;
      render();
    }, SETTLE_MS);
  });

  return {
    setOn,
    update(state) {
      lan = state.editable === false;
      const key = JSON.stringify(state.radar);
      if (key !== asked) {
        asked = key;
        load();
      }
      // Riprende l'animazione e ridisegna, anche quando non cambia nulla.
      render();
    },
    /** Falso quando la pagina Mappa è nascosta: l'animazione si ferma. */
    setShown(value) {
      shown = value;
      render();
    },
  };
}
