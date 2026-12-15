import assert from "node:assert/strict";
import { test } from "node:test";
import { FxError, reference } from "./fx-lang.js";
import { compileShow, createShow, geometry, LIMITS, playable, withSongData } from "./fx-show.js";
import { playgroundTimeline } from "./score.js";
import { readdir, readFile } from "node:fs/promises";
import { timelineId } from "./room-show.mjs";
import stateside from "./stateside.json" with { type: "json" };

test("pitch signals hold through unvoiced gaps and glide between notes", async () => {
  const { glide } = await import("./fx-show.js");
  // A note at 200, a gap, then a note at 100, at 40 fps.
  const raw = Uint8Array.from([0, 0, 200, 200, 0, 0, 0, 100, 100, 100, 100, 100, 100, 0]);
  const out = glide(raw, 40);
  assert.deepEqual(Array.from(out.subarray(0, 2)), [0, 0], "nothing before the first note");
  assert.ok(out[4] === 200 && out[6] === 200, "the gap holds the last pitch");
  assert.ok(out[7] < 200 && out[7] > 100, "the next note glides in");
  assert.ok(out[12] <= 115, "and settles on it within about 150 ms");
  assert.ok(out[13] > 100 && out[13] <= out[12], "a trailing gap keeps gliding toward the held pitch");
});

test("env(name, ago) reads a signal's earlier value, per pixel", () => {
  // The drums envelope sampled now and one second ago across the bars.
  const now = bake(`clip(0, END, WHITE * env("drums"));`);
  const late = bake(`clip(0, END, WHITE * env("drums", 1));`);
  const t = 10;
  assert.deepEqual(Array.from(late.frame(t).rgb), Array.from(now.frame(t - 1).rgb));
  // A per-pixel delay compiles, and a negative one reads the present.
  const fan = bake(`clip(0, END, WHITE * env("drums", u * 2));`);
  assert.equal(fan.stats.nonFinite, 0);
  assert.ok(compileShow(`clip(0, END, WHITE * env("drums", u));`, song()).program.slots.some((s) => s.kind === "env" && s.arg === "drums"), "a delayed read still lists its signal");
  const clamped = bake(`clip(0, END, WHITE * env("drums", -3));`);
  assert.deepEqual(Array.from(clamped.frame(t).rgb), Array.from(now.frame(t).rgb));
});

test("pass runs the other way with a negative direction", () => {
  const up = bake(`clip(0, 8, pass(WHITE, UP, 0.1));`);
  const down = bake(`clip(0, 8, pass(WHITE, -UP, 0.1));`);
  // Early in the clip the rising band is low in the room and the falling one high.
  const { ry } = geometry(8).arrays;
  const height = (show, t) => {
    const { rgb } = show.frame(t);
    let w = 0,
      y = 0;
    for (let j = 0; j < rgb.length / 3; j++) {
      w += rgb[j * 3];
      y += rgb[j * 3] * ry[j];
    }
    return y / w;
  };
  assert.ok(height(up, 1.2) < height(down, 1.2));
});

test("the limiter reports where it acted", () => {
  const show = bake(`clip(0, 4, WHITE);`);
  assert.ok(show.stats.powerCapped > 0);
  const [from, to, kind] = show.stats.limitedAt[0];
  assert.equal(kind, "power");
  assert.ok(from < 0.1 && to > from);
});

test("on() takes several groups, as a list or as arguments", () => {
  const a = bake(`clip(0, 4, WHITE * 0.3 * on(["windows", "dining"]));`);
  const b = bake(`clip(0, 4, WHITE * 0.3 * on("windows", "dining"));`);
  const c = bake(`clip(0, 4, WHITE * 0.3, { on: ["windows", "dining"] });`);
  assert.deepEqual(a.frame(1).rgb, c.frame(1).rgb);
  assert.deepEqual(b.frame(1).rgb, c.frame(1).rgb);
  assert.match(errorOf(`clip(0, 4, WHITE * on("windows", "attic"));`), /unknown group 'attic'/);
});

test("locals may shadow builtins, as in JavaScript", () => {
  const ok = `const g = (count) => { const length = count * 2; const floor = length + 1; return WHITE * floor * 0.01; };\nclip(0, 4, g(3));`;
  compileShow(preamble + ok, song());
  assert.match(errorOf(`const g = (length) => WHITE * length(WHITE);\nclip(0, 4, g(1));`), /'length' is a number, not a function/);
  assert.match(errorOf(`const length = 2;`), /already a built-in/);
});

test("compiling never evaluates code, as the studio page forbids it", async () => {
  // The page validates programs on its main thread under a CSP without eval;
  // only the worker may run the compiled module.
  const real = globalThis.Function;
  globalThis.Function = function () {
    throw new EvalError("call to Function() blocked by CSP");
  };
  try {
    compileShow(
      `clip(0, END, drift(cyclic("#ff0000", "#0000ff")) * fbm(p, 3) + WHITE * sum(2 + 1, (k) => k) + orbit(cyclic("#ff0000", "#00ff00")));`,
      song(),
    );
    for (const file of await readdir(new URL("shows/", import.meta.url)))
      if (file === "stateside.fx")
        compileShow(await readFile(new URL("shows/" + file, import.meta.url), "utf8"), stateside);
  } finally {
    globalThis.Function = real;
  }
  assert.match(errorOf(`const oct = 3;\nclip(0, 4, WHITE * fbm(p, oct));`), /fbm's octaves must be a literal whole number/);
});

test("a published program brings the events and signals it uses", () => {
  const timeline = playgroundTimeline(8);
  const level = Buffer.from(new Uint8Array(320).fill(255)).toString("base64");
  const score = {
    program: 'clip(0, END, WHITE * exp(-8 * since("snare")) * env("drums.low"));',
    events: { snare: [[1, 1]] },
    signals: { fps: 40, "drums.low": level },
  };
  assert.throws(() => compileShow(score.program, timeline), /unknown event 'snare'/);
  const show = playable(timeline, score);
  assert.ok(show.frame(1.02).rgb[0] > 100);
  assert.equal(withSongData(timeline, { program: "" }), timeline);
});

test("published programs name their recording and compile against it", async () => {
  const known = { [timelineId(stateside)]: stateside };
  const files = (await readdir(new URL("shows/", import.meta.url))).filter((f) => f.endsWith(".fx"));
  assert.ok(files.includes("stateside.fx"));
  for (const file of files) {
    const text = await readFile(new URL("shows/" + file, import.meta.url), "utf8");
    const id = text.match(/^\/\/ timeline: ([0-9a-f]{64})$/m)?.[1];
    assert.ok(id, file + " names its timeline");
    if (known[id]) compileShow(text, known[id]);
  }
});

// 120 BPM for 32 s with two sections and a drop, plus imported events.
function song() {
  const timeline = playgroundTimeline(32);
  timeline.sections = [
    { start: 0, end: 16, label: "verse" },
    { start: 16, end: 32, label: "chorus" },
  ];
  timeline.drops = [{ time: 16, build_start: 12, strength: 1 }];
  timeline.events = { kick: [[1, 1], [3, 0.5], [17.25, 1]] };
  // A rising pitch line, as the MusicIR signals give it.
  timeline.signals = { fps: 10, "vocals.pitch": btoa(String.fromCharCode(...Array.from({ length: 320 }, (_, k) => k % 256))) };
  return timeline;
}
const preamble = `const sea = cyclic("#00e0ff", "#4b00ff", "#ff00aa");\n`;
const bake = (body, timeline = song(), options) => createShow(preamble + body, timeline, { bars: 8, ...options });
const mean = (rgb) => rgb.reduce((a, b) => a + b, 0) / rgb.length;
const errorOf = (body) => {
  try {
    compileShow(preamble + body, song());
  } catch (error) {
    assert.ok(error instanceof FxError, error.stack);
    return error.message;
  }
  assert.fail("expected a compile error");
};

test("every library effect compiles, renders finite light and is documented", () => {
  const { program } = compileShow(`clip(0, 4, WHITE);`, song());
  const library = program.docs.filter((d) => d.unit === "library");
  assert.ok(library.length >= 20, "a broad starter library");
  const sample = { pal: "sea", col: "WHITE", src: "wash(WHITE, 0.5)", pitch: '"vocals.pitch"' };
  const clips = library.map(({ signature }, k) => {
    const [, name, params] = signature.match(/^(\w+)\((.*)\)$/);
    const args = params
      .split(", ")
      .filter((p) => p && !p.includes("="))
      .map((p) => sample[p] ?? assert.fail(`no sample for ${name}'s ${p}`));
    return `clip(${k}, ${k + 2}, ${name}(${args.join(", ")}));`;
  });
  const show = bake(clips.join("\n"));
  assert.equal(show.stats.nonFinite, 0);
  const lit = show.scenes.filter((s) => {
    for (let t = s.start; t < s.end; t += 0.05) if (show.frame(t).rgb.some(Boolean)) return true;
    return false;
  });
  // Event-driven effects need events; every effect but the sparse ones lights.
  assert.ok(lit.length >= library.length - 3, `${library.length - lit.length} effects stayed dark`);
});

test("bakes are deterministic and frames match the strips' frame rate", () => {
  const body = `clip(0, END, twinkle(sea) + ripple(sea, "beat") + smoke(sparkle(WHITE)));`;
  const a = bake(body),
    b = bake(body);
  assert.deepEqual(a.frames, b.frames);
  assert.equal(a.fps, 40);
  assert.equal(a.frame(10).rgb.length, 881 * 3);
  // Within one frame period the output does not change.
  assert.deepEqual(a.frame(10.001).rgb, a.frame(10.02).rgb);
  assert.equal(bake(body, song(), { bars: 4 }).frame(10).rgb.length, 641 * 3);
});

test("self() leaves trails that advect along fixtures and prev() sees the room", () => {
  // A one-pixel source at the bottom of each bar for one beat, then nothing.
  const trail = bake(`clip(0, 8, trail(WHITE * (i == 0 ? 1 : 0) * (cb < 1 ? 1 : 0), -1, 0.95), { on: "bars" });`);
  const bar = trail.fixtures.findIndex(([, , vertical]) => vertical);
  const base = trail.fixtures.slice(0, bar).reduce((n, f) => n + f[1], 0);
  const lit = (t) => {
    const { rgb } = trail.frame(t);
    return Array.from({ length: 60 }, (_, i) => rgb[(base + i) * 3]);
  };
  const early = lit(0.4),
    later = lit(1.5);
  assert.ok(later.findLastIndex((v) => v > 20) > early.findLastIndex((v) => v > 20) + 10, "the trail climbs the bar");
  assert.ok(lit(3.5).every((v) => v < lit(0.4)[0]), "and fades");
  // prev() reads the whole room: a second clip echoes the first one's light.
  const echo = bake(`clip(0, 2, WHITE, { on: "bars" }); clip(0, 4, prev() * 0.9, { on: "room", blend: "max" });`);
  assert.ok(mean(echo.frame(1.5).rgb) > 0, "light persists after its clip ends");
});

test("self() in a function remembers only that call's own result", () => {
  // A wash beside smoke must not feed back through the smoke's memory.
  const mixed = bake(`clip(0, END, WHITE * 0.2 + smoke(BLACK, 0.95));`);
  assert.ok(Math.abs(mean(mixed.frame(10).rgb) - 51) <= 1, "the wash stays at its own level");
  // Two trails in one clip keep separate memories: one holds, one is empty.
  const two = bake(
    `const glow = (lit) => trail(WHITE * lit * (cb < 1 ? 1 : 0), 0, 0.99);
     clip(0, 8, glow(1) * [1, 0, 0] + glow(0) * [0, 1, 0], { on: "bars" });`,
  );
  const { rgb } = two.frame(2);
  const bar = two.fixtures.slice(0, two.fixtures.findIndex(([, , v]) => v)).reduce((n, f) => n + f[1], 0);
  assert.ok(rgb[bar * 3] > 100 && rgb[bar * 3 + 1] === 0);
  assert.match(errorOf(`const f2 = () => luma(self());\nclip(0, 4, WHITE * f2());`), /uses self\(\), so it must return a colour/);
});

test("room-wide strobes are held to three flashes a second", () => {
  const show = bake(`clip(0, END, WHITE * sqr(t * 10));`);
  assert.ok(show.stats.flashLimited > 0);
  let worst = 0;
  const swings = [];
  let extreme = 0,
    direction = 0;
  for (let q = 0; q < show.stats.frames; q++) {
    const t = q / show.fps,
      L = mean(show.frame(t).rgb) / 255;
    if (direction && Math.sign(L - extreme) === direction) extreme = L;
    else if (Math.abs(L - extreme) >= LIMITS.flash) {
      swings.push(t);
      direction = Math.sign(L - extreme);
      extreme = L;
    }
    worst = Math.max(worst, swings.filter((s) => t - s < 1).length);
  }
  assert.ok(worst <= 2 * LIMITS.flashesPerSecond, `${worst} swings in one second`);
});

test("mean power is capped", () => {
  const show = bake(`clip(0, END, WHITE);`);
  assert.ok(show.stats.powerCapped > 0);
  assert.ok(mean(show.frame(5).rgb) <= LIMITS.power * 255 + 1);
});

test("clips land on musical positions and blend in order", () => {
  const show = bake(
    `clip(start(1), END, hex("#ff0000"), { name: "Chorus" });
     clip(drop(0) - 4, drop(0), WHITE * 0.2);
     clip(sec(20), sec(22), [0, 0, 1], { blend: "replace" });
     clip(sec(24), sec(26), rgb(0.5, 1, 1), { blend: "multiply" });`,
  );
  const at = (t) => Array.from(show.frame(t).rgb.subarray(0, 3));
  assert.deepEqual(show.scenes.map((s) => [s.name, s.start]), [["Chorus", 16], ["Clip 2", 14], ["Clip 3", 20], ["Clip 4", 24]]);
  assert.deepEqual(at(15.9), [51, 51, 51]);
  assert.deepEqual(at(16), [255, 0, 0]);
  assert.deepEqual(at(21), [0, 0, 255]);
  assert.deepEqual(at(25), [128, 0, 0]);
  assert.equal(show.frame(17).index, 0);
});

test("imported events, envelopes and clip counters drive effects", () => {
  const show = bake(`clip(0, END, WHITE * exp(-8 * since("kick")) * strength("kick") * (count("kick") >= 1 ? 1 : 0));`);
  const at = (t) => show.frame(t).rgb[0];
  assert.ok(at(1.02) > 100 && at(3.02) < at(1.02) && at(3.02) > 30);
  assert.ok(at(0.5) === 0 && at(2.5) < 5);
  const env = bake(`clip(0, END, [1, 0, 0] * env("drums") * label("chorus"));`);
  assert.equal(env.frame(5).rgb[0], 0);
  assert.equal(env.frame(20).rgb[0], 180);
  // Distinct strings keep distinct values.
  const labels = bake(`clip(0, END, [1, 0, 0] * label("a-b") + [0, 1, 0] * label("chorus") + [0, 0, 1] * label("a_b"));`);
  assert.deepEqual(Array.from(labels.frame(20).rgb.subarray(0, 3)), [0, 255, 0]);
});

test("errors name the line, column and a fix", () => {
  const cases = [
    [`clip(0, 4, rotat(WHITE));`, /show 2:12: unknown function 'rotat'/],
    [`clip(0, 4, WHITE + "red");`, /'\+' cannot use a string/],
    [`clip(0, 4, 0.5);`, /must give a colour; multiply/],
    [`const loop = (x) => loop(x);\nclip(0, 4, WHITE * loop(1));`, /recursion is not allowed/],
    [`clip(0, 4, WHITE * since("snare"));`, /unknown event 'snare'; available: beat, bar, section, drop, build, kick/],
    [`const glow = WHITE * t;\nclip(0, 4, glow);`, /'t' changes over time or space.*make 'glow' a function/],
    [`clip(0, 400, WHITE);`, /ok/],
    [`clip(80, 90, WHITE);`, /outside the song/],
    [`clip(0, 4, WHITE, { on: "ceiling" });`, /unknown group 'ceiling'; choose room, windows, bars/],
    [`clip(0, 4, WHITE, { blend: "dodge" });`, /blend is one of/],
    [`clip(0, 4, WHITE.w);`, /'\.w' needs a vector/],
    [`for (;;) {}`, /show 2:1: 'for' is not part of the effect language; repeat with sum/],
    [`clip(0, 4, constructor(WHITE));`, /unknown function 'constructor'/],
    [`clip(0, 4, globalThis);`, /unknown name 'globalThis'/],
    [`clip(0, 4, WHITE.constructor);`, /'\.constructor' needs a vector/],
    [`clip(0, 4, toString(WHITE));`, /unknown function 'toString'/],
    [`clip(constructor(1), 4, WHITE);`, /clip times are beat numbers/],
    [`clip(0, 4, WHITE, { on: "constructor" });`, /unknown group 'constructor'/],
    [`clip(0, 4, WHITE * hasOwnProperty);`, /unknown name 'hasOwnProperty'/],
    [`clip(0, 4, sum(100, (k) => WHITE));`, /from 1 to 64/],
    [`const g = (a) => { if (a) return WHITE; };\nclip(0, 4, g(1));`, /every path/],
    [`const f = 1;`, /'f' is already a context name \(fixture index\)/],
    [`const ripple = (x) => x;`, /already defined \(by the library/],
  ];
  for (const [body, pattern] of cases) {
    if (String(pattern) === "/ok/") {
      // Clips may run past the end; they are cut at the song's end.
      assert.equal(bake(body).scenes[0].end, 32);
      continue;
    }
    assert.match(errorOf(body), pattern, body);
  }
});

test("the reference documents every context name", () => {
  const ref = reference();
  for (const name of ["p", "u", "beat", "cb", "cp", "t"]) assert.ok(ref.context[name]);
  assert.ok(Object.keys(ref.functions).some((k) => k.includes("prev")));
});
