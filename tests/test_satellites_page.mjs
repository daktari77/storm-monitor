import assert from "node:assert/strict";
import { test } from "node:test";

import {
  dopplerHz,
  movingFrequencyText,
  countdownText,
  createPassLoader,
  frequencyText,
  isSamePass,
  pageCount,
  passNotice,
  polarPoint,
  positionAt,
  selectedPass,
  upcomingPasses,
} from "../storm_monitor/static/js/satellites.js";

const T0 = Date.UTC(2026, 11, 30, 12);
const MINUTE = 60_000;
const iso = (ms) => new Date(ms).toISOString();
const pass = (norad_id, startMinutes, minutes = 10, changes = {}) => ({
  norad_id,
  name: `SAT ${norad_id}`,
  rise: iso(T0 + startMinutes * MINUTE),
  set: iso(T0 + (startMinutes + minutes) * MINUTE),
  max_elevation: 40,
  track: [],
  ...changes,
});

const near = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-6, `${actual} ≠ ${expected}`);

test("azimut ed elevazione si interpolano lungo la traccia", () => {
  const track = [[T0, 100, 0, -6], [T0 + 10_000, 110, 4, 0], [T0 + 20_000, 130, 6, 2]];
  assert.deepEqual(positionAt(track, T0), { azimuth: 100, elevation: 0, speed: -6 });
  assert.deepEqual(positionAt(track, T0 + 2500), { azimuth: 102.5, elevation: 1, speed: -4.5 });
  assert.deepEqual(positionAt(track, T0 + 15_000), { azimuth: 120, elevation: 5, speed: 1 });
  assert.deepEqual(positionAt(track, T0 + 20_000), { azimuth: 130, elevation: 6, speed: 2 });
});

test("fuori dal passaggio non c'è posizione", () => {
  const track = [[T0, 100, 0], [T0 + 10_000, 110, 4]];
  assert.equal(positionAt(track, T0 - 1), null);
  assert.equal(positionAt(track, T0 + 10_001), null);
  assert.equal(positionAt([], T0), null);
});

test("attraverso il nord l'azimut prende la via breve", () => {
  const track = [[T0, 350, 10], [T0 + 10_000, 10, 10]];
  near(positionAt(track, T0 + 2500).azimuth, 355);
  near(positionAt(track, T0 + 7500).azimuth, 5);
  const back = [[T0, 10, 10], [T0 + 10_000, 350, 10]];
  near(positionAt(back, T0 + 7500).azimuth, 355);
});

test("nel grafico polare il nord è in alto e l'est a destra", () => {
  const at = (azimuth, elevation) => {
    const { x, y } = polarPoint(azimuth, elevation, 100);
    return [Math.round(x), Math.round(y)].map((v) => v + 0);
  };
  assert.deepEqual(at(0, 0), [0, -100]);
  assert.deepEqual(at(90, 0), [100, 0]);
  assert.deepEqual(at(180, 0), [0, 100]);
  assert.deepEqual(at(270, 0), [-100, 0]);
  assert.deepEqual(at(123, 90), [0, 0]);
  assert.deepEqual(at(90, 45), [50, 0]);
  assert.deepEqual(at(90, -0.1), [100, 0]);
});

test("conto alla rovescia", () => {
  assert.equal(countdownText(65_000), "1:05");
  assert.equal(countdownText(64_001), "1:05");
  assert.equal(countdownText(3_661_000), "1:01:01");
  assert.equal(countdownText(0), "0:00");
  assert.equal(countdownText(-500), "0:00");
});

test("frequenze in MHz, in kHz esatti", () => {
  assert.equal(frequencyText(145_800_000), "145,800");
  assert.equal(frequencyText(437_812_500), "437,8125");
  assert.equal(frequencyText(10_489_540_000), "10489,540");
  assert.equal(frequencyText(null), "–");
});

test("i passaggi finiti spariscono, quello in corso resta", () => {
  const passes = [pass(1, -20), pass(2, -5), pass(3, 30)];
  assert.deepEqual(upcomingPasses(passes, T0).map((p) => p.norad_id), [2, 3]);
});

test("un ricalcolo sposta di poco il sorgere: il passaggio è lo stesso", () => {
  const shifted = { ...pass(1, 0), rise: iso(T0 + 4000) };
  assert.ok(isSamePass(pass(1, 0), shifted));
  assert.ok(!isSamePass(pass(1, 0), pass(1, 92)));
  assert.ok(!isSamePass(pass(1, 0), pass(2, 0)));
  assert.ok(!isSamePass(pass(1, 0), null));
});

test("è scelto il prossimo passaggio, o quello toccato finché dura", () => {
  const passes = [pass(1, 10), pass(2, 30)];
  assert.equal(selectedPass(passes, null).norad_id, 1);
  assert.equal(selectedPass(passes, pass(2, 30)).norad_id, 2);
  assert.equal(selectedPass(passes, pass(3, 5)).norad_id, 1);
  assert.equal(selectedPass([], pass(3, 5)), null);
});

test("l'avviso compare 5 minuti prima e sparisce quando il passaggio inizia", () => {
  const passes = [pass(1, 10)];
  assert.equal(passNotice(passes, T0 + 4 * MINUTE, []), null);
  assert.equal(passNotice(passes, T0 + 5 * MINUTE, []).norad_id, 1);
  assert.equal(passNotice(passes, T0 + 10 * MINUTE - 1, []).norad_id, 1);
  assert.equal(passNotice(passes, T0 + 10 * MINUTE, []), null);
});

test("un avviso chiuso non torna, nemmeno dopo un ricalcolo; gli altri sì", () => {
  const closed = [pass(1, 3)];
  const recomputed = { ...pass(1, 3), rise: iso(T0 + 3 * MINUTE + 1500) };
  assert.equal(passNotice([recomputed], T0, closed), null);
  assert.equal(passNotice([recomputed, pass(2, 4)], T0, closed).norad_id, 2);
  assert.equal(passNotice([pass(1, 95)], T0 + 91 * MINUTE, closed).norad_id, 1);
});

test("pagine di un elenco", () => {
  assert.equal(pageCount(0, 15), 1);
  assert.equal(pageCount(15, 15), 1);
  assert.equal(pageCount(16, 15), 2);
});

/** Una pagina finta: `now` è lo stato corrente, ogni richiesta resta in attesa di risposta. */
function loaderBench() {
  const bench = { now: { place: "JN61", version: 1 }, requests: [], accepted: [] };
  bench.load = createPassLoader({
    place: () => bench.now.place,
    key: () => JSON.stringify(bench.now),
    request: () => new Promise((resolve, reject) => bench.requests.push({ resolve, reject })),
    accept: (reply) => bench.accepted.push(reply),
  });
  return bench;
}
const settle = () => new Promise((resolve) => setImmediate(resolve));

test("una risposta partita prima di un cambio di posizione si scarta e si richiede", async () => {
  const bench = loaderBench();
  bench.load();
  bench.now = { place: "JN45", version: 1 };
  bench.load();
  assert.equal(bench.requests.length, 1);
  bench.requests[0].resolve("passaggi di JN61");
  await settle();
  assert.deepEqual(bench.accepted, []);
  bench.requests[1].resolve("passaggi di JN45");
  await settle();
  assert.deepEqual(bench.accepted, ["passaggi di JN45"]);
  bench.load();
  assert.equal(bench.requests.length, 2);
});

test("una versione nuova durante la richiesta mostra la risposta e ne chiede un'altra", async () => {
  const bench = loaderBench();
  bench.load();
  bench.now = { place: "JN61", version: 2 };
  bench.requests[0].resolve("versione 1");
  await settle();
  assert.deepEqual(bench.accepted, ["versione 1"]);
  bench.requests[1].resolve("versione 2");
  await settle();
  assert.deepEqual(bench.accepted, ["versione 1", "versione 2"]);
});

test("dopo un errore si riprova alla chiamata successiva", async () => {
  const bench = loaderBench();
  bench.load();
  bench.requests[0].reject(new Error("rete"));
  await settle();
  assert.equal(bench.requests.length, 1);
  bench.load();
  bench.requests[1].resolve("passaggi");
  await settle();
  assert.deepEqual(bench.accepted, ["passaggi"]);
});

test("la discesa si corregge con il Doppler", () => {
  assert.equal(movingFrequencyText(dopplerHz(437_800_000, 0)), "437,8000");
  // A 7 km/s in avvicinamento si sente circa 10 kHz più in alto.
  assert.equal(movingFrequencyText(dopplerHz(437_800_000, -7)), "437,8102");
  assert.equal(movingFrequencyText(dopplerHz(437_800_000, 7)), "437,7898");
  assert.equal(movingFrequencyText(dopplerHz(null, 7)), "–");
  assert.equal(movingFrequencyText(15_003_400_000), "15003,400");
});
