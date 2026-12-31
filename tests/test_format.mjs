import assert from "node:assert/strict";
import { test } from "node:test";

import {
  ageText,
  feedStatus,
  outlookText,
  parseCoordinate,
  pressureLabel,
  airLevelText,
  amountText,
  quakeDataStatus,
  shiftTime,
  feedTime,
} from "../storm_monitor/static/js/format.js";

test("età in parole", () => {
  assert.equal(ageText(20_000), "adesso");
  assert.equal(ageText(5 * 60_000), "5 min fa");
  assert.equal(ageText(125 * 60_000), "2 h fa");
  assert.equal(ageText(-5000), "adesso");
});

test("coordinate con virgola o punto, dentro i limiti", () => {
  assert.equal(parseCoordinate("41,5", 90), 41.5);
  assert.equal(parseCoordinate("-12.25", 180), -12.25);
  for (const bad of ["", "-", "91", "4,1,2", "1e1", "abc"]) {
    assert.equal(parseCoordinate(bad, 90), null);
  }
});

test("l'orario scorre attorno a mezzanotte", () => {
  assert.equal(shiftTime("23:30", 30), "00:00");
  assert.equal(shiftTime("00:00", -30), "23:30");
});

test("stato di una fonte: errore e vecchiaia sono scritti", () => {
  const updated_at = "2026-12-29T12:00:00+00:00";
  assert.equal(feedStatus({ updated_at, stale: false, error: null }), "OK");
  assert.equal(feedStatus({ updated_at, stale: true, error: null }), "VECCHIO");
  assert.equal(feedStatus({ updated_at: null, stale: true, error: null }), "IN ATTESA");
  assert.equal(
    feedStatus({ updated_at, stale: false, error: "tempo scaduto" }),
    "ERRORE: tempo scaduto",
  );
  assert.equal(
    feedStatus({ updated_at, stale: true, error: "tempo scaduto" }),
    "VECCHIO, tempo scaduto",
  );
});

test("terremoti: dati assenti, parziali, vecchi e buoni sono distinti", () => {
  const good = { updated_at: "2026-12-29T12:00:00+00:00", stale: false, error: null };
  const old = { ...good, stale: true };
  const never = { updated_at: null, stale: true, error: null };
  assert.equal(quakeDataStatus({ ingv: never, usgs: never }).kind, "missing");
  assert.equal(quakeDataStatus({ ingv: good, usgs: never }).kind, "partial");
  assert.equal(quakeDataStatus({ ingv: good, usgs: old }).kind, "stale");
  assert.equal(quakeDataStatus({ ingv: good, usgs: good }).kind, "ok");
  assert.equal(quakeDataStatus({}).kind, "missing");
});

test("l'ora di una fonte vecchia è quella del dato, non dello scaricamento", () => {
  const now = new Date(2026, 11, 30, 12, 0).getTime();
  const at = (day, hour) => new Date(2026, 11, day, hour, 5).toISOString();
  const feed = { updated_at: at(30, 11), data_at: at(29, 18), stale: true, error: null };
  assert.equal(feedTime(feed, now), "29/12 18:05");
  assert.equal(feedTime({ ...feed, data_at: at(30, 8) }, now), "08:05");
  assert.equal(feedTime({ ...feed, data_at: null }, now), "11:05");
  assert.equal(feedTime({ ...feed, stale: false }, now), "11:05");
  assert.equal(feedTime({ updated_at: null, data_at: null, stale: true, error: null }, now), "mai");
});

test("previsioni solo quando c'è un rischio", () => {
  const at = (hour) => new Date(2026, 6, 1, hour).toISOString();
  const now = new Date(2026, 6, 1, 14, 20).getTime();
  const none = { storm_from: null, gust_from: null, gust_kmh: null };
  assert.equal(outlookText(null, now), "");
  assert.equal(outlookText(none, now), "");
  assert.equal(outlookText({ ...none, storm_from: at(16) }, now), "Temporali possibili dalle 16");
  assert.equal(outlookText({ ...none, storm_from: at(14) }, now), "Temporali possibili già ora");
  assert.equal(
    outlookText({ storm_from: at(16), gust_from: at(18), gust_kmh: 72 }, now),
    "Temporali possibili dalle 16, raffiche a 72 km/h dalle 18",
  );
  // Prima raffica e massimo hanno ognuno la propria ora.
  const rising = { ...none, gust_from: at(14), gust_kmh: 51, peak_from: at(22), peak_kmh: 100 };
  assert.equal(outlookText(rising, now), "Raffiche da 51 km/h già ora, fino a 100 alle 22");
  assert.equal(
    outlookText({ ...rising, storm_from: at(16) }, now),
    "Temporali possibili dalle 16, raffiche già ora, 100 km/h alle 22",
  );
});

test("la qualità dell'aria ha un giudizio e concentrazioni leggibili", () => {
  assert.equal(airLevelText("very_poor"), "pessima");
  assert.equal(amountText(8.44), "8,4 µg/m³");
  assert.equal(amountText(151.2), "151 µg/m³");
  assert.equal(amountText(null), "n.d.");
});

test("la pressione è descritta anche a parole", () => {
  assert.equal(pressureLabel({ hpa: 1021.4, trend: "falling" }), "Pressione 1021 hPa, in diminuzione");
});
