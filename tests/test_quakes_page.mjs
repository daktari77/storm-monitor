import assert from "node:assert/strict";
import { test } from "node:test";

import { filterText, noticeText, quakeWhere } from "../storm_monitor/static/js/quakes.js";

const now = Date.UTC(2026, 6, 1, 12);
const quake = { distance_km: 45.4, bearing_deg: 45, time: new Date(now - 12 * 60_000).toISOString() };

test("distanza e direzione, se la posizione è nota", () => {
  assert.equal(quakeWhere(quake), "45 km NE");
  assert.equal(quakeWhere({ distance_km: 0.4, bearing_deg: 0 }), "meno di 1 km N");
  assert.equal(quakeWhere({ distance_km: null, bearing_deg: null }), "");
});

test("l'elenco dichiara il filtro", () => {
  assert.equal(filterText({ quake_min: 2, quake_km: 0 }), "24 ore, da M 2");
  assert.equal(filterText({ quake_min: 2.5, quake_km: 300 }), "24 ore, da M 2,5, entro 300 km");
});

test("l'avviso non è un preavviso", () => {
  assert.equal(noticeText(quake, now), "già avvenuto, 12 min fa, a 45 km NE");
});
