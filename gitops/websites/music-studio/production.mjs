// Offline tools for an agent or a human author. No model or device connection.
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { crc32, deflateSync } from "node:zlib";
import { compile, effects, sources, targets } from "./score.js";
import { review } from "./director.mjs";
import { interpretation } from "./musicir.mjs";

async function json(path) {
  return JSON.parse(await readFile(path, "utf8"));
}
async function timelineFor(path) {
  if (path === "reminder")
    return (await json(new URL("shows.json", import.meta.url))).reminder
      .timeline;
  const { version, duration, beats, stems, sections, drops } = await json(path);
  return { version, duration, beats, stems, sections, drops };
}

function range(duration, start = 0, end = duration) {
  start = Number(start);
  end = Number(end);
  if (
    !Number.isFinite(start) ||
    !Number.isFinite(end) ||
    start < 0 ||
    end > duration ||
    end <= start
  )
    throw Error("Choose a nonempty interval inside the recording");
  return [start, end];
}

export function inspect(timeline, start, end) {
  const { duration, beats, sections, drops, stems } = timeline;
  const { fixtures } = compile(timeline, {
    title: "Analysis",
    palette: Array(3).fill("#000000"),
    cues: [{ beat: null, name: "Opening", motif: "drift", level: 0 }],
  });
  if (!Array.isArray(sections) || !Array.isArray(drops))
    throw Error("Expected sections and drops from a v2 timeline");
  const [a, b] = range(duration, start, end);
  const signals = sources.map((k) => Buffer.from(stems[k], "base64"));
  const rows = [];
  // Every eight detected beats, including any unmetered lead-in.
  const anchors = beats
    .map((time, beat) => ({ time, beat }))
    .filter((x) => x.beat % 8 === 0 && x.time < duration);
  if (anchors[0]?.time !== 0) anchors.unshift({ time: 0, beat: null });
  for (const [i, { time, beat }] of anchors.entries()) {
    const stop = anchors[i + 1]?.time ?? duration;
    if (time >= b || stop <= a) continue;
    const levels = signals.map((bytes) => {
      const part = bytes.subarray(Math.floor(time * 10), Math.ceil(stop * 10));
      return Math.round(
        part.reduce((x, y) => x + y, 0) / Math.max(1, part.length) / 2.55,
      );
    });
    rows.push([beat, time, ...levels]);
  }
  return {
    duration,
    fixtures: fixtures.map(([name, n]) => [name, n]),
    effects,
    targets,
    sections: sections.filter((s) => s.end > a && s.start < b),
    drops: drops.filter((d) => d.time >= a && d.build_start < b),
    columns: ["beat", "seconds", ...sources],
    eightBeatMeans: rows,
    ...(start !== undefined
      ? { beats: beats.flatMap((t, i) => (t >= a && t < b ? [[i, t]] : [])) }
      : {}),
  };
}

export function validate(bundle) {
  for (const bars of [4, 8]) compile(bundle.timeline, bundle.score, bars);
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
  const show = compile(bundle.timeline, bundle.score, Number(bars));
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
    const timeline = await timelineFor(file),
      score = await json(args[0]);
    if (args[1]) interpretation(await json(args[1]), timeline, score.title);
    return validate({ timeline, score });
  }
  if (action === "revise") return revise(await json(file), await json(args[0]));
  if (action === "preview") return preview(await json(file), ...args);
  if (action === "check") {
    const bundle = validate(await json(file));
    const show = compile(bundle.timeline, bundle.score);
    return {
      warnings: review(bundle),
      cues: show.scenes.map(({ name, beat, start }, i) => {
        const end = show.scenes[i + 1]?.start ?? show.duration;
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
  throw Error("Choose inspect, build, check, preview or revise");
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
