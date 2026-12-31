import assert from "node:assert/strict";
import { test } from "node:test";

import { latLonToLocator, locatorToLatLon } from "../storm_monitor/static/js/locator.js";

const near = (actual, expected, tolerance) =>
  assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} != ${expected}`);

// Stessi valori di tests/test_geo.py.
test("da locator a coordinate", () => {
  assert.deepEqual(locatorToLatLon("JN61"), { lat: 41.5, lon: 13 });
  const point = locatorToLatLon("jn61fv");
  near(point.lat, 41.8958, 1e-3);
  near(point.lon, 12.4583, 1e-3);
});

test("da coordinate a locator", () => {
  assert.equal(latLonToLocator(41.8958, 12.4583), "JN61fv");
});

test("i bordi del mondo danno locator validi", () => {
  for (const [lat, lon] of [[90, 180], [-90, -180], [0, 180], [90, -180], [-90, 179.99999]]) {
    const locator = latLonToLocator(lat, lon);
    assert.ok(locatorToLatLon(locator), locator);
  }
});

for (const bad of ["", "JN6", "ZZ99", "JN61zz", "1234"]) {
  test(`locator non valido: «${bad}»`, () => assert.equal(locatorToLatLon(bad), null));
}
