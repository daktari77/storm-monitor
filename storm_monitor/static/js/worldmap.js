// Mappa del mondo della pagina Radio: SVG equirettangolare da file locale.

import { loadJson } from "./basemap.js";
import { nightOutline, subsolarPoint, terminator } from "./greyline.js";
import { trackPosition, trackSegments } from "./track.js";

// Il disegno è 720×288, da 84° nord a 60° sud: due unità per grado.
const SCALE = 2;
const NORTH = 84;
const WIDTH = 360 * SCALE;
const ORBIT_MS = 93 * 60_000;
// Spazio fra una scritta e il bordo, e distanza sotto cui due scritte si toccano.
const LABEL_MARGIN = 26;
const NEAR = 60;

const byId = (id) => document.getElementById(id);
const xy = (lat, lon) => [(lon + 180) * SCALE, (NORTH - lat) * SCALE];
const line = (points) =>
  `M${points.map(([lat, lon]) => xy(lat, lon).map((v) => v.toFixed(1)).join(",")).join("L")}`;

/** Mette un segno in un punto (null: lo nasconde); la scritta non esce dai lati. */
function place(id, point, labelAbove = false) {
  const mark = byId(id);
  mark.toggleAttribute("hidden", !point);
  if (!point) return;
  const [x, y] = xy(...point);
  mark.setAttribute("transform", `translate(${x.toFixed(1)} ${y.toFixed(1)})`);
  const label = mark.querySelector("text");
  if (!label) return;
  const inside = Math.min(WIDTH - LABEL_MARGIN, Math.max(LABEL_MARGIN, x));
  label.setAttribute("x", (inside - x).toFixed(1));
  label.setAttribute("y", labelAbove ? -13 : 30);
}

/** Vero se la ISS passa vicino al QTH, a sud: le due scritte si scambiano di lato. */
function issJustBelow(iss, qth) {
  if (!iss || !qth) return false;
  const [[x, y], [qthX, qthY]] = [xy(...iss), xy(...qth)];
  return Math.abs(x - qthX) < NEAR && y > qthY && y - qthY < NEAR;
}

async function drawLand() {
  const { features } = await loadJson("world");
  const flip = (points) => points.map(([lon, lat]) => [lat, lon]);
  const path = (kind) =>
    features
      .filter(({ properties }) => properties.kind === kind)
      .flatMap(({ geometry }) => geometry.coordinates.flat(kind === "land" ? 1 : 0))
      .map((points) => line(flip(points)))
      .join("");
  byId("world-land").setAttribute("d", path("land"));
  byId("world-border").setAttribute("d", path("border"));
}

export function createWorldMap() {
  drawLand().catch((error) => console.error("Mappa del mondo", error));

  return {
    /** Ridisegna notte, Sole, ISS e QTH (null se manca) per l'istante `now`. */
    draw(now, { track, qth }) {
      const date = new Date(now);
      byId("world-night").setAttribute("d", `${line(nightOutline(date))}Z`);
      byId("world-terminator").setAttribute("d", line(terminator(date)));
      place("world-sun", subsolarPoint(date));
      byId("world-track").setAttribute(
        "d",
        trackSegments(track, now, now + ORBIT_MS).map(line).join(""),
      );
      const iss = trackPosition(track, now);
      const swapped = issJustBelow(iss, qth);
      place("world-iss", iss, !swapped);
      place("world-qth", qth, swapped);
    },
  };
}
