// Frame regression: published shows and the library must keep rendering the
// frames that were approved. Each case stores a fingerprint, the mean colour
// of every quarter of every fixture every 0.37 s (off any beat grid), and must match it
// within one level. After an intended change, regenerate with
//   UPDATE_GOLDENS=1 node --test check_golden.mjs
// and review the diff of goldens/frames.json with the change.
import assert from "node:assert/strict";
import { test } from "node:test";
import { readdir, readFile, writeFile } from "node:fs/promises";
import { playable } from "./fx-show.js";
import { playgroundTimeline } from "./score.js";

const here = (path) => new URL(path, import.meta.url);
const json = async (path) => JSON.parse(await readFile(here(path), "utf8"));
const text = (path) => readFile(here(path), "utf8");
const update = process.env.UPDATE_GOLDENS === "1";
const STEP = 0.37,
  OFFSET = 0.13,
  SEGMENTS = 4;

export function fingerprint(show) {
  const out = [];
  for (let t = OFFSET; t <= show.duration; t += STEP) {
    const { rgb } = show.frame(t);
    let at = 0;
    for (const [, count] of show.fixtures) {
      for (let s = 0; s < SEGMENTS; s++) {
        const a = at + Math.floor((count * s) / SEGMENTS),
          b = at + Math.floor((count * (s + 1)) / SEGMENTS);
        for (let k = 0; k < 3; k++) {
          let sum = 0;
          for (let j = a; j < b; j++) sum += rgb[j * 3 + k];
          out.push(Math.round(sum / Math.max(1, b - a)));
        }
      }
      at += count;
    }
  }
  return Uint8Array.from(out);
}

// The library sampler: every effect for four beats on a synthetic song.
async function sampler() {
  const timeline = playgroundTimeline(100);
  timeline.sections = [
    { start: 0, end: 40, label: "verse" },
    { start: 40, end: 80, label: "chorus" },
  ];
  timeline.drops = [{ time: 40, build_start: 36, strength: 1 }];
  timeline.signals = { fps: 10, "vocals.pitch": btoa(String.fromCharCode(...Array.from({ length: 1000 }, (_, k) => (k * 3) % 256))) };
  const { LIBRARY } = await import("./fx-lib.js");
  const names = [...LIBRARY.matchAll(/^const (\w+) = \(([^)]*)\)/gm)];
  const sample = { pal: 'cyclic("#ff2d95", "#ffe14d", "#2dd4ff")', col: 'hex("#ffb36b")', src: "WHITE * 0.4", pitch: '"vocals.pitch"' };
  const required = (params) => params.split(",").map((p) => p.trim()).filter((p) => p && !p.includes("="));
  const program = names
    .map(([, name, params], k) => `clip(${k * 4}, ${k * 4 + 4}, ${name}(${required(params).map((p) => sample[p]).join(", ")}), { name: "${name}" });`)
    .join("\n");
  return { timeline, score: { program } };
}

// Every published show whose analysis is kept in goldens/ (publish writes
// it), on Studio's eight bars; Stateside also on the four bars wired today.
const exists = (path) => readFile(here(path)).then(() => true, () => false);
const cases = {
  "stateside 4 bars": async () => ({ timeline: await json("stateside.json"), score: { program: await text("shows/stateside.fx") }, bars: 4 }),
  "library sampler 8 bars": async () => ({ ...(await sampler()), bars: 8 }),
};
for (const file of (await readdir(here("shows/"))).filter((f) => f.endsWith(".fx")).sort()) {
  const slug = file.slice(0, -3);
  const timeline = slug === "stateside" ? "stateside.json" : `goldens/${slug}.timeline.json`;
  if (!(await exists(timeline))) continue;
  cases[`${slug} 8 bars`] = async () => ({
    timeline: await json(timeline),
    score: {
      program: await text(`shows/${file}`),
      ...((await exists(`shows/${slug}.data.json`)) ? await json(`shows/${slug}.data.json`) : {}),
    },
    bars: 8,
  });
}

const goldens = await json("goldens/frames.json").catch(() => ({}));
const fresh = {};

for (const [name, load] of Object.entries(cases))
  test(`${name} renders its approved frames`, async () => {
    const { timeline, score, bars } = await load();
    const show = playable(timeline, score, bars);
    const print = fingerprint(show);
    fresh[name] = Buffer.from(print).toString("base64");
    if (update) return;
    assert.ok(goldens[name], `no golden for ${name}; run with UPDATE_GOLDENS=1`);
    const golden = Buffer.from(goldens[name], "base64");
    assert.equal(print.length, golden.length, `${name}: fingerprint size changed`);
    const perSample = show.fixtures.length * SEGMENTS * 3;
    for (let i = 0; i < print.length; i++)
      if (Math.abs(print[i] - golden[i]) > 1) {
        const sample = Math.floor(i / perSample),
          within = i % perSample;
        const fixture = show.fixtureNames?.[Math.floor(within / (SEGMENTS * 3))] ?? Math.floor(within / (SEGMENTS * 3));
        assert.fail(`${name}: at ${(OFFSET + sample * STEP).toFixed(2)} s, ${fixture} quarter ${Math.floor((within % (SEGMENTS * 3)) / 3) + 1} channel ${"RGB"[within % 3]} is ${print[i]}, approved ${golden[i]}`);
      }
  });

test("goldens are written when updating", { skip: !update }, async () => {
  // Runs last: node --test runs tests in file order.
  await writeFile(here("goldens/frames.json"), JSON.stringify(fresh, null, 1) + "\n");
});
