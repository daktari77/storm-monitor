// Vento sulla mappa: piccole frecce a distanza fissa sullo schermo, a ogni ingrandimento.

import { themeColor } from "./basemap.js";
import { localTime } from "./format.js";

const SPACING_PX = 84;
// Sotto questa velocità, in km/h, la direzione non conta.
const CALM_KMH = 3;

const byId = (id) => document.getElementById(id);

/** Vento in un punto, sfumato fra i quattro nodi vicini; null fuori griglia o senza dati. */
export function windAt({ bounds, rows, columns, vectors }, lat, lon) {
  const [south, west, north, east] = bounds;
  const y = ((lat - south) / (north - south)) * (rows - 1);
  const x = ((lon - west) / (east - west)) * (columns - 1);
  if (!(y >= 0 && y <= rows - 1 && x >= 0 && x <= columns - 1)) return null;
  const row = Math.min(Math.floor(y), rows - 2);
  const column = Math.min(Math.floor(x), columns - 2);
  const sum = [0, 0];
  for (const [dy, dx] of [[0, 0], [0, 1], [1, 0], [1, 1]]) {
    const weight = Math.abs(1 - dy - (y - row)) * Math.abs(1 - dx - (x - column));
    if (!weight) continue;
    const vector = vectors[(row + dy) * columns + column + dx];
    if (!vector) return null;
    sum[0] += vector[0] * weight;
    sum[1] += vector[1] * weight;
  }
  return sum;
}

/** Tratti della freccia, in pixel dal centro: punta dove il vento va, più lunga se è forte. */
export function arrowLines([toEast, toNorth]) {
  const speed = Math.hypot(toEast, toNorth);
  if (speed < CALM_KMH) return null;
  const half = (10 + Math.min(speed, 60) / 4) / 2;
  const [x, y] = [toEast / speed, -toNorth / speed];
  const at = (along, side) => [x * along - y * side, y * along + x * side];
  return [
    [at(-half, 0), at(half, 0)],
    [at(half - 5, -4), at(half, 0), at(half - 5, 4)],
  ];
}

export function createWind(map) {
  const pane = map.createPane("wind");
  // Sopra pioggia e aria, sotto cerchi, terremoti e fulmini.
  pane.style.zIndex = 206;
  pane.style.pointerEvents = "none";
  const renderer = L.canvas({ pane: "wind" });
  const layer = L.layerGroup().addTo(map);
  const Arrow = L.CircleMarker.extend({
    _updatePath() {
      const context = this._renderer._ctx;
      if (!this._renderer._drawing || this._empty()) return;
      context.beginPath();
      for (const line of this.options.lines) {
        line.forEach(([x, y], i) => {
          context[i ? "lineTo" : "moveTo"](this._point.x + x, this._point.y + y);
        });
      }
      context.lineCap = "round";
      context.lineJoin = "round";
      for (const [width, color] of [[5, this.options.outline], [2, this.options.color]]) {
        context.lineWidth = width;
        context.strokeStyle = color;
        context.stroke();
      }
    },
  });
  let wind = null;
  let drawn = "";

  function draw() {
    layer.clearLayers();
    if (!wind || !map.getSize().y) return;
    const color = themeColor("--text");
    const outline = themeColor("--shadow");
    // Le frecce stanno a posti fissi della mappa: trascinandola non saltano.
    const { min, max } = map.getPixelBounds();
    const first = (value) => Math.ceil(value / SPACING_PX) * SPACING_PX;
    for (let y = first(min.y); y <= max.y; y += SPACING_PX) {
      for (let x = first(min.x); x <= max.x; x += SPACING_PX) {
        const point = map.unproject([x, y]);
        const vector = windAt(wind, point.lat, point.lng);
        const lines = vector && arrowLines(vector);
        if (!lines) continue;
        new Arrow(point, { renderer, radius: 16, lines, color, outline, interactive: false }).addTo(layer);
      }
    }
  }

  map.on("moveend", draw);

  return {
    update(next, night) {
      wind = next;
      byId("wind-status").textContent = wind ? `Vento ${localTime(wind.time)}` : "VENTO: DATI ASSENTI";
      byId("wind-key").hidden = !wind;
      const key = JSON.stringify([wind, night]);
      if (key !== drawn) draw();
      drawn = key;
    },
  };
}
