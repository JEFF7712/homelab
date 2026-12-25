import { test } from "node:test";
import { react } from "./react.mjs";
import { camera, clock, drops, film, hueName, room, shots, weak } from "./watch.mjs";
import assert from "node:assert/strict";
import { inflateSync } from "node:zlib";
import { inspect, validate, revise, preview, clip, warm } from "./production.mjs";
import { createShow, playable } from "./fx-show.js";
import { motion, motionIssues } from "./motion.mjs";
import { craftIssues, timingIssues } from "./craft.mjs";
import { compile, playgroundTimeline } from "./score.js";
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

// Images show LED values (gamma 2.8) as a screen (gamma 2.2) must draw them.
const seen = (rgb) => Array.from(rgb, (v) => Math.round(255 * (v / 255) ** (2.8 / 2.2)));

test("preview is a gamma-correct time slice of the same fixture data used by playback", () => {
  const png = preview(bundle, 130, 134);
  assert.equal(png.readUInt32BE(16), 1024);
  const raw = inflateSync(png.subarray(41, 41 + png.readUInt32BE(33)));
  const rgb = seen(compile(timeline, score, 8).frame(132).rgb);
  const pixel = (x, y) =>
    raw.subarray(y * 3073 + 1 + x * 3, y * 3073 + 4 + x * 3);
  assert.deepEqual([...pixel(512, 12)], [...rgb.slice(0, 3)]);
  const last = 12 + 881 + 11 * 3 - 1;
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

// One cue on the playground clock, optionally with a faster beat grid.
function probe(cue, step = 0.5) {
  const clock = playgroundTimeline(32);
  clock.beats = Array.from({ length: 32 / step }, (_, i) => i * step);
  return {
    timeline: clock,
    score: {
      title: "Probe",
      palette: ["#3040ff", "#ff4080", "#40ffd0"],
      cues: [{ beat: null, name: "Probe", level: 1, ...cue }],
    },
  };
}
const pulse = { target: "room", signal: "drums", effect: "pulse", gain: 1 };
test("flag more than three room-wide flashes a second and pass slower pulses", () => {
  const fast = probe(
    { motif: "drift", layers: [{ ...pulse, beats: 1 }] },
    0.25,
  );
  const { flashes } = motion(fast);
  assert.equal(flashes.length, 1);
  assert.ok(flashes[0].start < 2 && flashes[0].end > 28);
  assert.match(motionIssues(fast).join(" "), /flashes per second/);
  for (const [beats, step] of [
    [1, 0.5],
    [2, 0.25],
  ])
    assert.deepEqual(
      motion(probe({ motif: "drift", layers: [{ ...pulse, beats }] }, step))
        .flashes,
      [],
    );
});
test("flag a long phrase that barely moves until a travelling layer joins it", () => {
  const frozen = probe({ motif: "voice" });
  assert.deepEqual(
    motion(frozen).still.map((s) => s.cue),
    [1],
  );
  assert.match(review(frozen).join(" "), /barely move/);
  const moving = probe({
    motif: "voice",
    layers: [
      { target: "room", signal: "other", effect: "comet", axis: "depth" },
    ],
  });
  assert.deepEqual(motion(moving).still, []);
});
test("clip frames show the room plan at the rendered values and mark cue starts", () => {
  const png = clip(bundle, 186, 190, 8);
  const width = png.readUInt32BE(16),
    height = png.readUInt32BE(20);
  assert.deepEqual([width, height], [1200, 480]);
  const raw = inflateSync(png.subarray(41, 41 + png.readUInt32BE(33)));
  const red = (x, y) => raw[y * (1 + 3 * width) + 1 + 3 * x];
  // Brightest LED red in each tile, skipping the cue edge and time bar.
  const show = compile(timeline, score, 8);
  for (let f = 0; f < 8; f++) {
    const ox = (f % 4) * 300,
      oy = Math.floor(f / 4) * 240;
    let high = 0;
    for (let y = 3; y < 226; y++)
      for (let x = 0; x < 300; x++) high = Math.max(high, red(ox + x, oy + y));
    const rgb = seen(show.frame(186 + (4 * f) / 7).rgb);
    let expected = 30;
    for (let j = 0; j < rgb.length; j += 3)
      expected = Math.max(expected, rgb[j]);
    assert.equal(high, expected, "frame " + f);
  }
  const edge = (f) => red((f % 4) * 300 + 150, Math.floor(f / 4) * 240);
  const cue = show.scenes.findIndex((s) => s.start > 186 && s.start < 190);
  assert.ok(cue > 0);
  const first = Math.ceil(((show.scenes[cue].start - 186) / 4) * 7);
  assert.equal(edge(first), 255);
  // The first frame is always marked; frames inside a cue are not.
  assert.equal(edge(0), 255);
  assert.ok(first > 1);
  assert.equal(edge(first - 1), 14);
  assert.throws(() => clip(bundle, 186, 190, 1), /frames/);
  assert.throws(() => clip(bundle, 186, 190, 49), /frames/);
});

test("the bake cache returns exactly the frames of a fresh bake", async () => {
  const program = `clip(0, END, smoke(sparkle(WHITE, "beat")) + twinkle(cyclic("#ff0000", "#0000ff")));`;
  const timeline = playgroundTimeline(16);
  // A fresh score object each time, so the second warm reads the disk cache.
  await warm({ timeline, score: { program } }, 4);
  const score = { program };
  await warm({ timeline, score }, 4);
  const cached = playable(timeline, score, 4);
  assert.deepEqual(cached.frames, createShow(program, timeline, { bars: 4 }).frames);
  // Changing anything that shapes the frames misses the cache.
  const other = { program: program.replace("#ff0000", "#00ff00") };
  await warm({ timeline, score: other }, 4);
  assert.notDeepEqual(playable(timeline, other, 4).frames, cached.frames);
});

// A stand-in show of 100 pixels whose colour is a function of time.
function flat(duration, colour, scenes) {
  return {
    duration,
    scenes,
    frame(t) {
      const [r, g, b] = colour(t);
      return { rgb: Uint8Array.from({ length: 300 }, (_, j) => [r, g, b][j % 3]) };
    },
  };
}

test("craft review asks for darkness, scale, colour and little white", () => {
  const scenes = [0, 20, 40, 60].map((start, k) => ({ name: "S" + k, start, end: start + 20 }));
  const issues = craftIssues(flat(80, () => [230, 230, 230], scenes)).join(" ");
  assert.match(issues, /No dark moment/);
  assert.match(issues, /barely above a typical one/);
  assert.match(issues, /Near-white is 100%/);
  // A rainbow section uses too many colour families.
  const hues = [[255, 0, 0], [255, 200, 0], [0, 255, 0], [0, 200, 255], [0, 0, 255], [255, 0, 200]];
  const rainbow = craftIssues(flat(80, (t) => hues[Math.floor(t * 3) % 6], scenes)).join(" ");
  assert.match(rainbow, /More than three colour families in S0 \(6\)/);
});

test("a show with a dark bar, a brighter peak and few colours passes the craft review", () => {
  const scenes = [0, 20, 40, 60].map((start, k) => ({ name: "S" + k, start, end: start + 20 }));
  const show = flat(80, (t) =>
    t >= 59 && t < 60 ? [0, 0, 0] : t >= 60 ? [255, 60, 20] : t % 2 < 1 ? [60, 20, 120] : [20, 40, 140],
  scenes);
  assert.deepEqual(craftIssues(show), []);
});

test("big changes that give an arrival away are flagged, ones on it are not", () => {
  const scenes = [{ name: "All", start: 0, end: 40 }];
  const dim = [40, 10, 90],
    drop = [255, 80, 40],
    blue = [20, 60, 200];
  const arrival = [[20, 1]];
  // The drop lands 2 s early.
  const early = flat(40, (t) => (t >= 18 ? drop : dim), scenes);
  assert.match(timingIssues(early, arrival, 2).join(" "), /room brightens at 0:18.0, 2.0 s before the music lands at 0:20.0, giving it away/);
  // On the arrival: fine.
  const onTime = flat(40, (t) => (t >= 20 ? drop : dim), scenes);
  assert.deepEqual(timingIssues(onTime, arrival, 2), []);
  // A build rising toward a brighter drop is fine.
  const build = flat(40, (t) => (t >= 20 ? drop : t >= 17 ? [70, 18, 160] : dim), scenes);
  assert.deepEqual(timingIssues(build, arrival, 2), []);
  // The drop's colour arriving 3 s early gives it away, though the brightness waits.
  const colour = flat(40, (t) => (t >= 20 ? drop : t >= 17 ? [90, 25, 12] : blue), scenes);
  assert.match(timingIssues(colour, arrival, 2).join(" "), /colours change at 0:17.0, 3.0 s before/);
  // Without arrivals there is nothing to check.
  assert.deepEqual(timingIssues(early, [], 2), []);
});

test("measure reports each group and what a left-out clip adds", async () => {
  const { measure, contribution } = await import("./measure.mjs");
  const { geometry } = await import("./fx-show.js");
  const song = playgroundTimeline(16);
  const program = `clip(0, END, hex("#ff0000") * 0.5 * on("bars"), { name: "Red bars" });
clip(0, END, WHITE * on("counter"), { name: "White counter" });`;
  const full = createShow(program, song);
  const rest = createShow(program, song, { without: ["White counter"] });
  const geo = geometry(8);
  const groups = measure(full, geo, 2, 6);
  assert.equal(groups.windows.lit, 0);
  assert.equal(groups.bars.lit, 1);
  assert.deepEqual(groups.bars.colours, ["red 100%"]);
  const adds = contribution(full, rest, geo, 2, 6);
  assert.equal(adds.counter.changed, 1);
  assert.equal(adds.bars.changed, 0);
  assert.ok(adds.counter.added > 100);
  assert.throws(() => createShow(program, song, { without: ["Nope"] }), /No clip named 'Nope'; clips: Red bars, White counter/);
});

test("a light moving one way reads as travel in that direction", async () => {
  const { measure } = await import("./measure.mjs");
  const { geometry } = await import("./fx-show.js");
  const song = playgroundTimeline(16);
  const show = createShow(`clip(0, END, WHITE * bell((rx - fract(t / 8)) / 0.05), { name: "Sweep" });`, song);
  const { room } = measure(show, geometry(8), 1, 7);
  assert.ok(room.across.oneWay > 0.8, JSON.stringify(room.across));
  assert.ok(room.across.speed > 0.05);
});

test("react tells a gesture that follows a sound from one that ignores it", () => {
  const beats = Array.from({ length: 33 }, (_, k) => k * 0.5);
  const hits = beats.slice(1, 32).map((t) => [t + 0.2, 1]);
  const flat = Buffer.alloc(170, 128).toString("base64");
  const song = { version: 2, duration: 16.5, beats, stems: { fps: 10, vocals: flat, bass: flat, drums: flat, other: flat }, sections: [], drops: [], events: { knock: hits } };
  const run = (effect) => react(createShow(`title("T"); clip(0, 32, ${effect}, { on: "bars" });`, song, { bars: 8 }), song.events, 1, 15).knock;
  const follows = run('WHITE * 0.6 * exp(-8 * since("knock"))');
  assert.equal(follows.best.group, "bars");
  assert.equal(follows.best.answered, 1);
  assert.ok(run("WHITE * 0.6 * exp(-8 * ph * 0.5)").best.answered < 0.2);
});

test("the fast room view puts light where the fixtures are and films every bar", () => {
  const look = camera(8, 224, 112);
  const lit = (from, to) => {
    const rgb = new Uint8Array(881 * 3);
    rgb.fill(255, from * 3, to * 3);
    const image = look(rgb);
    let x = 0,
      y = 0,
      total = 0;
    for (let q = 0; q < image.length; q += 3) {
      total += image[q];
      x += image[q] * ((q / 3) % 224);
      y += image[q] * Math.floor(q / 3 / 224);
    }
    return [x / total / 224, y / total / 112];
  };
  // First couch bar, last couch bar, then the counter (score order).
  assert.ok(lit(103, 163)[0] < lit(523, 583)[0]);
  assert.ok(lit(702, 881)[1] > lit(583, 702)[1]);
  const beats = Array.from({ length: 65 }, (_, k) => 1 + k * 0.5);
  const flat = Buffer.alloc(340, 128).toString("base64");
  const knock = beats.filter((_, k) => k % 2 === 0).map((t) => [t, 1]);
  const song = { version: 2, duration: 34, beats, stems: { fps: 10, vocals: flat, bass: flat, drums: flat, other: flat }, sections: [], drops: [], events: { knock } };
  const program = 'title("T"); clip(0, 32, WHITE * exp(-8 * since("knock")), { name: "Answers" }); clip(32, 64, WHITE * 0.4, { name: "Ignores" });';
  const show = createShow(program, song, { bars: 8 });
  const bundle = { timeline: song, score: { program } };
  assert.equal(clock(song).time(-2), 0);
  assert.equal(film(show, bundle, { parts: ["knock"] }).length, 3);
  assert.deepEqual(weak(show, bundle, ["knock"])[0].clips, ["Ignores"]);
  assert.deepEqual(shots(show).map((s) => s.clip), ["Answers", "Ignores"]);
  assert.deepEqual(room(show, bundle, ["knock"]).map((r) => [r.clip, r.room]), [["Answers", "white"], ["Ignores", "white"]]);
  assert.deepEqual([[0, 0.05, 1], [1, 0, 0], [0, 0, 0]].map(hueName), ["blue", "red", "dark"]);
  const loud = createShow('title("D"); clip(0, 16, WHITE * 0.3); clip(16, 32, WHITE * 0.7);', song, { bars: 8 });
  assert.ok(drops(loud, bundle, [16])[0].lift > 1.4);
});
