import assert from "node:assert/strict";
import { mock, test } from "node:test";

import {
  connectionState,
  firstPage,
  homePage,
  lostWatch,
  reconnectDelayMs,
} from "../storm_monitor/static/js/main.js";

test("connessione persa dopo 15 s", () => {
  assert.equal(connectionState(0, 14999), "ok");
  assert.equal(connectionState(0, 15001), "lost");
});

test("l'attesa per riconnettersi cresce fino a 10 s", () => {
  const delays = [0, 1, 2, 3, 4, 50].map(reconnectDelayMs);
  assert.deepEqual(delays, [1000, 2000, 4000, 8000, 10000, 10000]);
});

test("senza QTH si apre Impostazioni, ma solo sul monitor", () => {
  const state = (qth_lat, editable) => ({ editable, settings: { qth_lat } });
  assert.equal(homePage(null), "map");
  assert.equal(homePage(state(null, true)), "settings");
  assert.equal(homePage(state(null, false)), "map");
  assert.equal(homePage(state(0, true)), "map");
});

test("la perdita di collegamento si segnala appena passati 15 s", () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  let calls = 0;
  const rearm = lostWatch(() => (calls += 1));
  rearm();
  mock.timers.tick(10_000);
  rearm();
  mock.timers.tick(15_000);
  assert.equal(calls, 0);
  mock.timers.tick(100);
  assert.equal(calls, 1);
  mock.timers.reset();
});

test("il primo stato non sposta chi ha già aperto un'altra pagina", () => {
  const state = (qth_lat, editable = true) => ({ editable, settings: { qth_lat } });
  assert.equal(firstPage(state(41.9), "satellites"), null);
  assert.equal(firstPage(state(41.9), "map"), null);
  assert.equal(firstPage(state(null), "satellites"), "settings");
  assert.equal(firstPage(state(null), "map"), "settings");
  assert.equal(firstPage(state(null, false), "radio"), null);
});
