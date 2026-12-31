import assert from "node:assert/strict";
import { test } from "node:test";

import { climbText, planeName, planeShape, planesStatus, shownPlane } from "../storm_monitor/static/js/planes.js";

test("il nome è il volo, poi le marche, poi il codice", () => {
  assert.equal(planeName({ flight: "ITY1", registration: "I-ABCD", hex: "4ca" }), "ITY1");
  assert.equal(planeName({ flight: null, registration: "I-ABCD", hex: "4ca" }), "I-ABCD");
  assert.equal(planeName({ flight: null, registration: null, hex: "4ca" }), "4CA");
});

test("salita e discesa", () => {
  assert.equal(climbText(null), "n.d.");
  assert.equal(climbText(-1), "in quota");
  assert.equal(climbText(8.2), "sale, 8 m/s");
  assert.equal(climbText(-15.2), "scende, 15 m/s");
});

test("la sagoma punta nella direzione della rotta", () => {
  const [x, y] = planeShape(90)[0];
  assert.ok(Math.abs(x - 13) < 1e-9 && Math.abs(y) < 1e-9);
});

test("si mostra l'aereo scelto, altrimenti il più vicino", () => {
  const planes = [{ hex: "a", distance_km: 50 }, { hex: "b", distance_km: 10 }];
  assert.equal(shownPlane(planes, "a").hex, "a");
  assert.equal(shownPlane(planes, "uscito").hex, "b");
  assert.equal(shownPlane([], "a"), null);
});

test("un errore non sembra un cielo vuoto", () => {
  assert.equal(planesStatus({ status: "error", aircraft: [] }), "AEREI: DATI ASSENTI");
  assert.match(planesStatus({ status: "ready", updated_at: "2026-12-30T12:00:00Z", aircraft: [] }), /^0 aerei/);
});
