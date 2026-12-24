import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { inflate, readMesh, unzip } from "./pack.js";
import { buildShell } from "./shell.js";
import { obstacles } from "./walk.js";

const file = readFileSync(new URL("./assets/room.zip", import.meta.url));
const buffer = file.buffer.slice(
  file.byteOffset,
  file.byteOffset + file.byteLength,
);

test("the shipped room decodes to sound geometry", async () => {
  const model = readMesh(await inflate(unzip(buffer).get("room.mesh")));
  let triangles = 0;
  for (const { finish, position, normal, light, index } of model.groups) {
    assert.ok(model.finishes[finish], finish);
    const vertices = position.length / 3;
    assert.ok(
      index.every((i) => i < vertices),
      finish,
    );
    assert.ok(
      model.finishes[finish].glass
        ? light.every((t) => t < 0)
        : light.every((t) => t >= 0 && t <= 1),
      finish,
    );
    for (let i = 0; i < vertices; i += 101) {
      const n = normal.subarray(3 * i, 3 * i + 3);
      assert.ok(Math.abs(Math.hypot(...n) - 1) < 1e-5);
      const [x, y, z] = position.subarray(3 * i, 3 * i + 3);
      assert.ok(
        x > -5.6 && x < 5.6 && y > -0.1 && y < 2.52 && z > -3.6 && z < 5.2,
      );
    }
    triangles += index.length / 3;
  }
  assert.ok(triangles > 50000 && triangles < 260000, String(triangles));
  assert.ok(model.blocks.length > 50);
});

test("reject a truncated or recompressed pack", async () => {
  assert.throws(() => unzip(buffer.slice(0, -30)), /damaged/);
  const mesh = await inflate(unzip(buffer).get("room.mesh"));
  assert.throws(() => readMesh(mesh.slice(0, -3)));
});

const wall = (x0, x1, z0, z1) => {
  const p = [];
  for (const x of [x0, x1])
    for (const y of [0, 2.5]) for (const z of [z0, z1]) p.push([x, y, z]);
  const sides = [
    [0, 1, 3, 2],
    [4, 6, 7, 5],
    [0, 4, 5, 1],
    [2, 3, 7, 6],
    [0, 2, 6, 4],
    [1, 5, 7, 3],
  ];
  return [p, sides.flatMap(([a, b, c, d]) => [a, b, c, a, c, d])];
};

test("shell charts keep one scale and never overlap", () => {
  const shell = buildShell({
    Wall0: wall(-5.38, 1.8, -2.44, -2.28),
    Wall1: wall(1.82, 1.99, -2.28, -0.38),
  });
  const seen = new Set();
  for (const { position, light, normal } of Object.values(shell)) {
    for (let i = 0; i < position.length; i += 9) {
      const at = (a, k, n) => a[(i / 9) * 3 * n + k];
      const world = Math.hypot(
        ...[0, 1, 2].map((k) => at(position, 3 + k, 3) - at(position, k, 3)),
      );
      const uv = Math.hypot(
        ...[0, 1].map((k) => at(light, 2 + k, 2) - at(light, k, 2)),
      );
      seen.add((uv / world).toFixed(4));
    }
    assert.ok(light.every((t) => t >= 0 && t <= 1));
    assert.equal(normal.length, position.length);
  }
  // One density for faces inside the room, a token one for the outside.
  assert.equal(seen.size, 2);
});

test("walls block walking at their real footprint", () => {
  const [block] = obstacles({
    Wall0: wall(1, 1.2, -1, 1),
    Table0: wall(0, 1, 0, 1),
  });
  assert.deepEqual([block.min.x, block.max.x, block.min.z], [1, 1.2, -1]);
  assert.equal(obstacles({ Table0: wall(0, 1, 0, 1) }).length, 0);
});
