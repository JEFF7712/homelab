import assert from "node:assert/strict";
import { test } from "node:test";
import {
  compile,
  stateside,
  roomFrame,
  effects,
  directorBrief,
} from "./score.js";
import timeline from "./stateside.json" with { type: "json" };

const show = compile(timeline, stateside);
test("both drops land precisely and seeking is independent of playback history", () => {
  for (const drop of timeline.drops) {
    const result = show.frame(drop.time);
    assert.equal(show.scenes[result.index].motif, "bloom");
    assert.equal(
      show.scenes[show.frame(drop.time - 0.001).index].motif,
      "gather",
    );
    show.frame(150);
    assert.deepEqual(show.frame(drop.time), result);
  }
});
test("the entire song fits the strip layout and fades to black", () => {
  assert.deepEqual(
    show.fixtures.map((f) => f[1]),
    [51, 52, 60, 60, 60, 60, 119, 179],
  );
  const expanded = compile(timeline, stateside, 8);
  assert.equal(expanded.frame(32).rgb.length, 881 * 3);
  assert.throws(() => compile(timeline, stateside, 6), /four or eight/);
  const used = new Set();
  for (let t = 0; t < show.duration; t += 0.1) {
    const { rgb, index } = show.frame(t);
    assert.equal(rgb.length, 641 * 3);
    if (rgb.some(Boolean)) used.add(index);
  }
  assert.equal(used.size, stateside.cues.length);
  for (const t of [0, show.duration])
    assert.ok(!show.frame(t).rgb.some(Boolean));
});
test("reject malformed scores and grids before playback", () => {
  for (const change of [
    { beat: 999 },
    { beat: 32 },
    { level: 1.5 },
    { motif: "bad" },
  ]) {
    const plan = structuredClone(stateside);
    Object.assign(plan.cues[3], change);
    assert.throws(() => compile(timeline, plan), /cue 4/);
  }
  assert.throws(
    () => compile({ ...timeline, beats: [2, 1] }, stateside),
    /grid/,
  );
  assert.throws(
    () =>
      compile(
        { ...timeline, stems: { ...timeline.stems, bass: "" } },
        stateside,
      ),
    /duration/,
  );
});

const accent = { target: "bars", signal: "vocals", effect: "ribbon" };
function withLayers(layers, bars = 4, data = timeline) {
  const cue = { ...stateside.cues[0], motif: "drift", layers };
  return compile(data, { ...stateside, cues: [cue] }, bars);
}
test("the room centers four bars and preserves every fixture in both layouts", () => {
  for (const bars of [4, 8]) {
    const rgb = Uint8Array.from(
      { length: 3 * (401 + bars * 60) },
      (_, i) => i % 251,
    );
    const room = roomFrame(rgb, bars);
    const offset = 3 * (401 + (bars === 4 ? 120 : 0));
    const end = offset + 3 * bars * 60;
    assert.equal(room.length, 881 * 3);
    assert.deepEqual(room.slice(0, 309), rgb.slice(0, 309));
    assert.deepEqual(room.slice(309, 1203), rgb.slice(309 + 180 * bars));
    assert.deepEqual(room.slice(offset, end), rgb.slice(309, 309 + 180 * bars));
    assert.ok(!room.slice(1203, offset).some(Boolean));
    assert.ok(!room.slice(end).some(Boolean));
  }
  assert.throws(() => roomFrame(new Uint8Array(1), 4));
});
test("layers only change the assigned fixture and follow the selected stem", () => {
  const data = structuredClone(timeline);
  data.stems.vocals = Buffer.alloc(1680, 255).toString("base64");
  const t = 18.6;
  for (const bars of [4, 8]) {
    const base = withLayers([], bars, data).frame(t).rgb;
    const start = 103 + bars * 60;
    for (const [target, lo, hi] of [
      ["windows", 0, 103],
      ["bars", 103, start],
      ["dining", start, start + 119],
      ["counter", start + 119, start + 298],
    ]) {
      for (const effect of effects) {
        const layer = { ...accent, target, effect };
        const rendered = withLayers([layer], bars, data);
        const result = rendered.frame(t).rgb;
        assert.deepEqual(result.slice(0, lo * 3), base.slice(0, lo * 3));
        assert.deepEqual(result.slice(hi * 3), base.slice(hi * 3));
        assert.notDeepEqual(result, base, target + " " + effect);
        rendered.frame(83);
        assert.deepEqual(rendered.frame(t).rgb, result);
      }
    }
  }
  data.stems.vocals = Buffer.alloc(1680).toString("base64");
  assert.deepEqual(
    withLayers([accent], 4, data).frame(t).rgb,
    withLayers([], 4, data).frame(t).rgb,
  );
});
test("invalid layers fail at compile time", () => {
  for (const patch of [
    { target: "bedroom" },
    { effect: "unknown" },
    { gain: 1.5 },
    { color: 3 },
    { beats: 0 },
    { reverse: 1 },
    { signal: "unknown" },
  ])
    assert.throws(() => withLayers([{ ...accent, ...patch }]), /layer/);
  assert.throws(() => withLayers(Array(7).fill(accent)), /six/);
});

test("director brief carries the beat clock and selected room without private inputs", () => {
  const brief = directorBrief(
    { ...timeline, path: "private", envelope: "private", audio: "private" },
    "Song",
    8,
  );
  assert.deepEqual(brief.beatSeconds, timeline.beats);
  assert.equal(brief.fixtures.length, 12);
  assert.ok(brief.eightBeatMeans.length > 4);
  assert.ok(!JSON.stringify(brief).includes("private"));
  assert.ok(!Object.hasOwn(brief, "stems"));
  compile(timeline, brief.example, 8);
});
