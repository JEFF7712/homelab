import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { gunzipSync } from "node:zlib";
import { mixer, width, height, depth } from "./bounce.js";
import { stripPaths } from "./score.js";
const bytes = gunzipSync(
  readFileSync(new URL("./bounce.bin.gz", import.meta.url)),
);
const cells = width * height * depth;
function layout() {
  const paths = stripPaths();
  let offset = 0;
  return [...paths.slice(0, 2), ...paths.slice(-2), ...paths.slice(2, -2)].map(
    ({ id, n }) => {
      const strip = { id, n, offset, core: { visible: true } };
      offset += n;
      return strip;
    },
  );
}
test("reject a truncated bake or a changed fixture order", () => {
  assert.throws(() => mixer(bytes.slice(6), layout()), /layout/);
  assert.throws(() => mixer(bytes, layout().reverse()), /layout/);
});
test("each strip has a spatial response, with no stale colour or light from hidden bars", () => {
  const strips = layout(),
    { pixels, update } = mixer(bytes, strips);
  const energy = () => pixels.slice(0, cells * 4);
  const rgb = new Float32Array(881 * 3);
  for (const strip of strips) {
    rgb.fill(0);
    for (let j = 0; j < strip.n; j++) rgb[3 * (strip.offset + j)] = 1;
    update(rgb);
    const red = energy().filter((_, i) => i % 4 === 0);
    assert.ok(Math.max(...red) > Math.min(...red), strip.id);
    assert.ok(energy().every((x, i) => i % 4 === 0 || x === 0));
    strip.core.visible = false;
    update(rgb);
    assert.ok(energy().every((v) => v === 0));
    strip.core.visible = true;
  }
  rgb.fill(0);
  update(rgb);
  assert.ok(energy().every((v) => v === 0));
});
test("a single lit pixel contributes proportionally and preserves incoming direction", () => {
  const strips = layout(),
    bake = new Uint8Array(bytes.length);
  bake.set([255, 255, 255, 255, 128, 0]);
  const { pixels, update } = mixer(bake, strips);
  const rgb = new Float32Array(881 * 3);
  rgb[0] = 1;
  update(rgb);
  assert.equal(pixels[0], Math.round(180 / Math.sqrt(51)));
  assert.equal(pixels[cells * 4], 255);
  assert.equal(pixels[cells * 12], 0);
  rgb.fill(1);
  update(rgb);
  assert.equal(pixels[0], 180);
});
