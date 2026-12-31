import assert from "node:assert/strict";
import { test } from "node:test";

import {
  blackoutText,
  dayPeriod,
  fieldText,
  forecastDays,
  numberText,
} from "../storm_monitor/static/js/radio.js";
import { dataTime, localClock, utcClock } from "../storm_monitor/static/js/format.js";
import { trackPosition, trackSegments } from "../storm_monitor/static/js/track.js";

const HOUR = 3_600_000;
const T0 = new Date(2026, 11, 30, 12).getTime();
const near = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-9, `${actual} ≠ ${expected}`);

test("orologi con i secondi", () => {
  assert.equal(utcClock(Date.UTC(2026, 0, 2, 3, 4, 5, 900)), "03:04:05");
  assert.equal(localClock(new Date(2026, 0, 2, 3, 4, 5).getTime()), "03:04:05");
});

test("un valore mancante è «n.d.», mai zero", () => {
  for (const missing of [null, undefined, NaN]) assert.equal(numberText(missing), "n.d.");
  assert.equal(numberText(0), "0");
  assert.equal(numberText(3.33), "3,3");
  assert.equal(numberText(142), "142");
});

test("campo geomagnetico in parole", () => {
  assert.equal(fieldText(null), "");
  assert.equal(fieldText(3.99), "campo quieto");
  assert.equal(fieldText(4), "campo attivo");
  assert.equal(fieldText(5), "tempesta geomagnetica");
});

test("classe X: blackout radio da M1 in su, con le soglie NOAA", () => {
  const level = (xray) => blackoutText(xray).match(/R\d/)?.[0] ?? null;
  assert.equal(blackoutText(null), "");
  assert.equal(blackoutText("C9.9"), "nessun blackout radio");
  assert.equal(blackoutText("M1.0"), "blackout R1 lieve");
  const expected = { "B2.0": null, "M4.9": "R1", "M5.0": "R2", "M9.9": "R2", "X1.0": "R3", "X9.9": "R3", "X10.0": "R4", "X19.9": "R4", "X20.0": "R5", "X45.0": "R5" };
  for (const [xray, value] of Object.entries(expected)) assert.equal(level(xray), value, xray);
});

test("ora del dato: con il giorno se non è di oggi", () => {
  assert.equal(dataTime(new Date(2026, 11, 30, 9, 5), T0), "09:05");
  assert.equal(dataTime(new Date(2026, 11, 27, 9, 5), T0), "27/12 09:05");
});

test("giorno o notte al QTH; null senza posizione", () => {
  const noon = Date.UTC(2026, 5, 21, 12);
  assert.equal(dayPeriod({ qth_lat: 41.5, qth_lon: 13 }, noon), "day");
  assert.equal(dayPeriod({ qth_lat: 41.5, qth_lon: 13 }, noon + 12 * HOUR), "night");
  assert.equal(dayPeriod({ qth_lat: 0, qth_lon: 0 }, noon), "day");
  assert.equal(dayPeriod({ qth_lat: null, qth_lon: null }, noon), null);
});

test("previsione Kp: giorni locali con massimo, senza le ore passate, al più 24 barre", () => {
  const start = new Date(2026, 11, 30, 1).getTime();
  const forecast = Array.from({ length: 30 }, (_, i) => [
    new Date(start + i * 3 * HOUR).toISOString(),
    i === 9 ? 6.33 : 2,
  ]);
  const days = forecastDays(forecast, T0);
  // Alle 12 è in corso la fascia delle 10: quelle dell'1, 4 e 7 sono passate.
  assert.equal(new Date(days[0].bars[0].time).getHours(), 10);
  assert.deepEqual(days.map(({ name }) => name), ["mercoledì", "giovedì", "venerdì", "sabato"]);
  assert.deepEqual(days.map(({ bars }) => bars.length), [5, 8, 8, 3]);
  assert.deepEqual(days.map(({ max }) => max), [2, 6.33, 2, 2]);
  assert.deepEqual(forecastDays([], T0), []);
  assert.deepEqual(forecastDays(forecast, T0 + 40 * 24 * HOUR), []);
});

const point = (minutes, lat, lon) => ({ time: T0 + minutes * 60_000, lat, lon });

test("la ISS si interpola fra i punti", () => {
  const track = [point(0, 10, 20), point(1, 12, 24)];
  assert.deepEqual(trackPosition(track, T0 + 15_000), [10.5, 21]);
  assert.deepEqual(trackPosition(track, T0 + 60_000), [12, 24]);
  assert.equal(trackPosition(track, T0 - 1), null);
  assert.equal(trackPosition(track, T0 + 60_001), null);
  assert.equal(trackPosition([], T0), null);
});

test("attraverso l'antimeridiano la ISS non torna indietro sul mondo", () => {
  const track = [point(0, 0, 178), point(1, 4, -178)];
  near(trackPosition(track, T0 + 15_000)[1], 179);
  near(trackPosition(track, T0 + 45_000)[1], -179);
  const back = [point(0, 0, -179), point(1, 0, 177)];
  near(trackPosition(back, T0 + 45_000)[1], 178);
});

test("la traccia si spezza all'antimeridiano, sul bordo della mappa", () => {
  const track = [point(0, 0, 170), point(1, 2, 176), point(2, 6, -176), point(3, 8, -170)];
  assert.deepEqual(trackSegments(track, T0, T0 + 3 * 60_000), [
    [[0, 170], [2, 176], [4, 180]],
    [[4, -180], [6, -176], [8, -170]],
  ]);
});

test("la traccia comincia dalla posizione attuale e finisce dopo un'orbita", () => {
  const track = [point(0, 0, 0), point(1, 2, 4), point(2, 4, 8), point(3, 6, 12)];
  assert.deepEqual(trackSegments(track, T0 + 30_000, T0 + 150_000), [
    [[1, 2], [2, 4], [4, 8], [5, 10]],
  ]);
  assert.deepEqual(trackSegments(track, T0 + 30_000, T0 + 99 * 60_000)[0].at(-1), [6, 12]);
  assert.deepEqual(trackSegments(track, T0 + 99 * 60_000, T0 + 199 * 60_000), []);
});

// --- Pagina con dati vecchi ---

/** Pagina minima: gli elementi nascono alla prima richiesta e ricordano ciò che ricevono. */
function fakePage() {
  const create = () => {
    const classes = new Set();
    const children = new Map();
    return {
      dataset: {}, style: {}, hidden: false, textContent: "",
      classList: {
        toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)),
        contains: (name) => classes.has(name),
      },
      querySelector(selector) {
        if (!children.has(selector)) children.set(selector, create());
        return children.get(selector);
      },
      querySelectorAll: () => [],
      append() {}, replaceChildren() {}, setAttribute() {}, toggleAttribute() {}, addEventListener() {},
    };
  };
  const elements = new Map();
  const byId = (id) => elements.get(id) ?? elements.set(id, create()).get(id);
  const cell = create();
  cell.dataset = { band: "80-40", time: "day" };
  byId("page-radio").querySelectorAll = (selector) => (selector === "td[data-band]" ? [cell] : []);
  globalThis.document = { getElementById: byId, createElement: create, createElementNS: create };
  globalThis.fetch = () => new Promise(() => {});
  return { byId, cell };
}

test("i dati vecchi portano la loro ora, non quella dello scaricamento", async () => {
  const { byId, cell } = fakePage();
  const { createRadioPage } = await import("../storm_monitor/static/js/radio.js");
  const page = createRadioPage();
  const at = (hours) => new Date(T0 + hours * HOUR).toISOString();
  const feed = (stale, dataAt) => ({ updated_at: at(0), data_at: dataAt, stale, error: null });
  const state = (old) => ({
    server_time: at(0),
    settings: { qth_lat: null, qth_lon: null },
    passes: { version: 1 },
    space_weather: { sfi: 105, a_index: 6, k_index: 3, ssn: 86, xray_class: "M3.2", kp_forecast: [] },
    bands: old ? null : { "80-40": { day: "good" } },
    feeds: {
      wwv: feed(old, at(-10)), xray: feed(old, at(-2)),
      ssn: feed(old, at(-96)), kp_forecast: feed(old, at(-72)),
    },
  });

  page.update(state(false));
  for (const name of ["wwv", "xray", "ssn", "kp_forecast"]) assert.equal(byId(`${name}-old`).hidden, true);
  assert.equal(byId("radio-field").textContent, "campo quieto");
  assert.equal(cell.querySelector("span").textContent, "Buona");

  page.update(state(true));
  assert.equal(byId("wwv-old").hidden, false);
  assert.equal(byId("wwv-old").textContent, "DATI VECCHI, 02:00");
  assert.equal(byId("xray-old").textContent, "DATI VECCHI, 10:00");
  assert.equal(byId("ssn-old").textContent, "DATI VECCHI, 26/12 12:00");
  assert.equal(byId("kp_forecast-old").textContent, "DATI VECCHI, 27/12 12:00");
  assert.equal(byId("radio-sun-indices").classList.contains("old-data"), true);
  assert.equal(byId("radio-sfi").textContent, "105");
  assert.equal(byId("radio-field").textContent, "");
  assert.equal(byId("radio-blackout").textContent, "");
  assert.equal(cell.querySelector("span").textContent, "n.d.");

  const noOwnTime = state(true);
  noOwnTime.feeds.wwv.data_at = null;
  page.update(noOwnTime);
  assert.equal(byId("wwv-old").textContent, "DATI VECCHI, 12:00");
});
