import assert from "node:assert/strict";
import { test } from "node:test";
import { compile, stateside } from "./score.js";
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
