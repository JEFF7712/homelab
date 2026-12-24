// Offline tools for an agent or a human author. No model or device connection.
import { mkdir, readdir, readFile, rm, stat, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { crc32, deflateSync } from "node:zlib";
import { compile, inspect, range, stripPaths } from "./score.js";
import {
  bakedShow,
  compileShow,
  createShow,
  geometry,
  LIMITS,
  playable,
  remember,
  withSongData,
} from "./fx-show.js";
import { reference } from "./fx-lang.js";
import { LIBRARY } from "./fx-lib.js";
import { timelineId } from "./room-show.mjs";
export { inspect };
import { review } from "./director.mjs";
import { interpretation } from "./musicir.mjs";
import { motion } from "./motion.mjs";
import { craftIssues, timingIssues } from "./craft.mjs";
import { contribution, measure } from "./measure.mjs";
import { react } from "./react.mjs";

// LEDs emit value^2.8 (WLED gamma) while a screen shows value^2.2: images
// convert, so a dim layer looks as dim here as it does in the room.
const SEEN = Uint8Array.from({ length: 256 }, (_, v) => Math.round(255 * (v / 255) ** (2.8 / 2.2)));

async function json(path) {
  return JSON.parse(await readFile(path, "utf8"));
}
// A timeline file, or a bundled demo by name. An events file from
// scripts/musicir/events.py adds its events and dense signals.
async function timelineFor(path, events) {
  let timeline;
  if (path === "reminder" || path === "stateside") {
    const shows = await json(new URL("shows.json", import.meta.url));
    timeline =
      path === "reminder"
        ? shows.reminder.timeline
        : await json(new URL("stateside.json", import.meta.url));
  } else timeline = await json(path);
  const { version, duration, beats, stems, sections, drops } = timeline;
  const out = { version, duration, beats, stems, sections, drops };
  // A timeline saved from Studio may already carry the served event streams.
  if (timeline.events) out.events = timeline.events;
  if (timeline.signals) out.signals = timeline.signals;
  if (events) {
    const extra = await json(events);
    if (Math.abs(extra.duration - duration) > 0.5)
      throw Error("The events file is for a recording of another length");
    out.events = { ...out.events, ...extra.events };
    out.signals = { ...out.signals, ...extra.signals };
  }
  return out;
}

// A score file: cue JSON, or an effect program (.fx) whose title() names it.
async function scoreFor(path, timeline) {
  if (!path.endsWith(".fx")) return json(path);
  const program = await readFile(path, "utf8");
  const { program: compiled } = compileShow(program, timeline);
  return { title: compiled.title, program };
}

export function validate(bundle) {
  for (const bars of [4, 8])
    if (typeof bundle.score.program === "string")
      compileShow(bundle.score.program, bundle.timeline, { bars });
    else compile(bundle.timeline, bundle.score, bars);
  return bundle;
}

// Library effects: signature, documentation and source, optionally
// filtered by words in the name or documentation.
export function library(query = "") {
  const { program } = compileShow("clip(0, 1, WHITE);", demoTimeline());
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  return program.docs
    .filter((d) => d.unit === "library")
    .map(({ name, signature, doc }) => ({ name, signature, doc, source: definition(name) }))
    .filter((d) => words.every((w) => (d.signature + " " + d.doc).toLowerCase().includes(w)));
}
function definition(name) {
  const start = LIBRARY.indexOf("\nconst " + name + " = ");
  if (start < 0) return undefined;
  const rest = LIBRARY.slice(start + 1);
  const end = rest.search(/\n(\/\/\/|const )/);
  return (end < 0 ? rest : rest.slice(0, end)).trim();
}
const demoTimeline = () => ({
  version: 2,
  duration: 8,
  beats: [0, 0.5, 1, 1.5],
  stems: { fps: 10 },
  sections: [],
  drops: [],
});

// Bakes shared across tool runs: check, preview and clip of one revision
// render once. The key covers the engine sources, the program, its song
// data, the timeline, the bar count and the output limits, so a hit returns
// exactly the frames a fresh bake would.
const BAKES = join(tmpdir(), "music-studio-bakes");
const ENGINE = ["fx-lang.js", "fx-lib.js", "fx-show.js", "score.js", "installation.js"];
export async function warm(bundle, bars) {
  const { timeline, score } = bundle;
  if (typeof score?.program !== "string") return;
  const hash = createHash("sha256");
  for (const file of ENGINE) hash.update(await readFile(new URL(file, import.meta.url)));
  hash.update(JSON.stringify([score.program, score.events, score.signals, timeline, bars, LIMITS]));
  const key = hash.digest("hex").slice(0, 32);
  const meta = join(BAKES, key + ".json"),
    frames = join(BAKES, key + ".bin");
  try {
    const show = bakedShow(JSON.parse(await readFile(meta, "utf8")), new Uint8Array(await readFile(frames)), withSongData(timeline, score));
    remember(timeline, score, bars, show);
    return;
  } catch {
    // Not cached yet.
  }
  const show = playable(timeline, score, bars);
  const { frames: data, frame, ...rest } = show;
  await mkdir(BAKES, { recursive: true });
  await writeFile(frames, data);
  await writeFile(meta, JSON.stringify(rest));
  // Keep the eight newest bakes (about 25 MB each).
  const entries = await Promise.all(
    (await readdir(BAKES)).filter((f) => f.endsWith(".bin")).map(async (f) => [f, (await stat(join(BAKES, f))).mtimeMs]),
  );
  for (const [f] of entries.sort((a, b) => b[1] - a[1]).slice(8))
    await Promise.all([rm(join(BAKES, f), { force: true }), rm(join(BAKES, f.replace(".bin", ".json")), { force: true })]);
}

// Fixtures with their language names, groups, pixel counts and centres.
export function installation(bars = 8) {
  const geo = geometry(bars),
    paths = stripPaths(bars);
  const round = (v) => v.map((x) => Math.round(x * 100) / 100);
  return geo.fixtureNames.map((name, k) => ({
    name,
    group: paths[k].group,
    pixels: paths[k].n,
    centre: round(geo.centres[name]),
  }));
}

// Render one effect expression over a passage as a room clip. defs are
// program text (functions, palettes) placed before it.
export function attempt(timeline, expression, from, to, { on = "room", defs = "", frames = 12, bars = 8 } = {}) {
  const program = `${defs}\ntitle("Try");\nclip(${from}, ${to},\n${expression},\n{ on: ${JSON.stringify(on)} });\n`;
  const bundle = { timeline, score: { program } };
  const show = playable(timeline, bundle.score, Number(bars));
  const { start, end } = show.scenes[0];
  return clip(bundle, start, Math.min(end, show.duration), frames, bars);
}

// Install a program bundle as the library show for its recording: a .fx
// file in shows/ whose header names the timeline. Studio and the room
// player pick it up after python -m scripts.websites.studio.
// also lists timelines of other copies of the same recording (another file
// of the same audio, analysed separately); they play this show on its own
// analysis.
export async function publish(bundle, slug, concept, also = []) {
  if (typeof bundle.score?.program !== "string") throw Error("Publish takes a program bundle from build");
  if (!/^[a-z0-9]+(-[a-z0-9]+)*$/.test(slug)) throw Error("Name the show file with lowercase words joined by '-'");
  validate(bundle);
  for (const other of also)
    if (Math.abs(other.duration - bundle.timeline.duration) > 0.05)
      throw Error("An --also copy must be the same recording (its duration differs)");
  const body = bundle.score.program.replace(/^\/\/ (timeline|concept|also): .*\n/gm, "");
  const header = [
    `// timeline: ${timelineId(bundle.timeline)}`,
    ...also.map((other) => `// also: ${timelineId(other)}`),
    ...(concept ? [`// concept: ${concept.replace(/\s+/g, " ")}`] : []),
  ];
  const path = new URL(`shows/${slug}.fx`, import.meta.url);
  await writeFile(path, header.join("\n") + "\n" + body);
  // Keep only the imported events and signals the program reads, rounded.
  const { program } = compileShow(bundle.score.program, bundle.timeline);
  const events = {},
    signals = {};
  const rate = 40;
  for (const { kind, arg } of program.slots) {
    if (kind === "env" && bundle.timeline.signals?.[arg])
      signals[arg] = resample(bundle.timeline.signals[arg], bundle.timeline.signals.fps, rate);
    else if (kind !== "env" && kind !== "label" && bundle.timeline.events?.[arg])
      events[arg] = bundle.timeline.events[arg].map(([t, s = 1]) => [Math.round(t * 1000) / 1000, Math.round(s * 100) / 100]);
  }
  const data = new URL(`shows/${slug}.data.json`, import.meta.url);
  if (Object.keys(signals).length) signals.fps = rate;
  if (Object.keys(events).length || Object.keys(signals).length)
    await writeFile(
      data,
      JSON.stringify({ ...(Object.keys(events).length ? { events } : {}), ...(Object.keys(signals).length ? { signals } : {}) }) + "\n",
    );
  else await rm(data, { force: true });
  // Keep the analysis (no audio or lyrics) so the frame regression test can
  // render this show: run UPDATE_GOLDENS=1 node --test check_golden.mjs next.
  const { version, duration, beats, stems, sections, drops } = bundle.timeline;
  await writeFile(
    new URL(`goldens/${slug}.timeline.json`, import.meta.url),
    JSON.stringify({ version, duration, beats, stems, sections, drops }) + "\n",
  );
  return { path: path.pathname, timeline: timelineId(bundle.timeline), events: Object.keys(events), signals: Object.keys(signals) };
}

// A base64 uint8 envelope at another rate, keeping each frame's peak:
// the strips show nothing finer than their frame rate.
function resample(b64, from, to) {
  const data = Buffer.from(b64, "base64");
  if (from <= to) return b64;
  const out = Buffer.alloc(Math.ceil((data.length * to) / from));
  for (let k = 0; k < out.length; k++) {
    const a = Math.floor((k * from) / to),
      b = Math.max(a + 1, Math.floor(((k + 1) * from) / to));
    let peak = 0;
    for (let q = a; q < Math.min(b, data.length); q++) peak = Math.max(peak, data[q]);
    out[k] = peak;
  }
  return out.toString("base64");
}

// Match by musical position. Never accept edits to the shared analysis or clock.
export function revise(bundle, edits) {
  validate(bundle);
  if (!Array.isArray(edits) || !edits.length) throw Error("Expected cue edits");
  const out = structuredClone(bundle);
  const seen = new Set();
  for (const { beat, changes } of edits) {
    const cue = out.score.cues.find((c) => c.beat === beat);
    if (
      !cue ||
      seen.has(beat) ||
      !changes ||
      typeof changes !== "object" ||
      Array.isArray(changes) ||
      !Object.keys(changes).length ||
      Object.keys(changes).some(
        (k) => !["motif", "level", "layers", "name"].includes(k),
      )
    )
      throw Error("Invalid or repeated edit at beat " + beat);
    seen.add(beat);
    Object.assign(cue, changes);
  }
  return validate(out);
}

function integer(n) {
  const b = Buffer.alloc(4);
  b.writeUInt32BE(n);
  return b;
}
function chunk(type, body) {
  const data = Buffer.concat([Buffer.from(type), body]);
  return Buffer.concat([integer(body.length), data, integer(crc32(data))]);
}

// One column per timestamp, one row per actual LED. White ticks mark cue starts.
// Under the fixtures, the music on the same time axis: the room's mean
// brightness, then the drums, bass, vocals and other stems' loudness. Cue
// starts are white ticks at the top; arrivals (where the music lands) are
// red ticks with a faint red line through the music rows, so a change in
// the light that misses the music shows as an edge away from the line.
const MUSIC_ROWS = [
  ["room", [255, 255, 255]],
  ["drums", [235, 235, 235]],
  ["bass", [255, 150, 60]],
  ["vocals", [255, 110, 180]],
  ["other", [90, 200, 255]],
];
const MUSIC_ROW = 10;

export function preview(bundle, start, end, bars = 8) {
  const show = playable(bundle.timeline, bundle.score, Number(bars));
  const [a, b] = range(show.duration, start, end);
  const width = 1024,
    stride = 1 + 3 * width;
  const lights = 12 + show.fixtures.reduce((n, f) => n + f[1] + 3, 0);
  const height = lights + MUSIC_ROWS.length * (MUSIC_ROW + 2);
  const raw = Buffer.alloc(height * stride);
  const line = (x, y, r, g, b) => {
    const k = y * stride + 1 + 3 * x;
    raw[k] = r;
    raw[k + 1] = g;
    raw[k + 2] = b;
  };
  for (let x = 0; x < width; x++) {
    const { rgb, levels } = show.frame(a + ((b - a) * x) / width);
    let y = 12,
      j = 0,
      total = 0;
    for (const value of rgb) total += value;
    for (const [, count] of show.fixtures) {
      for (let n = 0; n < count; n++)
        line(x, y++, SEEN[rgb[j++]], SEEN[rgb[j++]], SEEN[rgb[j++]]);
      for (let n = 0; n < 3; n++) line(x, y++, 35, 38, 45);
    }
    // The room at a mean of 0.6 (the power cap) reads full.
    const values = [Math.min(1, total / rgb.length / 255 / 0.6), ...(levels ?? [0, 0, 0, 0])];
    MUSIC_ROWS.forEach(([, [r, g, bl]], k) => {
      const v = Math.min(1, Math.max(0, values[k] ?? 0));
      for (let n = 0; n < MUSIC_ROW; n++) line(x, y + n, r * v, g * v, bl * v);
      for (let n = MUSIC_ROW; n < MUSIC_ROW + 2; n++) line(x, y + n, 35, 38, 45);
      y += MUSIC_ROW + 2;
    });
  }
  for (const s of show.scenes) {
    if (s.start < a || s.start >= b) continue;
    const x = Math.floor((width * (s.start - a)) / (b - a));
    for (let y = 0; y < 10; y++) line(x, y, 255, 255, 255);
  }
  for (const [t] of bundle.timeline.events?.arrival ?? []) {
    if (t < a || t >= b) continue;
    const x = Math.floor((width * (t - a)) / (b - a));
    for (let y = 0; y < 10; y++) line(x, y, 255, 40, 40);
    for (let y = lights; y < height; y += 2) line(x, y, 200, 30, 30);
  }
  return png(width, height, raw);
}

// Room plan frames, read left to right then down. Lounge is left, kitchen
// right, windows and dining at the top, bars and counter at the bottom.
// Bars rise upward from their base. The bar under each frame shows its
// position in the interval; a white top edge marks the first frame of a cue.
export function clip(bundle, start, end, frames = 12, bars = 8) {
  const show = playable(bundle.timeline, bundle.score, Number(bars));
  const [a, b] = range(show.duration, start, end);
  frames = Number(frames);
  if (!Number.isInteger(frames) || frames < 2 || frames > 48)
    throw Error("Choose 2 to 48 frames");
  const fw = 300,
    fh = 240,
    columns = 4,
    rows = Math.ceil(frames / columns);
  const width = fw * columns,
    height = fh * rows,
    stride = 1 + 3 * width;
  const raw = Buffer.alloc(height * stride);
  const put = (x, y, r, g, bl) => {
    if (x < 0 || y < 0 || x >= width || y >= height) return;
    const k = y * stride + 1 + 3 * x;
    raw[k] = Math.max(raw[k], r);
    raw[k + 1] = Math.max(raw[k + 1], g);
    raw[k + 2] = Math.max(raw[k + 2], bl);
  };
  // Only the upright bars rise; rails and the counter keep their plan position.
  const points = show.positions3d.flatMap((path, i) =>
    path.map(([x, y, z]) => [
      10 + ((x + 4.75) / 6.35) * (fw - 20),
      14 +
        ((z + 2.3) / 4.5) * (fh - 44) -
        (show.fixtures[i][2] ? (y - path[0][1]) * 60 : 0),
    ]),
  );
  let scene = -1;
  for (let f = 0; f < frames; f++) {
    const t = a + ((b - a) * f) / (frames - 1);
    const { rgb, index } = show.frame(Math.min(t, show.duration));
    const ox = (f % columns) * fw,
      oy = Math.floor(f / columns) * fh;
    for (let y = 0; y < fh; y++)
      for (let x = 0; x < fw; x++) put(ox + x, oy + y, 14, 15, 22);
    for (const [j, p] of points.entries()) {
      const [px, py] = p.map(Math.round);
      // Dim pixels stay visible as outlines of the fixture.
      const c = [0, 1, 2].map((k) => Math.max(SEEN[rgb[j * 3 + k]], 30));
      for (let dy = -1; dy <= 1; dy++)
        for (let dx = -1; dx <= 1; dx++) put(ox + px + dx, oy + py + dy, ...c);
    }
    const filled = Math.round(((t - a) / (b - a)) * (fw - 20));
    for (let x = 0; x < fw - 20; x++)
      for (let y = fh - 14; y < fh - 8; y++)
        put(
          ox + 10 + x,
          oy + y,
          ...(x <= filled ? [150, 150, 170] : [45, 45, 55]),
        );
    if (index !== scene)
      for (let x = 0; x < fw; x++)
        for (let y = 0; y < 3; y++) put(ox + x, oy + y, 255, 255, 255);
    scene = index;
  }
  return png(width, height, raw);
}

export function png(width, height, raw) {
  return Buffer.concat([
    Buffer.from("89504e470d0a1a0a", "hex"),
    chunk(
      "IHDR",
      Buffer.concat([
        integer(width),
        integer(height),
        Buffer.from([8, 2, 0, 0, 0]),
      ]),
    ),
    chunk("IDAT", deflateSync(raw)),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

// Pull "--name value" options out of an argument list.
// A bar's length in seconds: the median gap between downbeats.
function barSeconds(timeline) {
  const down = (timeline.downbeats ?? []).map(Number);
  const gaps = down.slice(1).map((d, k) => d - down[k]).sort((a, b) => a - b);
  return gaps.length ? gaps[gaps.length >> 1] : 2;
}

function option(args, name) {
  const at = args.indexOf("--" + name);
  return at >= 0 ? args.splice(at, 2)[1] : undefined;
}

async function main([action, file, ...args]) {
  if (action === "ref") return reference();
  if (action === "lib") {
    if (file === "show") return library().find((d) => d.name === args[0]) ?? Error("No library effect " + args[0]);
    return library([file, ...args].filter(Boolean).join(" ")).map(({ source, ...d }) => d);
  }
  if (action === "id") return timelineId(await timelineFor(file));
  if (action === "try") {
    const events = option(args, "events"),
      defs = option(args, "defs"),
      on = option(args, "on"),
      frames = option(args, "frames");
    const [expression, from, to] = args;
    return attempt(await timelineFor(file, events), expression, from, to, {
      on: on?.includes(",") ? on.split(",") : (on ?? "room"),
      defs: defs ? await readFile(defs, "utf8") : "",
      frames: frames ? Number(frames) : 12,
    });
  }
  if (action === "publish") {
    const concept = option(args, "concept");
    const also = option(args, "also");
    const copies = also ? await Promise.all(also.split(",").map((path) => timelineFor(path))) : [];
    return publish(await json(file), args[0], concept, copies);
  }
  if (action === "inspect") {
    const events = option(args, "events");
    const timeline = await timelineFor(file, events);
    return {
      ...inspect(timeline, ...args),
      // The installation as the language sees it (Studio's eight bars).
      installation: installation(),
      language: {
        groups: Object.keys(geometry(8).groups),
        events: ["beat", "bar", "section", "drop", "build", ...Object.keys(timeline.events ?? {})],
        signals: ["vocals", "bass", "drums", "other", "all", ...Object.keys(timeline.signals ?? {}).filter((k) => k !== "fps")],
      },
    };
  }
  if (action === "build") {
    const flag = args.indexOf("--events");
    const events = flag >= 0 ? args.splice(flag, 2)[1] : undefined;
    const timeline = await timelineFor(file, events),
      score = await scoreFor(args[0], timeline);
    if (args[1]) interpretation(await json(args[1]), timeline, score.title);
    return validate({ timeline, score });
  }
  if (action === "revise") return revise(await json(file), await json(args[0]));
  if (action === "preview") {
    const bundle = await json(file);
    await warm(bundle, Number(args[2] ?? 8));
    return preview(bundle, ...args);
  }
  if (action === "clip") {
    const bundle = await json(file);
    await warm(bundle, Number(args[3] ?? 8));
    return clip(bundle, ...args);
  }
  // Numbers for a passage on Studio's eight bars: per group brightness, lit
  // share, colour families and travel; --without "Clip name[,Clip name]"
  // also bakes the show without those clips and reports what they add.
  if (action === "measure") {
    const without = option(args, "without");
    const bundle = validate(await json(file));
    const [from, to] = [Number(args[0]), Number(args[1])];
    if (!(to > from)) throw Error("measure needs FROM and TO seconds");
    await warm(bundle, 8);
    const show = playable(bundle.timeline, bundle.score, 8);
    const geo = geometry(8);
    const clips = show.scenes.filter((c) => c.start < to && (c.end ?? show.duration) > from).map((c) => c.name);
    const result = { from, to, clips, groups: measure(show, geo, from, to) };
    if (without) {
      const names = without.split(",");
      const rest = createShow(bundle.score.program, withSongData(bundle.timeline, bundle.score), { bars: 8, without: names });
      result.without = { clips: names, adds: contribution(show, rest, geo, from, to), groups: measure(rest, geo, from, to) };
    }
    return result;
  }
  // Whether the room answers each sound in a passage (names default to every
  // event stream): node production.mjs react SHOW FROM TO [name,name]
  if (action === "react") {
    const bundle = validate(await json(file));
    const [from, to] = [Number(args[0]), Number(args[1])];
    if (!(to > from)) throw Error("react needs FROM and TO seconds");
    await warm(bundle, 8);
    const events = { ...bundle.timeline.events, ...bundle.score.events };
    const names = args[2] ? args[2].split(",") : Object.keys(events);
    return react(playable(bundle.timeline, bundle.score, 8), Object.fromEntries(names.map((name) => [name, events[name] ?? []])), from, to);
  }
  if (action === "check") {
    const bundle = validate(await json(file));
    await warm(bundle, 8);
    const show = playable(bundle.timeline, bundle.score, 8);
    return {
      warnings: [...review(bundle), ...craftIssues(show), ...timingIssues(show, bundle.timeline.events?.arrival ?? [], barSeconds(bundle.timeline))],
      motion: motion(bundle, 8),
      ...(show.stats ? { output: show.stats } : {}),
      cues: show.scenes.map(({ name, beat, start, end: stop }, i) => {
        const end = stop ?? show.scenes[i + 1]?.start ?? show.duration;
        let count = 0,
          peak = 0,
          total = 0;
        for (let n = 0; n < 24; n++) {
          const { rgb } = show.frame(start + ((n + 0.5) * (end - start)) / 24);
          count += rgb.length;
          for (const value of rgb) {
            peak = Math.max(peak, value);
            total += value;
          }
        }
        return {
          name,
          beat,
          start,
          peak,
          mean: Math.round(total / count),
        };
      }),
    };
  }
  throw Error("Choose ref, lib, inspect, id, try, build, check, measure, react, preview, clip, publish or revise");
}
if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  const result = await main(process.argv.slice(2));
  if (result instanceof Error) throw result;
  process.stdout.write(
    Buffer.isBuffer(result) ? result : JSON.stringify(result, null, 2) + "\n",
  );
}
