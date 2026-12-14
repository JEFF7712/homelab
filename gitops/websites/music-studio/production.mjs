// Offline tools for an agent or a human author. No model or device connection.
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { crc32, deflateSync } from "node:zlib";
import { compile, inspect, range } from "./score.js";
import { compileShow, playable } from "./fx-show.js";
export { inspect };
import { review } from "./director.mjs";
import { interpretation } from "./musicir.mjs";
import { motion } from "./motion.mjs";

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
  if (events) {
    const extra = await json(events);
    if (Math.abs(extra.duration - duration) > 0.5)
      throw Error("The events file is for a recording of another length");
    Object.assign(out, { events: extra.events, signals: extra.signals });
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
export function preview(bundle, start, end, bars = 4) {
  const show = playable(bundle.timeline, bundle.score, Number(bars));
  const [a, b] = range(show.duration, start, end);
  const width = 1024,
    stride = 1 + 3 * width;
  const height = 12 + show.fixtures.reduce((n, f) => n + f[1] + 3, 0);
  const raw = Buffer.alloc(height * stride);
  const line = (x, y, r, g, b) => {
    const k = y * stride + 1 + 3 * x;
    raw[k] = r;
    raw[k + 1] = g;
    raw[k + 2] = b;
  };
  for (let x = 0; x < width; x++) {
    const { rgb } = show.frame(a + ((b - a) * x) / width);
    let y = 12,
      j = 0;
    for (const [, count] of show.fixtures) {
      for (let n = 0; n < count; n++)
        line(x, y++, rgb[j++], rgb[j++], rgb[j++]);
      for (let n = 0; n < 3; n++) line(x, y++, 35, 38, 45);
    }
  }
  for (const s of show.scenes) {
    if (s.start < a || s.start >= b) continue;
    const x = Math.floor((width * (s.start - a)) / (b - a));
    for (let y = 0; y < 10; y++) line(x, y, 255, 255, 255);
  }
  return png(width, height, raw);
}

// Room plan frames, read left to right then down. Lounge is left, kitchen
// right, windows and dining at the top, bars and counter at the bottom.
// Bars rise upward from their base. The bar under each frame shows its
// position in the interval; a white top edge marks the first frame of a cue.
export function clip(bundle, start, end, frames = 12, bars = 4) {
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
      const c = [0, 1, 2].map((k) => Math.max(rgb[j * 3 + k], 30));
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

function png(width, height, raw) {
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

async function main([action, file, ...args]) {
  if (action === "inspect") return inspect(await timelineFor(file), ...args);
  if (action === "build") {
    const flag = args.indexOf("--events");
    const events = flag >= 0 ? args.splice(flag, 2)[1] : undefined;
    const timeline = await timelineFor(file, events),
      score = await scoreFor(args[0], timeline);
    if (args[1]) interpretation(await json(args[1]), timeline, score.title);
    return validate({ timeline, score });
  }
  if (action === "revise") return revise(await json(file), await json(args[0]));
  if (action === "preview") return preview(await json(file), ...args);
  if (action === "clip") return clip(await json(file), ...args);
  if (action === "check") {
    const bundle = validate(await json(file));
    const show = playable(bundle.timeline, bundle.score, 4);
    return {
      warnings: review(bundle),
      motion: motion(bundle),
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
  throw Error("Choose inspect, build, check, preview, clip or revise");
}
if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  const result = await main(process.argv.slice(2));
  process.stdout.write(
    Buffer.isBuffer(result) ? result : JSON.stringify(result, null, 2) + "\n",
  );
}
