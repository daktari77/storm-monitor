import assert from "node:assert/strict";
import { mock, test } from "node:test";

/** Oggetto che accetta qualsiasi uso: sta al posto di Leaflet e dei contesti grafici. */
function anything(overrides = {}) {
  const proxy = new Proxy(function () {}, {
    get(_target, key) {
      if (key in overrides) return overrides[key];
      if (key === "then") return undefined;
      if (key === Symbol.toPrimitive) return () => 0;
      if (key === Symbol.iterator) return [][Symbol.iterator];
      return proxy;
    },
    apply: () => proxy,
    construct: () => proxy,
    set: () => true,
  });
  return proxy;
}

let copies = 0;

/** Avvia main.js su una pagina finta, con orologio, WebSocket e timer controllati. */
async function startApp({ leaflet = true } = {}) {
  mock.timers.reset();
  mock.restoreAll();
  mock.timers.enable({ apis: ["setTimeout", "setInterval"] });
  const errors = mock.method(console, "error", () => {});
  const clock = { now: 0 };
  mock.method(performance, "now", () => clock.now);

  const element = (id = "") => {
    const attributes = new Map([["aria-pressed", "true"]]);
    const classes = new Set();
    return {
      id, dataset: {}, style: {}, hidden: false, textContent: "", children: [],
      classList: {
        add: (name) => classes.add(name),
        remove: (name) => classes.delete(name),
        contains: (name) => classes.has(name),
        toggle: (name, on = !classes.has(name)) => (on ? classes.add(name) : classes.delete(name)),
      },
      getAttribute: (name) => attributes.get(name) ?? null,
      setAttribute: (name, value) => attributes.set(name, value),
      removeAttribute: (name) => attributes.delete(name),
      toggleAttribute() {},
      addEventListener(type, handler) { this[`on-${type}`] = handler; },
      append(...items) { this.children.push(...items); },
      replaceChildren() {},
      querySelector: () => element(),
      querySelectorAll: () => [],
      getContext: () => anything(),
      getBoundingClientRect: () => ({ x: 0, y: 0, width: 700, height: 370 }),
    };
  };
  const elements = new Map();
  const byId = (id) => elements.get(id) ?? elements.set(id, element(id)).get(id);
  const nav = ["map", "planes", "satellites", "radio", "settings"].map((page) =>
    Object.assign(element(), { dataset: { page } }),
  );
  const documentHandlers = {};
  globalThis.document = {
    getElementById: byId,
    createElement: () => element(),
    createElementNS: () => element(),
    querySelectorAll: () => nav,
    addEventListener: (type, handler) => (documentHandlers[type] = handler),
    body: element(),
  };
  const views = [];
  const mapHandlers = {};
  const map = anything({
    hasLayer: () => false,
    on: (type, handler) => (mapHandlers[type] = handler),
    setView: (center, zoom) => views.push([center, zoom]),
    getSize: () => ({ x: 700, y: 370 }),
    getBoundsZoom: () => 7.5,
  });
  globalThis.L = leaflet ? anything({ map: () => map }) : undefined;
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
  globalThis.ResizeObserver = class { observe() {} };
  globalThis.fetch = () => new Promise(() => {});
  globalThis.location = { protocol: "http:", host: "localhost:8080" };
  const sockets = [];
  globalThis.WebSocket = class {
    static CLOSED = 3;
    constructor() { sockets.push(this); }
    close() {}
  };

  const { registerPage } = await import(`../storm_monitor/static/js/main.js?copia=${(copies += 1)}`);
  const lightning = {
    display: "clear", level: 0, source_ok: true, drill: false, drill_alarm: null, strikes: [],
    observing_left_s: 0, id: null, silenced: false,
    last_distance_km: null, last_bearing_deg: null, last_age_s: null,
    sound: { problem: null }, notifications: { configured: false, last_error: null },
  };
  return {
    byId, clock, errors, views, sockets, registerPage, mapHandlers,
    receive(changes = {}) {
      sockets.at(-1).onmessage({
        data: JSON.stringify({
          server_time: "2026-12-30T12:00:00Z", editable: true, night: false, clock_synced: true,
          settings: { qth_lat: 41.5, qth_lon: 13.5, attention_km: 50, alarm_km: 20, air_limit: 60, quake_min: 2, quake_km: 0, satellites: [] },
          quakes: [], feeds: {}, radar: {}, passes: {}, space_weather: {}, bands: null,
          ...changes,
          lightning: { ...lightning, ...changes.lightning },
        }),
      });
    },
    /** Passa il tempo senza tocchi, con uno stato ogni 5 secondi. */
    idle(seconds, changes) {
      for (let i = 0; i < seconds; i += 5) {
        clock.now += 5000;
        this.receive(changes);
        mock.timers.tick(1000);
      }
    },
    touch: () => documentHandlers.pointerdown(),
    open: (name) => nav.find((b) => b.dataset.page === name)["on-click"](),
    pressed: (id) => byId(id).getAttribute("aria-pressed"),
    broken: (name) => byId(`page-${name}`).classList.contains("broken"),
    stop() {
      mock.timers.reset();
      mock.restoreAll();
      delete globalThis.document;
    },
  };
}

const ALARM = {
  display: "alarm", level: 2, id: "a1",
  last_distance_km: 12, last_bearing_deg: 90, last_age_s: 5,
};

test("una pagina che non si crea non ferma collegamento e allarme", async () => {
  const app = await startApp({ leaflet: false });
  try {
    assert.equal(app.sockets.length, 1);
    assert.equal(app.broken("map"), true);
    assert.equal(app.byId("page-map").children.at(-1).textContent, "Pagina non disponibile");
    assert.ok(app.errors.mock.calls.length > 0);
    app.receive({ lightning: ALARM });
    assert.equal(app.byId("alarm").hidden, false);
    assert.equal(app.byId("alarm-title").textContent, "ALLARME FULMINI");
    // Anche il ritorno automatico e la navigazione passano dalla pagina rotta.
    app.open("radio");
    app.idle(130, { lightning: ALARM });
    assert.equal(app.byId("page-map").hidden, false);
    assert.equal(app.byId("page-radio").hidden, true);
  } finally {
    app.stop();
  }
});

test("una pagina rotta durante l'aggiornamento lo dice e poi si riprende", async () => {
  const app = await startApp();
  try {
    let fault = true;
    const fail = () => {
      if (fault) throw new Error("guasto");
    };
    app.registerPage("radio", { show: fail, update: fail, tick: fail });
    app.receive({ lightning: ALARM });
    assert.equal(app.broken("radio"), true);
    assert.equal(app.byId("alarm").hidden, false);
    app.open("radio");
    assert.equal(app.byId("page-radio").hidden, false);
    fault = false;
    app.open("radio");
    app.receive();
    assert.equal(app.broken("radio"), false);
  } finally {
    app.stop();
  }
});

test("dopo 2 minuti la mappa torna sul QTH con tutti i livelli accesi", async () => {
  const app = await startApp();
  try {
    app.receive();
    const home = app.views.at(-1);
    assert.deepEqual(home, [[41.5, 13.5], 7.5]);
    const layers = ["layer-radar", "layer-lightning", "layer-quakes"];
    for (const id of layers) {
      const button = app.byId(id);
      button["on-click"]({ currentTarget: button });
      assert.equal(app.pressed(id), "false");
    }
    app.touch();
    const before = app.views.length;
    app.idle(115);
    assert.equal(app.views.length, before);
    assert.equal(app.pressed("layer-radar"), "false");
    app.idle(10);
    assert.deepEqual(app.views.slice(before), [home]);
    for (const id of layers) assert.equal(app.pressed(id), "true");
  } finally {
    app.stop();
  }
});

test("durante una prova dell'allarme la mappa non si sposta, dopo sì", async () => {
  const app = await startApp();
  try {
    app.receive();
    const before = app.views.length;
    const drill = { drill: true, drill_alarm: { ...ALARM, id: "p1", silenced: false } };
    app.idle(140, { lightning: drill });
    assert.equal(app.views.length, before);
    app.idle(5);
    assert.equal(app.views.length, before + 1);
  } finally {
    app.stop();
  }
});

test("il ritorno automatico chiude la scelta del punto prima di centrare", async () => {
  const app = await startApp();
  try {
    app.receive();
    const { createMapPage } = await import("../storm_monitor/static/js/map.js");
    const page = createMapPage();
    app.registerPage("map", page);
    app.receive();
    const before = app.views.length;
    let result = "in corso";
    page.pickPoint().then((point) => (result = point));
    page.reset();
    assert.equal(app.views.length, before);
    app.idle(125);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(result, undefined);
    assert.equal(app.views.length, before + 1);
  } finally {
    app.stop();
  }
});

test("l'aria si evidenzia solo oltre la soglia scelta", async () => {
  const app = await startApp();
  const air = (aqi) => ({
    aqi, level: "moderate", pm2_5: 12.9, pm10: 17.8, nitrogen_dioxide: 8, ozone: 61,
    time: "2026-12-30T12:00:00Z",
  });
  try {
    for (const [aqi, over] of [[60, false], [61, true], [60, false]]) {
      app.receive({ air: air(aqi) });
      assert.equal(app.byId("air").classList.contains("over"), over);
      assert.equal(app.byId("air-over").hidden, !over);
    }
    app.receive({ air: air(61) });
    assert.equal(app.byId("air-over").textContent, "Oltre la tua soglia di 60");
  } finally {
    app.stop();
  }
});

test("la qualità dell'aria si apre al tocco e lascia il posto ai fulmini", async () => {
  const app = await startApp();
  const air = {
    aqi: 40, level: "fair", pm2_5: 12.9, pm10: 17.8, nitrogen_dioxide: null, ozone: 61,
    time: "2026-12-30T12:00:00Z",
  };
  try {
    app.receive({ air });
    assert.equal(app.byId("air").hidden, false);
    assert.equal(app.byId("air-level").textContent, "discreta");
    app.byId("air-box").hidden = true;
    app.byId("air")["on-click"]();
    assert.equal(app.byId("air-box").hidden, false);
    app.receive({ air, lightning: { ...ALARM, display: "attention", level: 1 } });
    assert.equal(app.byId("air").hidden, true);
    assert.equal(app.byId("air-box").hidden, true);
    app.receive({ air: null });
    assert.equal(app.byId("air").hidden, true);
  } finally {
    app.stop();
  }
});

test("il livello dell'aria sostituisce la pioggia e si chiude con i fulmini vicini", async () => {
  const app = await startApp();
  const air_map = {
    time: "2026-12-30T12:00:00Z", url: "/api/air/1.png", bounds: [36, 6, 47.9, 19], scale: [[0, "#2ec4b6"]],
  };
  const press = (id) => app.byId(id)["on-click"]({ currentTarget: app.byId(id) });
  const pressed = () => [app.pressed("layer-air"), app.pressed("layer-radar")];
  try {
    app.receive({ air_map });
    press("layer-air");
    assert.deepEqual(pressed(), ["true", "false"]);
    assert.equal(app.byId("radar-box").hidden, true);
    press("layer-radar");
    assert.deepEqual(pressed(), ["false", "true"]);
    press("layer-air");
    app.receive({ air_map, lightning: { ...ALARM, display: "attention", level: 1 } });
    assert.deepEqual(pressed(), ["false", "true"]);
    assert.equal(app.byId("layer-air").hidden, true);
    app.receive({ air_map });
    assert.equal(app.byId("layer-air").hidden, false);
    assert.deepEqual(pressed(), ["false", "true"]);
  } finally {
    app.stop();
  }
});

test("un'immagine dell'aria non caricata è segnalata e richiesta di nuovo", async () => {
  const app = await startApp();
  const images = [];
  globalThis.L = anything({
    imageOverlay: (url) => {
      const image = { url, on: (handlers) => Object.assign(image, handlers), addTo() {}, remove() { this.removed = true; } };
      images.push(image);
      return image;
    },
  });
  const air_map = {
    time: "2026-12-30T12:00:00Z", url: "/api/air/1.png", bounds: [36, 6, 47.9, 19], scale: [[0, "#2ec4b6"]],
  };
  const shown = () => [app.byId("air-map-name").textContent, app.byId("air-key").hidden];
  const missing = ["ARIA: DATI ASSENTI", true];
  try {
    app.receive({ air_map });
    app.byId("layer-air")["on-click"]({ currentTarget: app.byId("layer-air") });
    assert.equal(images.length, 1);
    images[0].error();
    assert.equal(images[0].removed, true);
    assert.deepEqual(shown(), missing);
    assert.equal(app.byId("air-map-time").textContent, "");
    assert.equal(images.length, 1);
    app.receive({ air_map });
    assert.equal(images.length, 2);
    assert.deepEqual(shown(), missing);
    // Un avviso in ritardo dell'immagine tolta non tocca quella nuova.
    images[1].load();
    images[0].error();
    assert.deepEqual(shown(), ["Qualità dell'aria, stima", false]);
    app.receive({ air_map });
    assert.equal(images.length, 2);
  } finally {
    app.stop();
  }
});

test("l'allerta meteo è scritta a parole e lascia il posto ai fulmini", async () => {
  const app = await startApp();
  const days = { storms: "orange", hydraulic: null, hydrogeological: "none" };
  const weather_alert = { level: "orange", zone: "Bacini di Roma", issued: "2027-01-02T15:54", today: days, tomorrow: null };
  try {
    app.receive({ weather_alert });
    assert.equal(app.byId("warning").hidden, false);
    assert.equal(app.byId("warning-level").textContent, "ARANCIONE");
    assert.equal(app.byId("warning-today-hydraulic").textContent, "n.d.");
    assert.equal(app.byId("warning-tomorrow-storms").textContent, "n.d.");
    assert.match(app.byId("warning-note").textContent, /02\/01 alle 15:54/);
    app.byId("warning-box").hidden = true;
    app.byId("warning")["on-click"]();
    assert.equal(app.byId("warning-box").hidden, false);
    app.receive({ weather_alert, lightning: { ...ALARM, display: "attention", level: 1 } });
    assert.equal(app.byId("warning").hidden, true);
    assert.equal(app.byId("warning-box").hidden, true);
    app.receive({ weather_alert: { level: null } });
    assert.equal(app.byId("warning-level").textContent, "n.d.");
    for (const none of [null, { ...weather_alert, level: "none" }]) {
      app.receive({ weather_alert: none });
      assert.equal(app.byId("warning").hidden, true);
    }
  } finally {
    app.stop();
  }
});
