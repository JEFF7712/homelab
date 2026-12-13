import assert from "node:assert/strict";
import { test } from "node:test";
import timeline from "./stateside.json" with { type: "json" };
import { prepare, assemble, generate } from "./director.mjs";
import { compile } from "./score.js";

const input = prepare({ ...timeline, path: "private.flac" }, "Stateside");
const plan = {
  concept: "Blue waves.",
  palette: ["#1122ff", "#00aaff", "#ff6688"],
  cues: input.brief.phrases.map((p) => ({
    id: p.id,
    name: "Wave",
    layers: [],
    level: "steady",
    motif: "tide",
  })),
};
test("merge coincident sections and events and keep the intro before beat zero", () => {
  const { phrases } = input.brief;
  assert.equal(phrases.length, 12);
  assert.deepEqual(phrases[0].levels, [24, 16, 0, 4]);
  assert.equal(phrases[0].beat, null);
  assert.equal(phrases[1].beat, 0);
  assert.equal(phrases[2].section, "chorus");
  assert.equal(phrases[2].event, "build");
  assert.deepEqual(
    phrases.filter((p) => p.event === "drop").map((p) => p.start),
    [32.01, 119.52],
  );
  assert.ok(!JSON.stringify(input).includes("private.flac"));
});
test("reject omitted, reordered, unsafe and invalid model values", () => {
  for (const patch of [
    { id: 2 },
    { level: 101 },
    { layers: [null, null, null] },
    { layers: [{ target: "attic", signal: "vocals", effect: "chase" }] },
    { motif: "run_code" },
    { name: "" },
  ]) {
    const bad = structuredClone(plan);
    Object.assign(bad.cues[0], patch);
    assert.throws(() => assemble(input, bad));
  }
  assert.throws(() => assemble(input, { ...plan, cues: [] }));
  assert.throws(() => assemble(input, { ...plan, palette: ["invalid"] }));
});
test("retry incomplete output, omit raw stems and resolve beats locally", async () => {
  let calls = 0;
  const result = await generate(input, "Night train", async (url, options) => {
    assert.match(url, /127.0.0.1/);
    assert.ok(!options.body.includes(timeline.stems.bass));
    const body = JSON.parse(options.body);
    assert.match(body.messages[1].content, /Night train/);
    calls++;
    const content = calls === 1 ? "{" : JSON.stringify(plan);
    return Response.json({ choices: [{ message: { content } }] });
  });
  assert.equal(calls, 2);
  assert.equal(result.score.cues[3].beat, 36);
  assert.equal(result.score.cues[3].level, 0.56);
  assert.equal(compile(result.timeline, result.score).frame(119.52).index, 9);
});
test("stop after three invalid replies", async () => {
  let calls = 0;
  await assert.rejects(
    generate(input, "", async () => {
      calls++;
      return Response.json({ choices: [{ message: { content: "{}" } }] });
    }),
    /concept/,
  );
  assert.equal(calls, 3);
});

test("feed dim render diagnostics into a revised score", async () => {
  let attempts = 0;
  const result = await generate(input, "", async (url, options) => {
    const { messages } = JSON.parse(options.body);
    if (attempts++) assert.match(messages.at(-1).content, /Peak channel/);
    const reply =
      attempts === 1
        ? {
            ...plan,
            cues: plan.cues.map((c) => ({
              ...c,
              motif: "voice",
              level: "hush",
            })),
          }
        : plan;
    return Response.json({
      choices: [{ message: { content: JSON.stringify(reply) } }],
    });
  });
  assert.equal(attempts, 2);
  assert.deepEqual(result.score.palette, plan.palette);
});

test("the palette preserves hue while dynamics set the level", () => {
  const response = { ...plan, palette: ["#000011", "#221100", "#aaff00"] };
  assert.deepEqual(assemble(input, response).score.palette, [
    "#0000ff",
    "#ff8000",
    "#aaff00",
  ]);
});

test("both bundled AI shows compile on both layouts and pass visibility review", async () => {
  const { default: examples } = await import("./shows.json", {
    with: { type: "json" },
  });
  const { review } = await import("./director.mjs");
  for (const show of [
    { timeline, score: examples.stateside },
    examples.reminder,
    { timeline, score: examples.layered.stateside },
    { timeline: examples.reminder.timeline, score: examples.layered.reminder },
  ]) {
    assert.deepEqual(review(show), []);
    assert.equal(show.score.model, "qwen3-vl-4b");
    for (const bars of [4, 8]) {
      const result = compile(show.timeline, show.score, bars);
      assert.equal(result.frame(20).rgb.length, (401 + 60 * bars) * 3);
    }
  }
});
