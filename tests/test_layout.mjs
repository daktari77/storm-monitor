import assert from "node:assert/strict";
import { test } from "node:test";

import { layoutProblems } from "../tools/check_layout.mjs";

let count = 0;
/** Riquadro inventato: [x, y, larghezza, altezza] e ciò che cambia. */
const box = (name, [x, y, width, height], changes = {}) => ({
  id: ++count,
  name,
  role: "target",
  x,
  y,
  width,
  height,
  layer: 0,
  parents: [],
  clip: null,
  avoid: ["target", "text"],
  cover: false,
  ...changes,
});
const text = (name, rect, changes) => box(name, rect, { role: "text", avoid: [], ...changes });

test("bersagli affiancati da 60 px vanno bene", () => {
  const boxes = [box("A", [0, 0, 60, 60]), box("B", [60, 0, 60, 60]), box("C", [964, 540, 60, 60])];
  assert.deepEqual(layoutProblems(boxes), []);
});

test("un bersaglio sotto 60 px in larghezza o altezza si segnala, un testo no", () => {
  assert.deepEqual(layoutProblems([box("A", [0, 0, 48, 60])]), ["«A» è troppo piccolo: 48×60"]);
  assert.deepEqual(layoutProblems([box("A", [0, 0, 60, 59])]), ["«A» è troppo piccolo: 60×59"]);
  assert.deepEqual(layoutProblems([text("ora", [0, 0, 30, 20])]), []);
});

test("due bersagli sovrapposti si segnalano una volta sola", () => {
  const boxes = [box("A", [0, 0, 80, 60]), box("B", [70, 0, 80, 60])];
  assert.deepEqual(layoutProblems(boxes), ["«A» si sovrappone a «B»"]);
});

test("un testo sotto un bersaglio si segnala, la sua etichetta no", () => {
  const button = box("Salva", [0, 0, 100, 60]);
  const label = text("Salva", [10, 10, 60, 20], { parents: [button.id] });
  assert.deepEqual(layoutProblems([button, label]), []);
  assert.deepEqual(layoutProblems([button, text("avviso", [90, 10, 60, 20])]), [
    "«Salva» si sovrappone a «avviso»",
  ]);
});

test("il testo che esce dal suo pulsante si segnala", () => {
  const button = box("Impostazioni", [100, 0, 60, 60]);
  const label = text("Impostazioni", [90, 10, 80, 20], { parents: [button.id], within: button.id });
  assert.deepEqual(layoutProblems([button, label]), ["«Impostazioni» esce da «Impostazioni»"]);
});

test("ciò che esce dallo schermo si segnala, testi compresi", () => {
  assert.deepEqual(layoutProblems([box("A", [980, 0, 60, 60])]), ["«A» esce dallo schermo"]);
  assert.deepEqual(layoutProblems([text("B", [0, 590, 60, 20])]), ["«B» esce dallo schermo"]);
  assert.deepEqual(layoutProblems([text("B", [-5, 0, 60, 20])]), ["«B» esce dallo schermo"]);
});

test("un riquadro senza misure è nascosto", () => {
  assert.deepEqual(layoutProblems([box("A", [0, 0, 0, 0])]), []);
});

test("ciò che sta tutto sotto una pagina a schermo intero è nascosto", () => {
  const cover = text("banner", [0, 0, 1024, 600], { layer: 3000, cover: true });
  const inside = box("Silenzia", [0, 500, 500, 90], { layer: 3000, parents: [cover.id] });
  assert.deepEqual(layoutProblems([box("Mappa", [0, 540, 48, 48]), cover, inside]), []);
});

test("un bersaglio coperto solo in parte si segnala", () => {
  const cover = text("fascia", [0, 0, 1024, 72], { layer: 3000, cover: true });
  assert.deepEqual(layoutProblems([box("Zoom", [0, 40, 60, 60]), cover]), [
    "«fascia» copre in parte «Zoom»",
  ]);
});

test("in un riquadro che scorre conta solo la parte visibile", () => {
  const clip = { x: 0, y: 0, width: 400, height: 200 };
  const nav = box("Mappa", [0, 540, 200, 60]);
  assert.deepEqual(layoutProblems([box("sotto", [0, 560, 60, 60], { clip }), nav]), []);
  assert.deepEqual(layoutProblems([box("a metà", [0, 170, 60, 60], { clip })]), []);
  assert.deepEqual(layoutProblems([box("a metà", [0, 170, 60, 48], { clip })]), [
    "«a metà» è troppo piccolo: 60×48",
  ]);
});

test("la legenda non può coprire la zona da tenere libera", () => {
  const ring = text("cerchio", [300, 100, 200, 200], { role: "ring", avoid: ["panel"] });
  const legend = (y) => text("legenda", [0, y, 400, 60], { role: "panel" });
  assert.deepEqual(layoutProblems([ring, legend(300)]), []);
  assert.deepEqual(layoutProblems([ring, legend(290)]), ["«cerchio» si sovrappone a «legenda»"]);
});

test("lo schermo può avere altre misure", () => {
  assert.deepEqual(layoutProblems([box("A", [1200, 0, 60, 60])], { width: 1280, height: 800 }), []);
});
