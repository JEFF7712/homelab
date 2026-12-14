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

test("Arrivals uses the physical room, passes review and keeps one climax", async () => {
  const { default: examples } = await import("./shows.json", {
    with: { type: "json" },
  });
  const { review } = await import("./director.mjs");
  const { timelineId } = await import("./room-show.mjs");
  const show = {
    timeline,
    score: examples.libraryScores[timelineId(timeline)],
  };
  assert.deepEqual(review(show), []);
  const layers = show.score.cues.flatMap((c) => c.layers);
  for (const axis of ["depth", "radial", "around"])
    assert.ok(
      layers.some((l) => l.axis === axis),
      axis,
    );
  // Each drop radiates from the windows.
  for (const beat of [36, 216])
    assert.ok(
      show.score.cues
        .find((c) => c.beat === beat)
        .layers.some((l) => l.axis === "radial" && l.origin === "windows"),
    );
  assert.ok(layers.some((l) => l.offset === 0.5));
  const levels = show.score.cues.map((c) => c.level);
  assert.equal(levels.filter((v) => v === 1).length, 1);
  assert.equal(show.score.cues[levels.indexOf(1)].beat, 216);
  for (const bars of [4, 8]) compile(timeline, show.score, bars);
});

test("interpretations change only the brief and fail closed on a stale analysis", async () => {
  const { default: doc } = await import("./stateside.ir.json", {
    with: { type: "json" },
  });
  const baseline = prepare(timeline, doc.title);
  const enriched = prepare(timeline, doc.title, doc);
  const { interpretations, ...rest } = enriched.brief;
  assert.deepEqual(rest, baseline.brief);
  assert.deepEqual(enriched.timeline, baseline.timeline);
  assert.equal(interpretations.length, 2);
  assert.deepEqual(Object.keys(interpretations[0]), [
    "kind",
    "reading",
    "author",
  ]);
  assert.throws(() => prepare(timeline, "Other", doc), /mismatch/);
  assert.throws(
    () =>
      prepare(
        { ...timeline, duration: timeline.duration + 0.01 },
        doc.title,
        doc,
      ),
    /mismatch/,
  );
  for (const patch of [
    { source: "file:///private" },
    { reading: "" },
    { kind: "cue" },
  ]) {
    const bad = { ...doc, claims: [{ ...doc.claims[0], ...patch }] };
    assert.throws(() => prepare(timeline, doc.title, bad), /claim/);
  }
});

test("blind pairs use the same recording grid and render on both layouts", async () => {
  const { default: shows } = await import("./shows.json", {
    with: { type: "json" },
  });
  const { review } = await import("./director.mjs");
  for (const [id, data] of Object.entries({
    stateside: timeline,
    reminder: shows.reminder.timeline,
  })) {
    const { default: doc } = await import("./" + id + ".ir.json", {
      with: { type: "json" },
    });
    const { grid, context, seed } = shows.pairs[id];
    const { brief } = prepare(data, grid.title, doc);
    assert.equal(seed, 7712);
    assert.notDeepEqual(grid.cues, context.cues);
    for (const score of [grid, context]) {
      assert.equal(score.title, doc.title);
      assert.equal(score.model, "qwen3-vl-4b");
      assert.deepEqual(
        score.cues.map((c) => c.beat),
        brief.phrases.map((p) => p.beat),
      );
      assert.deepEqual(review({ timeline: data, score }), []);
      for (const bars of [4, 8]) compile(data, score, bars);
    }
  }
});

test("paired requests differ only by the attributed readings on first attempt", async () => {
  const { default: doc } = await import("./stateside.ir.json", {
    with: { type: "json" },
  });
  const requests = [];
  for (const context of [undefined, doc]) {
    const candidate = prepare(timeline, doc.title, context);
    await generate(
      candidate,
      "",
      async (_, options) => {
        const request = JSON.parse(options.body);
        request.messages[1].content = JSON.parse(request.messages[1].content);
        requests.push(request);
        return Response.json({
          choices: [{ message: { content: JSON.stringify(plan) } }],
        });
      },
      7712,
    );
  }
  const [normal, enriched] = requests;
  assert.equal(normal.seed, 7712);
  assert.equal(
    enriched.messages[1].content.interpretations[0].author,
    "Claire Davidson",
  );
  delete enriched.messages[1].content.interpretations;
  assert.deepEqual(enriched, normal);
});
