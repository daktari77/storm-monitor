import assert from "node:assert/strict";
import { test } from "node:test";

import { arrowLines, windAt } from "../storm_monitor/static/js/wind.js";

const grid = { bounds: [40, 10, 42, 12], rows: 2, columns: 2, vectors: [[0, 0], [20, 0], [0, 40], [20, 40]] };

test("il vento sfuma fra i nodi, da sud a nord e da ovest a est", () => {
  assert.deepEqual(windAt(grid, 40, 12), [20, 0]);
  assert.deepEqual(windAt(grid, 42, 10), [0, 40]);
  assert.deepEqual(windAt(grid, 41, 11), [10, 20]);
});

test("fuori griglia o accanto a un nodo mancante non c'è vento", () => {
  assert.equal(windAt(grid, 39.9, 11), null);
  assert.equal(windAt(grid, 41, 12.1), null);
  assert.equal(windAt({ ...grid, vectors: [null, ...grid.vectors.slice(1)] }, 41, 11), null);
});

test("la freccia punta dove il vento va ed è più lunga se è forte", () => {
  const tip = (vector) => arrowLines(vector)[0][1];
  assert.ok(tip([20, 0])[0] > 0);
  // Sullo schermo il nord è verso l'alto: y negativa.
  assert.ok(tip([0, 20])[1] < 0);
  assert.ok(tip([50, 0])[0] > tip([10, 0])[0]);
  assert.equal(arrowLines([1, 1]), null);
});
