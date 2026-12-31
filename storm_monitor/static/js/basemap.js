// Mappa di base da file locali: mondo a grandi linee, Europa in dettaglio, città.

const DETAIL_BOUNDS = [[30, -10], [60, 30]];

// Fasce di quota già colorate da tools/build_relief.py, trasparenti sul mare.
export const RELIEF_URL = "/static/basemap/relief/{z}/{x}/{y}.webp";
export const RELIEF_OPTIONS = {
  pane: "relief",
  bounds: DETAIL_BOUNDS,
  maxNativeZoom: 8,
  maxZoom: 11,
  keepBuffer: 1,
};

// Livello di zoom da cui si traccia ogni tipo di linea.
const LINES = {
  coast: { color: "--coast", weight: 1.2, minZoom: 0 },
  border: { color: "--border", weight: 1.6, minZoom: 0 },
  region: { color: "--region", weight: 1, minZoom: 6 },
  province: { color: "--province", weight: 1, minZoom: 7 },
};

// Popolazione minima delle città con nome, per livello di zoom.
const MIN_POPULATION = { 2: 8e6, 3: 5e6, 4: 3e6, 5: 1.5e6, 6: 5e5, 7: 1.5e5, 8: 5e4 };
const MAX_LABELS = 40;
const LABEL_HEIGHT = 24;
// Metà del punto che segna la città.
const DOT = 3;

export const themeColor = (name) => getComputedStyle(document.body).getPropertyValue(name).trim();

export async function loadJson(name) {
  const response = await fetch(`/static/basemap/${name}.geojson`);
  if (!response.ok) throw new Error(`${name}: ${response.status}`);
  return response.json();
}

function minPopulation(zoom) {
  return zoom > 8 ? 0 : (MIN_POPULATION[Math.max(zoom, 2)] ?? 0);
}

const overlaps = (a, b) =>
  a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

/**
 * Posto del nome di una città che sta in `x`, `y`: a destra del punto, altrimenti a
 * sinistra, fuori dai riquadri già occupati; null se non c'è posto.
 */
export function placeLabel({ x, y, width }, taken) {
  const size = { y: y - LABEL_HEIGHT / 2, width, height: LABEL_HEIGHT };
  const right = { side: "right", x: x - DOT, ...size };
  const left = { side: "left", x: x + DOT - width, ...size };
  return [right, left].find((place) => !taken.some((other) => overlaps(place, other))) ?? null;
}

/**
 * Disegna la mappa di base; `restyle()` rilegge i colori del tema. I nomi delle città
 * evitano i riquadri resi da `reserved`, in pixel; `relabel()` va chiamata se cambiano.
 */
export function addBasemap(map, reserved = () => []) {
  const restylers = [];
  let relabel = () => {};

  // Riquadri separati: spostare i terremoti non fa ridisegnare la base.
  const panes = { world: 201, land: 202, relief: 203, lines: 204, cities: 450 };
  for (const [name, zIndex] of Object.entries(panes)) {
    const pane = map.createPane(name);
    pane.style.zIndex = zIndex;
    pane.style.pointerEvents = "none";
  }

  // Se un riquadro manca, sotto resta la terra a tinta unita.
  L.tileLayer(RELIEF_URL, RELIEF_OPTIONS).addTo(map);

  const addShape = (layer, style) => {
    restylers.push(() => layer.setStyle(style()));
    layer.setStyle(style());
    return layer;
  };
  const fill = (color) => () => ({ stroke: false, fillOpacity: 1, fillColor: themeColor(color) });
  const stroke = ({ color, weight }) => () => ({ fill: false, weight, color: themeColor(color) });
  const geoJson = (data, pane) => L.geoJSON(data, { pane, interactive: false });
  const only = (data, kind) => data.features.filter((f) => f.properties.kind === kind);

  async function addWorld() {
    const world = await loadJson("world");
    addShape(geoJson(only(world, "land"), "world"), fill("--map-land")).addTo(map);
    addShape(geoJson(only(world, "border"), "world"), stroke(LINES.border)).addTo(map);
  }

  async function addDetail() {
    const [land, lines] = await Promise.all([loadJson("land"), loadJson("lines")]);
    // Il mare copre la costa approssimata del mondo dove c'è quella in dettaglio.
    const sea = L.rectangle(DETAIL_BOUNDS, { pane: "land", interactive: false });
    addShape(sea, fill("--sea")).addTo(map);
    addShape(geoJson(land, "land"), fill("--map-land")).addTo(map);
    for (const [kind, line] of Object.entries(LINES)) {
      const layer = addShape(geoJson(only(lines, kind), "lines"), stroke(line));
      const toggle = () => {
        if (map.getZoom() >= line.minZoom) layer.addTo(map);
        else layer.remove();
      };
      map.on("zoomend", toggle);
      toggle();
    }
  }

  async function addCities() {
    const cities = (await loadJson("cities")).features;
    const group = L.layerGroup().addTo(map);
    const draw = () => {
      group.clearLayers();
      const bounds = map.getBounds();
      const minimum = minPopulation(Math.floor(map.getZoom()));
      const taken = [...reserved()];
      let count = 0;
      // Le città sono in ordine di popolazione: le più grandi scelgono per prime.
      for (const { properties, geometry } of cities) {
        if (properties.population < minimum || count >= MAX_LABELS) break;
        const position = L.latLng(geometry.coordinates[1], geometry.coordinates[0]);
        if (!bounds.contains(position)) continue;
        const { x, y } = map.latLngToContainerPoint(position);
        const place = placeLabel({ x, y, width: 16 + properties.name.length * 10 }, taken);
        if (!place) continue;
        taken.push(place);
        count += 1;
        const label = document.createElement("span");
        label.className = `city-name ${place.side}`;
        label.textContent = properties.name;
        const icon = L.divIcon({ className: "city", html: label, iconSize: [0, 0] });
        L.marker(position, { icon, pane: "cities", interactive: false, keyboard: false })
          .addTo(group);
      }
    };
    map.on("moveend resize", draw);
    relabel = draw;
    draw();
  }

  for (const part of [addWorld(), addDetail(), addCities()]) {
    part.catch((error) => console.error("Mappa di base incompleta", error));
  }
  return {
    restyle: () => restylers.forEach((restyle) => restyle()),
    relabel: () => relabel(),
  };
}
