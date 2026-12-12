import assert from "node:assert/strict";
import { test } from "node:test";
import { move } from "./walk.js";

test("slide along a thin wall without stepping through it", () => {
  const wall = { min: { x: 1, z: -4 }, max: { x: 1.01, z: 4 }, radius: 0 };
  const p = { x: 0, y: 1.64, z: 0 };
  move(p, [wall], 3, -2);
  assert(p.x > 0.75 && p.x <= 0.81);
  assert(Math.abs(p.z + 2) < 1e-8);
  assert.equal(p.y, 1.64);
});

test("walk around a round table without cutting through its centre", () => {
  const table = { min: { x: -1, z: -1 }, max: { x: 1, z: 1 }, radius: 1 };
  const p = { x: -2, z: 0.95 };
  move(p, [table], 4, 0);
  assert(p.x > -0.8 && p.x < -0.7);
  move(p, [table], 0, 0.5);
  move(p, [table], 3, 0);
  assert(p.x > 2);
});
