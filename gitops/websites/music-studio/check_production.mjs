import { test } from "node:test";
import assert from "node:assert/strict";
import { inflateSync } from "node:zlib";
import { inspect, validate, revise, preview } from "./production.mjs";
import { compile } from "./score.js";
import { review } from "./director.mjs";
import shows from "./shows.json" with { type: "json" };

const timeline = shows.reminder.timeline;
const score = shows.agent.reminder;
const bundle = { timeline, score };

test("measure the pickup, quiet middle and bass return on the full timeline", () => {
  const data = inspect(timeline, 104, 110);
  assert.ok(data.beats.some(([i, t]) => i === 260 && t === 108.09));
  assert.equal(data.drops.length, 1);
  assert.equal(data.eightBeatMeans[0][0], 248);
  assert.equal(inspect(timeline).eightBeatMeans[0][0], null);
  assert.throws(() => inspect(timeline, 10, 9));
});

test("revise an existing cue while preserving its clock, siblings and recording identity", () => {
  const source = { ...bundle, audioSha256: "b".repeat(64) };
  const change = { beat: 132, changes: { level: 0.12 } };
  const next = revise(source, [change]);
  assert.equal(next.audioSha256, source.audioSha256);
  assert.deepEqual(next.timeline, timeline);
  assert.equal(next.score.cues.find((c) => c.beat === 132).level, 0.12);
  assert.notEqual(score.cues.find((c) => c.beat === 132).level, 0.12);
  assert.deepEqual(
    next.score.cues.filter((c) => c.beat !== 132),
    score.cues.filter((c) => c.beat !== 132),
  );
  for (const bad of [
    [change, change],
    [{ beat: 131, changes: { level: 0.5 } }],
    [{ beat: 132, changes: { beat: 133 } }],
    [{ beat: 132, changes: { level: 3 } }],
  ])
    assert.throws(() => revise(source, bad));
});

test("preview is a lossless time slice of the same fixture data used by playback", () => {
  const png = preview(bundle, 130, 134);
  assert.equal(png.readUInt32BE(16), 1024);
  const raw = inflateSync(png.subarray(41, 41 + png.readUInt32BE(33)));
  const { rgb } = compile(timeline, score).frame(132);
  const pixel = (x, y) =>
    raw.subarray(y * 3073 + 1 + x * 3, y * 3073 + 4 + x * 3);
  assert.deepEqual([...pixel(512, 12)], [...rgb.slice(0, 3)]);
  const last = 12 + 641 + 7 * 3 - 1;
  assert.deepEqual([...pixel(512, last)], [...rgb.slice(-3)]);
  assert.throws(() => preview(bundle, -1, 3));
});

test("Afterimage plays its recurring gesture in both layouts and moves it off the vocals for the outro", () => {
  validate(bundle);
  assert.deepEqual(review(bundle), []);
  for (const bars of [4, 8]) {
    const show = compile(timeline, score, bars);
    const signature = (t) =>
      show.scenes[show.frame(t).index].layers.find(
        (l) => l.target === "bars" && l.effect === "echo",
      );
    assert.equal(signature(19).signal, "vocals");
    assert.equal(signature(194).signal, "bass");
    const before = show.frame(194).rgb;
    show.frame(15);
    assert.deepEqual(show.frame(194).rgb, before);
    assert.ok(before.some(Boolean));
    assert.ok(!show.frame(show.duration).rgb.some(Boolean));
  }
});

test("echo moves with the stem and leaves other fixture groups untouched", () => {
  const opening = { beat: null, name: "Isolate", motif: "drift", level: 1 };
  const layer = { target: "bars", effect: "echo", signal: "bass", beats: 8 };
  const base = compile(timeline, { ...score, cues: [opening] });
  const echo = compile(timeline, {
    ...score,
    cues: [{ ...opening, layers: [layer] }],
  });
  const changed = (t) => {
    const a = base.frame(t).rgb,
      b = echo.frame(t).rgb;
    assert.deepEqual(a.slice(0, 103 * 3), b.slice(0, 103 * 3));
    assert.deepEqual(a.slice(343 * 3), b.slice(343 * 3));
    return b.slice(103 * 3, 343 * 3).map((v, i) => v - a[103 * 3 + i]);
  };
  assert.ok(!changed(1).some(Boolean));
  assert.ok(changed(66).some(Boolean));
  assert.notDeepEqual(changed(66), changed(66.5));
});
