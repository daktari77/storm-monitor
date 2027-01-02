import assert from "node:assert/strict";
import { test } from "node:test";

import {
  currentText,
  forecastColumns,
  missingText,
  rainText,
} from "../storm_monitor/static/js/forecast.js";

const hour = (start, changes = {}) => ({
  start: new Date(2026, 6, 1, start).toISOString(),
  storm: false,
  gust_kmh: 20,
  rain_mm: 0,
  temperature_c: 21.4,
  wind_kmh: 12,
  wind_deg: 315,
  ...changes,
});

test("il giorno dopo comincia a mezzanotte, non alla prima colonna", () => {
  const columns = forecastColumns([22, 23, 24, 25].map((start) => hour(start)));
  assert.deepEqual(columns.map((c) => c.hour), ["22", "23", "0", "1"]);
  assert.deepEqual(columns.map((c) => c.tomorrow), [false, false, true, false]);
  assert.equal(forecastColumns([hour(0), hour(1)])[0].tomorrow, false);
});

test("raffiche forti e pioggia si distinguono", () => {
  const [calm, windy] = forecastColumns([
    hour(1, { gust_kmh: 49 }),
    hour(2, { gust_kmh: 50, rain_mm: 0.1, storm: true }),
  ]);
  assert.deepEqual([calm.windy, calm.wet, calm.storm], [false, false, false]);
  assert.deepEqual([windy.windy, windy.wet, windy.storm], [true, true, true]);
});

test("millimetri di pioggia", () => {
  assert.deepEqual([null, 0, 0.1, 2, 9.94, 9.96, 12.4].map(rainText), ["–", "0", "0,1", "2,0", "9,9", "10", "12"]);
});

test("condizioni di adesso", () => {
  assert.equal(currentText(hour(1)), "Ora 21 °C, vento 12 da NO, raffiche 20 km/h");
  assert.equal(
    currentText(hour(1, { temperature_c: -0.4, wind_kmh: 0, gust_kmh: 3 })),
    "Ora 0 °C, vento 0, raffiche 3 km/h",
  );
});

test("senza dati lo dice, con l'ora degli ultimi", () => {
  const at = new Date(2026, 6, 1, 9, 5).toISOString();
  assert.equal(missingText({ updated_at: at }), "Previsione non disponibile, ultimi dati delle 09:05");
  assert.equal(missingText({ updated_at: null }), "Previsione non disponibile");
});
