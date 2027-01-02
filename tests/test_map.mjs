import assert from "node:assert/strict";
import { test } from "node:test";

// Sostituto minimo di Leaflet e del DOM: ogni chiamata restituisce se stessa.
function stub(overrides = {}) {
  const proxy = new Proxy(function () {}, {
    get(_target, key) {
      if (key in overrides) return overrides[key];
      if (key === "then") return undefined;
      if (key === Symbol.toPrimitive) return () => 0;
      return proxy;
    },
    apply: () => proxy,
    construct: () => proxy,
  });
  return proxy;
}

function installBrowser() {
  const handlers = {};
  const map = stub({
    hasLayer: () => false,
    on: (type, handler) => (handlers[type] = handler),
    setView: () => handlers.zoomend?.(),
    getSize: () => ({ x: 700, y: 370 }),
  });
  globalThis.L = stub({ map: () => map });
  globalThis.document = { getElementById: () => stub(), addEventListener() {}, createElement: () => stub(), body: {} };
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
  globalThis.ResizeObserver = class {
    observe() {}
  };
  globalThis.fetch = () => new Promise(() => {});
}

test("il primo stato con QTH disegna le soglie senza errori", async () => {
  installBrowser();
  const { createMapPage } = await import("../storm_monitor/static/js/map.js");
  const page = createMapPage();
  assert.doesNotThrow(() =>
    page.update({
      server_time: new Date().toISOString(),
      night: false,
      settings: { qth_lat: 41.9, qth_lon: 12.5, attention_km: 50, alarm_km: 20 },
      quakes: [],
      lightning: { source_ok: true, strikes: [{ lat: 41.8, lon: 12.4, age: 700 }] },
      feeds: {},
    }),
  );
});

test("l'età dei fulmini ha tre fasce", async () => {
  installBrowser();
  const { strikeAge } = await import("../storm_monitor/static/js/map.js");
  assert.deepEqual([0, 599, 600, 1199, 1200, 1800].map(strikeAge), [0, 0, 1, 1, 2, 2]);
});

test("una mappa senza fulmini dice se i dati mancano o sono nascosti", async () => {
  installBrowser();
  const { strikeStatusText } = await import("../storm_monitor/static/js/map.js");
  assert.equal(strikeStatusText({ source_ok: true, strikes: [] }, true), "Fulmini");
  assert.equal(strikeStatusText({ source_ok: false, strikes: [] }, true), "FULMINI: DATI ASSENTI");
  assert.equal(strikeStatusText({ source_ok: false, strikes: [{}] }, true), "FULMINI: DATI INTERROTTI");
  assert.equal(strikeStatusText({ source_ok: false, strikes: [] }, false), "FULMINI NASCOSTI");
  const cut = { strikes: Array(500).fill({}), strikes_cut: true };
  assert.equal(strikeStatusText({ ...cut, source_ok: true }, true), "Fulmini: solo 500, prima i vicini");
  assert.equal(strikeStatusText({ ...cut, source_ok: false }, true), "FULMINI: DATI INTERROTTI, SOLO 500");
  assert.equal(strikeStatusText({ ...cut, source_ok: true }, false), "FULMINI NASCOSTI");
});

test("il nome di una città lascia libere le zone riservate", async () => {
  const { placeLabel } = await import("../storm_monitor/static/js/basemap.js");
  const city = { x: 100, y: 100, width: 60 };
  assert.equal(placeLabel(city, []).side, "right");
  const taken = { x: 110, y: 95, width: 50, height: 20 };
  assert.equal(placeLabel(city, [taken]).side, "left");
  assert.equal(placeLabel(city, [taken, { x: 60, y: 95, width: 20, height: 20 }]), null);
  // Due nomi già scritti tengono libero il proprio posto.
  assert.equal(placeLabel({ ...city, x: 90 }, [placeLabel(city, [])]).side, "left");
  assert.equal(placeLabel({ ...city, y: 160 }, [taken]).side, "right");
});

test("il rilievo è locale e si ingrandisce oltre il suo dettaglio", async () => {
  const { RELIEF_URL, RELIEF_OPTIONS } = await import("../storm_monitor/static/js/basemap.js");
  assert.equal(RELIEF_URL, "/static/basemap/relief/{z}/{x}/{y}.webp");
  assert.deepEqual(RELIEF_OPTIONS, {
    pane: "relief",
    bounds: [[30, -10], [60, 30]],
    maxNativeZoom: 8,
    maxZoom: 11,
    keepBuffer: 1,
  });
});
