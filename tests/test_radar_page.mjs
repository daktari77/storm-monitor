import assert from "node:assert/strict";
import { mock, test } from "node:test";

import { frameDelayMs, nextFrame, radarCaption } from "../storm_monitor/static/js/radar.js";

const LONDON = { lat: 51.5, lng: -0.1 };

/** Proiezione di Leaflet: pixel del mondo, con tile da 256, al livello dato. */
function project({ lat, lng }, zoom) {
  const world = 256 * 2 ** zoom;
  const sine = Math.sin((lat * Math.PI) / 180);
  return {
    x: world * (lng / 360 + 0.5),
    y: world * (0.5 - Math.log((1 + sine) / (1 - sine)) / (4 * Math.PI)),
  };
}

const NOW = Date.parse("2026-12-29T21:00:00Z");
const frame = (minutes) => ({ time: NOW - minutes * 60_000 });
const caption = (changes) =>
  radarCaption({ on: true, provider: "dpc", frame: frame(5), pending: false, old: false, ...changes });

test("con un fotogramma si vedono ora e fornitore", () => {
  assert.deepEqual(caption({}), { text: "Pioggia", time: frame(5).time, old: false });
  assert.equal(caption({ provider: "rainviewer" }).text, "RainViewer");
});

test("«vecchio» lo decide il server, non l'età del fotogramma in mostra", () => {
  assert.equal(caption({ frame: frame(60) }).old, false);
  assert.equal(caption({ frame: frame(30), old: true }).old, true);
  assert.equal(caption({ frame: null, old: true }).old, false);
});

test("senza fotogrammi lo si dice sempre", () => {
  const text = (changes) => caption({ frame: null, ...changes }).text;
  assert.equal(text({ provider: null }), "RADAR NON DISPONIBILE");
  assert.equal(text({}), "RADAR NON DISPONIBILE");
  assert.equal(text({ pending: true }), "RADAR IN CARICAMENTO");
  assert.equal(caption({ on: false }).text, "RADAR SPENTO");
});

test("l'animazione gira e si ferma 2 s sull'ultimo", () => {
  assert.equal(nextFrame(0, 3), 1);
  assert.equal(nextFrame(2, 3), 0);
  assert.equal(nextFrame(-1, 3), 0);
  assert.equal(frameDelayMs(1, 3), 500);
  assert.equal(frameDelayMs(2, 3), 2000);
});

/** Leaflet e DOM finti: si ricordano i gestori e le opacità dei livelli. */
function fakePage(reply, { onAttach } = {}) {
  const layers = [];
  const elements = new Map();
  const element = () => ({
    hidden: false,
    textContent: "",
    style: {},
    classList: { toggle() {} },
    setAttribute(name, value) {
      this[name] = value;
    },
    addEventListener(type, handler) {
      this[type] = handler;
    },
    replaceChildren() {},
  });
  const byId = (id) => elements.get(id) ?? elements.set(id, element()).get(id);
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
  globalThis.document = { body: {}, getElementById: byId, createElement: element };
  const layer = (url) => {
    const handlers = {};
    const item = {
      url,
      attached: false,
      opacity: 0,
      on: (type, handler) => (handlers[type] = handler),
      fire: (type) => handlers[type]?.(),
      addTo: () => {
        item.attached = true;
        onAttach?.(item);
      },
      remove: () => (item.attached = false),
      setOpacity: (value) => (item.opacity = value),
    };
    return item;
  };
  // Si usa anche con «new»: il valore reso prende il posto del nuovo oggetto.
  function create(url) {
    return layers[layers.push(layer(url)) - 1];
  }
  globalThis.L = { imageOverlay: create, polygon: () => layer("veil") };
  globalThis.L.TileLayer = { extend: () => create };
  globalThis.fetch = async () => ({ ok: true, json: async () => reply });
  const handlers = {};
  // Vista di Londra sul monitor: 12 tile per fotogramma fino allo zoom 7, poi 6.
  const view = { zoom: 7, size: { x: 736, y: 372 } };
  const map = {
    createPane: () => ({ style: {} }),
    hasLayer: (item) => item.attached,
    on: (types, handler) => {
      for (const type of types.split(" ")) (handlers[type] ??= []).push(handler);
    },
    fire: (type) => handlers[type]?.forEach((handler) => handler()),
    getZoom: () => view.zoom,
    getSize: () => view.size,
    getCenter: () => LONDON,
    project,
  };
  return { map, layers, byId };
}

test("un fotogramma con tile mancanti non si mostra mai come mappa asciutta", async () => {
  const time = new Date(NOW).toISOString();
  const reply = { provider: "rainviewer", frames: [{ time, url: "a/{z}" }], scale: [], max_native_zoom: 7 };
  const { map, layers, byId } = fakePage(reply);
  const { createRadar } = await import("../storm_monitor/static/js/radar.js");
  // Il timer di riprova non deve tenere aperto il test.
  mock.timers.enable({ apis: ["setTimeout"] });
  const radar = createRadar(map);
  radar.update({ radar: { latest: 1 } });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(byId("radar-name").textContent, "RADAR IN CARICAMENTO");

  layers[0].fire("loading");
  layers[0].fire("load");
  assert.equal(byId("radar-name").textContent, "RainViewer");
  assert.ok(layers[0].opacity > 0);

  layers[0].fire("loading");
  layers[0].fire("tileerror");
  layers[0].fire("load");
  assert.equal(byId("radar-name").textContent, "RADAR NON DISPONIBILE");
  assert.equal(byId("radar-time").textContent, "");
  assert.equal(layers[0].opacity, 0);

  // Trascinando, Leaflet richiede solo le tile nuove e tiene il buco di prima:
  // il loro arrivo non deve far tornare buono il fotogramma.
  layers[0].fire("loading");
  layers[0].fire("load");
  assert.equal(byId("radar-name").textContent, "RADAR NON DISPONIBILE");
  assert.equal(layers[0].opacity, 0);

  byId("layer-radar").click({ currentTarget: byId("layer-radar") });
  assert.equal(byId("radar-name").textContent, "RADAR SPENTO");
  assert.equal(layers[0].attached, false);
  mock.timers.reset();
});

test("con dati vecchi l'avviso resta per tutta l'animazione", async () => {
  const frames = [60, 30].map((m) => ({ time: new Date(frame(m).time), url: `b${m}/{z}` }));
  const reply = { provider: "rainviewer", frames, scale: [], old: true, max_native_zoom: 7 };
  const { map, layers, byId } = fakePage(reply);
  const { createRadar } = await import("../storm_monitor/static/js/radar.js");
  mock.timers.enable({ apis: ["setTimeout"] });
  const radar = createRadar(map);
  radar.update({ radar: {} });
  await new Promise((resolve) => setImmediate(resolve));
  // Prima si carica il più recente, poi gli altri.
  layers[1].fire("load");
  layers[0].fire("load");
  const times = new Set();
  for (let i = 0; i < 4; i += 1) {
    times.add(byId("radar-time").textContent);
    assert.equal(byId("radar-old").hidden, false);
    mock.timers.tick(2000);
  }
  assert.equal(times.size, 2);

  reply.old = false;
  radar.update({ radar: { old: false } });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(byId("radar-old").hidden, true);
  mock.timers.reset();
});

/** Mappa con 7 fotogrammi RainViewer, orologio finto e conto delle tile chieste. */
async function busyPage(state = {}, provider = "rainviewer") {
  const clock = { now: 0 };
  const requests = [];
  const pending = new Set();
  const frames = [60, 50, 40, 30, 20, 10, 0].map((m) => ({
    time: new Date(frame(m).time),
    url: `c${m}/{z}`,
  }));
  const reply = { provider, frames, scale: [], old: false, max_native_zoom: 7 };
  const page = fakePage(reply, {
    onAttach(layer) {
      if (layer.url === "veil") return;
      requests.push({ at: clock.now, url: layer.url, tiles: page.map.getZoom() > 7 ? 6 : 12 });
      pending.add(layer);
    },
  });
  const { createRadar } = await import("../storm_monitor/static/js/radar.js");
  mock.timers.enable({ apis: ["setTimeout"] });
  const radar = createRadar(page.map, { now: () => clock.now });
  radar.update({ radar: {}, ...state });
  await new Promise((resolve) => setImmediate(resolve));

  page.run = (ms) => {
    for (let done = 0; done < ms; done += 100) {
      clock.now += 100;
      mock.timers.tick(100);
      for (const layer of pending) {
        pending.delete(layer);
        if (layer.attached) layer.fire("load");
      }
    }
  };
  page.move = (zoom = page.map.getZoom()) => {
    // Lo zoom animato di Leaflet chiede le nuove tile prima del primo «move»:
    // i livelli vanno tolti già a «movestart».
    page.map.fire("movestart");
    assert.equal(page.layers.filter((l) => l.url !== "veil" && l.attached).length, 0);
    page.map.getZoom = () => zoom;
    page.map.fire("move");
    page.map.fire("moveend");
  };
  page.mostInAMinute = () =>
    Math.max(
      ...requests.map(({ at }) =>
        requests
          .filter((r) => r.at >= at && r.at < at + 60_000)
          .reduce((sum, r) => sum + r.tiles, 0),
      ),
    );
  return Object.assign(page, { requests, clock });
}

test("zoom e trascinamenti rapidi restano entro 80 tile al minuto", async () => {
  const { byId, move, run, mostInAMinute, requests, layers } = await busyPage();
  for (let i = 0; i < 40; i += 1) {
    move(i % 2 ? 7 : 6);
    run(i % 5 ? 300 : 3000);
  }
  assert.ok(mostInAMinute() <= 80, `${mostInAMinute()} tile in un minuto`);

  // Finito il budget il fotogramma aspetta, e la mappa non sembra asciutta.
  move(5);
  run(1000);
  const shown = layers.filter((layer) => layer.opacity > 0 && layer.url !== "veil");
  assert.equal(shown.length, 0);
  assert.equal(byId("radar-name").textContent, "RADAR IN CARICAMENTO");

  // Passato il minuto arriva per primo il più recente.
  const before = requests.length;
  run(60_000);
  assert.equal(requests[before].url, "c0/{z}");
  assert.equal(byId("radar-name").textContent, "RainViewer");
  assert.ok(mostInAMinute() <= 80);
  mock.timers.reset();
});

test("a mappa ferma arrivano il più recente e poi gli altri, finché c'è budget", async () => {
  const { run, requests, mostInAMinute } = await busyPage();
  run(5000);
  // 5 fotogrammi da 12 tile, lasciando il posto a una richiesta del più recente.
  assert.deepEqual(requests.map((r) => r.url.split("/")[0]), ["c0", "c10", "c20", "c30", "c40"]);
  run(60_000);
  assert.equal(requests.at(-1).url, "c60/{z}");
  assert.ok(mostInAMinute() <= 80);
  mock.timers.reset();
});

const LEVELS = Array.from({ length: 19 }, (_, i) => 2 + i / 2);
const viewOf = (size, zoom, center) => ({
  getZoom: () => zoom,
  getSize: () => size,
  getCenter: () => center,
  project,
});

test("a mezzo livello si chiedono le tile del livello intero più basso", async () => {
  const { tileLevel } = await import("../storm_monitor/static/js/radar.js");
  assert.deepEqual([5.5, 6, 6.5, 7, 7.5, 11].map((zoom) => tileLevel(zoom, 7)), [5, 6, 6, 7, 7, 7]);
});

test("il conto delle tile segue la vista", async () => {
  const { tilesPerView } = await import("../storm_monitor/static/js/radar.js");
  const count = (x, y, zoom, center = LONDON) => tilesPerView(viewOf({ x, y }, zoom, center), 7);
  // Londra a 6,5: colonne da 30 a 33, righe 20 e 21 del livello 6.
  assert.equal(count(956, 480, 6.5), 4 * 2);
  // Attorno all'origine del mondo i bordi cadono in punti noti.
  const origin = { lat: 0, lng: 0 };
  assert.equal(count(512, 512, 7, origin), 2 * 2);
  assert.equal(count(514, 514, 7, origin), 4 * 4);
  // Sopra e sotto il mondo non ci sono tile.
  assert.equal(count(1024, 3000, 2, origin), 4 * 4);
});

test("fino a 1920×1080 ogni vista costa molto meno del limite", async () => {
  const { tilesPerView } = await import("../storm_monitor/static/js/radar.js");
  for (const [size, most] of [[{ x: 1852, y: 960 }, 45], [{ x: 956, y: 480 }, 15]]) {
    for (const zoom of LEVELS) {
      for (let i = 0; i < 400; i += 1) {
        const center = { lat: ((i * 7.31) % 150) - 75, lng: ((i * 13.77) % 360) - 180 };
        const tiles = tilesPerView(viewOf(size, zoom, center), 7);
        assert.ok(tiles > 0 && tiles <= most, `${tiles} tile a ${zoom} su ${size.x}×${size.y}`);
      }
    }
  }
});

test("una finestra troppo grande dice che il radar non c'è, invece di caricare per sempre", async () => {
  const page = await busyPage();
  page.run(1000);
  const before = page.requests.length;
  page.map.getSize = () => ({ x: 3840, y: 2160 });
  page.move(7);
  page.run(120_000);
  assert.equal(page.requests.length, before);
  assert.equal(page.byId("radar-name").textContent, "RADAR NON DISPONIBILE");
  assert.equal(page.byId("radar-note").hidden, false);
  assert.match(page.byId("radar-note").textContent, /vista troppo ampia/);
  page.map.getSize = () => ({ x: 736, y: 372 });
  page.move(7);
  page.run(5000);
  assert.equal(page.byId("radar-name").textContent, "RainViewer");
  mock.timers.reset();
});

test("con RainViewer niente scala della Protezione Civile e zone scoperte dichiarate", async () => {
  const { run, byId } = await busyPage();
  run(1000);
  assert.equal(byId("radar-name").textContent, "RainViewer");
  assert.equal(byId("radar-key").hidden, true);
  assert.equal(byId("radar-note").hidden, false);
  assert.equal(byId("radar-note").textContent, "RainViewer: zone senza copertura non indicate");
  byId("layer-radar").click({ currentTarget: byId("layer-radar") });
  assert.equal(byId("radar-note").hidden, true);
  mock.timers.reset();
});

test("con la Protezione Civile restano scala e «senza dato»", async () => {
  const { run, byId } = await busyPage({}, "dpc");
  run(1000);
  assert.equal(byId("radar-name").textContent, "Pioggia");
  assert.equal(byId("radar-key").hidden, false);
  assert.equal(byId("radar-note").hidden, true);
  mock.timers.reset();
});

test("dalla LAN si carica solo il fotogramma più recente, senza animazione", async () => {
  const { run, move, requests, byId, mostInAMinute } = await busyPage({ editable: false });
  run(120_000);
  assert.deepEqual(requests.map((r) => r.url), ["c0/{z}"]);
  assert.equal(byId("radar-name").textContent, "RainViewer");
  assert.equal(byId("radar-play").hidden, true);
  for (let i = 0; i < 40; i += 1) {
    move(i % 2 ? 7 : 6);
    run(5000);
  }
  assert.ok(requests.length > 2 && mostInAMinute() <= 15, `${mostInAMinute()} tile in un minuto`);
  mock.timers.reset();
});

test("dalla LAN una vista oltre 15 tile dice perché il radar non c'è", async () => {
  const { map, run, move, requests, byId } = await busyPage({ editable: false });
  run(120_000);
  const before = requests.length;
  map.getSize = () => ({ x: 1852, y: 960 });
  move(7);
  run(120_000);
  assert.equal(requests.length, before);
  assert.equal(byId("radar-name").textContent, "RADAR NON DISPONIBILE");
  assert.match(byId("radar-note").textContent, /vista troppo ampia/);
  mock.timers.reset();
});

test("dalla LAN i fotogrammi della Protezione Civile si animano come sempre", async () => {
  const frames = [10, 0].map((m) => ({
    time: new Date(frame(m).time), url: `/api/radar/${m}.png`, bounds: [35, 5, 48, 20],
  }));
  const reply = { provider: "dpc", frames, scale: [], old: false, max_native_zoom: 7 };
  const { map, layers, byId } = fakePage(reply);
  const { createRadar } = await import("../storm_monitor/static/js/radar.js");
  mock.timers.enable({ apis: ["setTimeout"] });
  createRadar(map).update({ radar: {}, editable: false });
  await new Promise((resolve) => setImmediate(resolve));
  for (const layer of layers) if (layer.url !== "veil") layer.fire("load");
  assert.equal(byId("radar-play").hidden, false);
  mock.timers.reset();
});

test("«setOn» riaccende il radar spento", async () => {
  const { map, byId } = fakePage({ provider: null, frames: [], scale: [], old: false, max_native_zoom: 7 });
  const { createRadar } = await import("../storm_monitor/static/js/radar.js");
  const radar = createRadar(map);
  const button = byId("layer-radar");
  button.click({ currentTarget: button });
  assert.equal(button["aria-pressed"], "false");
  radar.setOn(true);
  assert.equal(button["aria-pressed"], "true");
  assert.notEqual(byId("radar-name").textContent, "RADAR SPENTO");
});
