import assert from "node:assert/strict";
import { test } from "node:test";
import { emitted } from "./diffusion.js";
const strips = [51, 52, 119, 179, ...Array(8).fill(60)].map((n, i, all) => ({
  n,
  offset: all.slice(0, i).reduce((a, b) => a + b, 0),
}));
function output(input) {
  const rgb = new Float32Array(input.length);
  emitted(input, new Float32Array(input.length), rgb, strips);
  return rgb;
}
test("an impulse spreads within its diffuser, including at a shared output boundary", () => {
  for (const { offset, n } of strips) {
    for (const index of [offset, offset + 22, offset + n - 1]) {
      const input = new Uint8Array(881 * 3);
      input[3 * index] = 255;
      const rgb = output(input);
      assert(Math.abs(rgb.reduce((a, b) => a + b, 0) - 1) < 1e-6);
      assert(rgb[3 * index] > 0.38 && rgb[3 * index] < 0.7);
      assert(!rgb.slice(0, 3 * offset).some(Boolean));
      assert(!rgb.slice(3 * (offset + n)).some(Boolean));
      assert(rgb.every((v, i) => i % 3 === 0 || v === 0));
    }
  }
});
test("a uniform diffuser stays uniform and only the window pair shares a 4 A limit", () => {
  const rgb = output(new Uint8Array(881 * 3).fill(255));
  assert(
    rgb.slice(0, 309).every((v) => Math.abs(v - 4000 / (103 * 55)) < 1e-6),
  );
  assert(rgb.slice(309).every((v) => v === 1));
});
