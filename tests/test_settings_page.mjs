import assert from "node:assert/strict";
import { test } from "node:test";

import { locatorToLatLon } from "../storm_monitor/static/js/locator.js";
import { nextDistance, positionLabel } from "../storm_monitor/static/js/settings.js";

const at = ({ lat, lon }) => ({ qth_lat: lat, qth_lon: lon });
const square = (locator) => ({ locator, note: "centro del quadrato" });

test("il centro di un quadrato di 4 caratteri non finge una posizione precisa", () => {
  // Vale anche dopo un ricaricamento: contano solo le coordinate.
  assert.deepEqual(positionLabel({ qth_lat: 41.5, qth_lon: 13 }, "JN61mm"), square("JN61"));
  for (const locator of ["AA00", "FF46", "RR99", "IO91"]) {
    assert.deepEqual(positionLabel(at(locatorToLatLon(locator)), `${locator}mm`), square(locator));
  }
  // Appena scritto, il server non ha ancora mandato il suo locator.
  assert.deepEqual(positionLabel({ qth_lat: 41.5, qth_lon: 13 }, null), square("JN61"));
  const inexact = { qth_lat: 41.5 + 1e-12, qth_lon: 13 - 1e-12 };
  assert.deepEqual(positionLabel(inexact, "JN61lm"), square("JN61"));
});

test("un locator di 6 caratteri resta intero, anche accanto al centro", () => {
  for (const locator of ["JN61fv", "JN61mm", "JN61lm", "JN61ml", "JN61ll"]) {
    const position = at(locatorToLatLon(locator));
    assert.deepEqual(positionLabel(position, locator), { locator, note: "" });
  }
});

test("dalla LAN la posizione è arrotondata: non si dice che è il centro", () => {
  assert.deepEqual(positionLabel({ qth_lat: 41.5, qth_lon: 13 }, "JN61"), {
    locator: "JN61",
    note: "",
  });
});

test("la distanza dei terremoti arriva fino a «tutti»", () => {
  assert.deepEqual([100, 300, 2000, 0].map((km) => nextDistance(km, 1)), [200, 500, 0, 0]);
  assert.deepEqual([0, 200, 100, 250].map((km) => nextDistance(km, -1)), [2000, 100, 100, 200]);
});
