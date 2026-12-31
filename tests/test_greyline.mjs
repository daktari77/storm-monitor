import assert from "node:assert/strict";
import { test } from "node:test";

import { nightOutline, subsolarPoint, sunAltitude, terminator } from "../storm_monitor/static/js/greyline.js";

const JUNE = new Date("2026-06-21T12:00:00Z");
const DECEMBER = new Date("2026-12-21T20:50:00Z");
const MARCH = new Date("2026-03-20T14:46:00Z");
const SEPTEMBER = new Date("2026-09-23T00:05:00Z");
const DATES = [JUNE, DECEMBER, MARCH, SEPTEMBER, new Date("2026-12-30T07:15:00Z")];

const near = (actual, expected, limit) =>
  assert.ok(Math.abs(actual - expected) <= limit, `${actual} dista da ${expected} più di ${limit}`);

/** Vero se il punto sta nel poligono [lat, lon][]. */
function inside(polygon, lat, lon) {
  let result = false;
  polygon.forEach(([latA, lonA], i) => {
    const [latB, lonB] = polygon.at(i - 1);
    if (lonA > lon !== lonB > lon && lat < latA + ((lon - lonA) / (lonB - lonA)) * (latB - latA)) {
      result = !result;
    }
  });
  return result;
}

test("il 21 giugno alle 12 UTC il Polo Nord è illuminato e il Polo Sud no", () => {
  assert.ok(sunAltitude(90, 0, JUNE) > 23 && sunAltitude(-90, 0, JUNE) < -23);
  const night = nightOutline(JUNE);
  assert.ok(!inside(night, 89.9, 10.5) && inside(night, -89.9, 10.5));
});

test("il 21 dicembre è il contrario", () => {
  const night = nightOutline(DECEMBER);
  assert.ok(inside(night, 89.9, 10.5) && !inside(night, -89.9, 10.5));
});

test("il Sole sta sopra i punti previsti", () => {
  // Declinazione ai solstizi ed equinozi; longitudine dall'equazione del tempo.
  const [lat, lon] = subsolarPoint(JUNE);
  near(lat, 23.44, 0.01);
  near(lon, 0.45, 0.05);
  near(subsolarPoint(DECEMBER)[0], -23.44, 0.01);
  near(subsolarPoint(MARCH)[0], 0, 0.01);
  near(subsolarPoint(SEPTEMBER)[0], 0, 0.01);
});

test("all'equinozio, e in ogni altra data, nessun valore è NaN e le longitudini sono in ordine", () => {
  for (const date of DATES) {
    const line = terminator(date);
    assert.ok(line.every(([lat, lon]) => Number.isFinite(lon) && Math.abs(lat) <= 90));
    assert.equal(line[0][1], -180);
    assert.equal(line.at(-1)[1], 180);
    assert.ok(line.every(([, lon], i) => i === 0 || lon > line[i - 1][1]));
  }
});

test("declinazione esattamente zero: la notte resta il mezzo mondo opposto al Sole", () => {
  const line = terminator(MARCH, [0, 0]);
  assert.ok(line.every(([lat]) => Number.isFinite(lat)));
  const night = nightOutline(MARCH, [0, 0]);
  assert.ok(inside(night, 40, 170.5) && inside(night, -40, -120.5));
  assert.ok(!inside(night, 40, 20.5) && !inside(night, -40, -70.5));
});

test("sulla linea il Sole è all'orizzonte", () => {
  for (const date of DATES) {
    for (const [lat, lon] of terminator(date)) near(sunAltitude(lat, lon, date), 0, 0.01);
  }
});

test("il poligono contiene i punti di notte e solo quelli", () => {
  for (const date of DATES) {
    const night = nightOutline(date);
    for (let lat = -85; lat <= 85; lat += 10) {
      for (let lon = -175.5; lon < 180; lon += 15) {
        const altitude = sunAltitude(lat, lon, date);
        if (Math.abs(altitude) < 1) continue;
        assert.equal(inside(night, lat, lon), altitude < 0, `${lat} ${lon} ${date.toISOString()}`);
      }
    }
  }
});
