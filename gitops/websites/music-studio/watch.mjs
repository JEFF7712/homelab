// See a show the way a viewer does, without a browser: small pictures of the
// room, quick enough for every eighth note of a song, beside what each
// instrument plays.
//
//   node watch.mjs film SHOW.json OUTDIR [--parts a,b] [--signals v] [--blind]
//   node watch.mjs gesture SHOW.json OUT.png EVENT FROM TO
//   node watch.mjs variants TIMELINE.json DEFS.fx OUT.png EVENT FROM TO name,name [--events FILE]
//   node watch.mjs weak SHOW.json --parts a,b
//   node watch.mjs shots SHOW.json
//   node watch.mjs room SHOW.json --parts riff
//   node watch.mjs drops SHOW.json 144,240
//
// film draws the whole song, eight bars a page. gesture draws the frames after
// several hits of one part. variants draws several candidate effects through
// the same hits. weak ranks passages that need work. shots lists one telling
// moment per clip for sim.mjs, the exact 3D room. room lists, per clip, the
// colour and light of the whole room and whether the bars answer the parts that
// matter most. drops compares the light before and after each drop (in beats).
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { createShow, geometry, playable, withSongData } from "./fx-show.js";
import { png, validate, warm } from "./production.mjs";
import { react } from "./react.mjs";

const linear = Float64Array.from({ length: 256 }, (_, v) => (v / 255) ** 2.8);
const W = 224,
  H = 112;

// The room unfolded onto one picture: the couch wall in the middle, window
// and dining rails along the ceiling, the counter low on the right. Each
// strip is drawn as tubes with the light they throw on the wall around them.
export function camera(bars = 8, width = W, height = H) {
  const { fixtures } = geometry(bars);
  const spots = [];
  let at = 0;
  const line = (count, x0, y0, x1, y1, lamps, spill) => {
    for (let k = 0; k < lamps; k++) {
      const from = at + Math.floor((k * count) / lamps),
        to = at + Math.floor(((k + 1) * count) / lamps);
      const q = (k + 0.5) / lamps;
      spots.push({ from, to, x: (x0 + (x1 - x0) * q) * width, y: (y0 + (y1 - y0) * q) * height, spill });
    }
    at += count;
  };
  let slot = 0;
  for (const [name, count, vertical] of fixtures) {
    if (vertical) {
      const x = 0.16 + (0.5 * (slot++ + 8 / bars / 2 - 0.5 + (8 - bars) / 2)) / 7;
      line(count, x, 0.72, x, 0.28, 15, 1);
    } else if (name === "Window L") line(count, 0.04, 0.07, 0.2, 0.07, 8, 0.8);
    else if (name === "Window R") line(count, 0.26, 0.07, 0.42, 0.07, 8, 0.8);
    else if (name === "Dining") line(count, 0.52, 0.07, 0.96, 0.07, 16, 0.8);
    else line(count, 0.97, 0.88, 0.72, 0.88, 14, 0.8);
  }
  const size = width * height;
  const weights = spots.map(({ x, y, spill }) => {
    const w = new Float32Array(size);
    for (let py = 0; py < height; py++)
      for (let px = 0; px < width; px++) {
        const d = ((px - x) ** 2 + (py - y) ** 2) * (W / width) ** 2;
        w[py * width + px] = 1.5 * Math.exp(-d / 2.2) + spill * (0.13 * Math.exp(-d / 90) + 0.022 * Math.exp(-d / 1500));
      }
    return w;
  });
  return (rgb) => {
    const out = new Float32Array(size * 3);
    spots.forEach(({ from, to }, s) => {
      const c = [0, 0, 0];
      for (let j = from; j < to; j++) for (let k = 0; k < 3; k++) c[k] += linear[rgb[j * 3 + k]];
      for (let k = 0; k < 3; k++) {
        const v = c[k] / (to - from);
        if (v < 0.0004) continue;
        const w = weights[s];
        for (let q = 0; q < size; q++) out[q * 3 + k] += v * w[q];
      }
    });
    // Expose like the 3D room, then encode for a screen.
    return Uint8Array.from(out, (v) => 255 * (1 - Math.exp(-2.4 * v)) ** (1 / 2.2));
  };
}

// A canvas with just enough drawing for contact sheets.
export function sheet(width, height, shade = [10, 11, 16]) {
  const stride = 1 + 3 * width,
    raw = Buffer.alloc(stride * height);
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) raw.set(shade, y * stride + 1 + 3 * x);
  const put = (x, y, c) => {
    if (x >= 0 && y >= 0 && x < width && y < height) raw.set(c, (y | 0) * stride + 1 + 3 * (x | 0));
  };
  const rect = (x, y, w, h, c) => {
    for (let b = 0; b < h; b++) for (let a = 0; a < w; a++) put(x + a, y + b, c);
  };
  const image = (x, y, w, h, data) => {
    for (let b = 0; b < h; b++)
      for (let a = 0; a < w; a++) put(x + a, y + b, data.subarray((b * w + a) * 3, (b * w + a) * 3 + 3));
  };
  // 3x5 glyphs, doubled.
  const text = (x, y, value, c = [205, 208, 220]) => {
    for (const ch of String(value).toUpperCase()) {
      const rows = GLYPHS[ch] ?? GLYPHS["?"];
      for (let b = 0; b < 5; b++) for (let a = 0; a < 3; a++) if (rows[b] & (4 >> a)) rect(x + a * 2, y + b * 2, 2, 2, c);
      x += 8;
    }
  };
  return { rect, image, text, done: () => png(width, height, raw) };
}
const GLYPHS = Object.fromEntries(
  Object.entries({
    0: "75557", 1: "26227", 2: "71747", 3: "71717", 4: "55711", 5: "74717", 6: "74757", 7: "71122", 8: "75757", 9: "75717",
    A: "25755", B: "65656", C: "34443", D: "65556", E: "74647", F: "74644", G: "34553", H: "55755", I: "72227", J: "11152",
    K: "55655", L: "44447", M: "57755", N: "65555", O: "25552", P: "65644", Q: "25563", R: "65655", S: "34216", T: "72222",
    U: "55557", V: "55552", W: "55775", X: "55255", Y: "55222", Z: "71247", ".": "00002", ":": "02020", "-": "00700", "+": "02720",
    _: "00007", "/": "11244", " ": "00000", "?": "71202", "%": "51245",
  }).map(([k, v]) => [k, Array.from(v, Number)]),
);

const COLOURS = [
  [255, 122, 72],
  [240, 240, 240],
  [176, 112, 255],
  [255, 196, 64],
  [90, 210, 255],
  [255, 105, 170],
];
const bytes = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));

// Song time of a beat index, before the first and after the last beat too.
export function clock(timeline) {
  const { beats } = timeline;
  const gaps = beats.slice(1).map((t, k) => t - beats[k]).sort((a, b) => a - b);
  const step = gaps[gaps.length >> 1];
  const time = (b) => {
    if (b < 0) return beats[0] + b * step;
    const k = Math.min(Math.floor(b), beats.length - 1);
    return beats[k] + (b - k) * ((beats[k + 1] ?? beats[k] + step) - beats[k]);
  };
  return { time, step, first: -Math.ceil(beats[0] / step / 4) * 4, last: beats.length + (timeline.duration - beats.at(-1)) / step };
}

const song = (bundle) => ({
  events: { ...bundle.timeline.events, ...bundle.score.events },
  signals: { ...bundle.timeline.signals, ...bundle.score.signals },
});

// Pages of the whole song: a row is one bar, eight pictures an eighth note
// apart taken 40 ms into the note, over lanes showing what each part plays.
export function film(show, bundle, { parts, signals = [], blind = false, rowsPerPage = 8 }) {
  const { events, signals: dense } = song(bundle);
  const { time, first, last } = clock(bundle.timeline);
  const draw = camera();
  const LANE = 7,
    left = 58;
  const lanes = [...parts.map((name) => ({ name, hits: events[name] ?? [] })), ...signals.map((name) => ({ name, level: bytes(dense[name]), fps: dense.fps }))];
  const row = H + lanes.length * LANE + 8;
  const pages = [];
  for (let from = first; from < last; from += rowsPerPage * 4) {
    const page = sheet(left + 8 * W, 16 + rowsPerPage * row);
    lanes.forEach(({ name }, k) => {
      page.rect(left + k * 200, 3, 10, 10, COLOURS[k % COLOURS.length]);
      page.text(left + 14 + k * 200, 3, blind ? "PART " + "ABCDEFGH"[k] : name.slice(0, 20));
    });
    for (let r = 0; r < rowsPerPage; r++) {
      const beat = from + r * 4;
      if (beat >= last) break;
      const y = 16 + r * row,
        a = time(beat),
        b = time(beat + 4);
      page.text(2, y + 4, "B" + beat);
      page.text(2, y + 20, `${Math.floor(Math.max(0, a) / 60)}:${(Math.max(0, a) % 60).toFixed(1).padStart(4, "0")}`);
      for (let k = 0; k < 8; k++) {
        const t = time(beat + k / 2) + 0.04;
        if (t < 0 || t > show.duration) continue;
        page.image(left + k * W, y, W, H, draw(show.frame(t).rgb));
        page.rect(left + k * W, y, 1, H, k % 2 ? [40, 42, 52] : [120, 124, 140]);
      }
      const x = (t) => left + ((t - a) / (b - a)) * 8 * W;
      lanes.forEach((lane, k) => {
        const c = COLOURS[k % COLOURS.length],
          top = y + H + 2 + k * LANE;
        if (lane.level)
          for (let px = 0; px < 8 * W; px += 2) {
            const v = lane.level[Math.round((a + ((b - a) * px) / (8 * W)) * lane.fps)] ?? 0;
            const h = Math.round((v / 255) * (LANE - 1));
            page.rect(left + px, top + LANE - 1 - h, 2, h, c);
          }
        else for (const [t, s = 1] of lane.hits) if (t >= a - 0.01 && t < b - 0.01) page.rect(x(t), top, 4 + Math.round(8 * s), LANE - 2, c);
      });
    }
    pages.push({ from, image: page.done() });
  }
  return pages;
}

const OFFSETS = [-0.025, 0, 0.025, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.45];
const rowOf = (page, draw, show, y, t, label) => {
  page.text(2, y + 4, label);
  OFFSETS.forEach((d, k) => page.image(66 + k * W, y, W, H, draw(show.frame(Math.min(show.duration, Math.max(0, t + d))).rgb)));
};
const header = (page) => OFFSETS.forEach((d, k) => page.text(70 + k * W, 3, `${Math.round(d * 1000)} MS`));

// Several hits of one part, spread over the passage, frame by frame.
export function gesture(show, hits, rows = 6) {
  const draw = camera();
  const picked = Array.from({ length: Math.min(rows, hits.length) }, (_, k) => hits[Math.floor(((k + 0.5) * hits.length) / Math.min(rows, hits.length))]);
  const page = sheet(66 + OFFSETS.length * W, 16 + picked.length * (H + 4));
  header(page);
  picked.forEach(([t], k) => rowOf(page, draw, show, 16 + k * (H + 4), t, t.toFixed(2)));
  return page.done();
}

// Candidate effects (functions of no arguments in DEFS), one block each,
// through the same two hits.
export function variants(timeline, defs, names, hits, from, to) {
  const draw = camera();
  const pair = [hits[Math.floor(hits.length * 0.3)], hits[Math.floor(hits.length * 0.3) + 1] ?? hits[0]];
  const page = sheet(66 + OFFSETS.length * W, 16 + names.length * (2 * (H + 2) + 8));
  header(page);
  names.forEach((name, k) => {
    const show = createShow(`title("Variants");\n${defs}\nclip(${from}, ${to}, ${name}());`, timeline, { bars: 8 });
    pair.forEach(([t], q) => rowOf(page, draw, show, 16 + k * (2 * (H + 2) + 8) + q * (H + 2), t, q ? "" : name));
  });
  return page.done();
}

const RATE = 20;
// Passages of eight beats ranked by what most needs work: parts the room
// ignores, little contrast in time, and looks already used elsewhere.
export function weak(show, bundle, parts) {
  const { events } = song(bundle);
  const { time, last } = clock(bundle.timeline);
  const { fixtures } = geometry(8);
  const rows = [];
  for (let beat = 0; beat + 8 <= last; beat += 8) {
    const a = time(beat),
      b = Math.min(show.duration, time(beat + 8));
    const answers = react(show, Object.fromEntries(parts.map((p) => [p, events[p] ?? []])), a, b);
    const look = new Float64Array(fixtures.length * 3 + 1),
      level = [];
    for (let t = a; t < b; t += 1 / RATE) {
      const { rgb } = show.frame(t);
      let at = 0,
        total = 0;
      fixtures.forEach(([, count], f) => {
        for (let j = at; j < at + count; j++)
          for (let c = 0; c < 3; c++) {
            const v = linear[rgb[j * 3 + c]];
            look[f * 3 + c] += v / count;
            total += v;
          }
        at += count;
      });
      level.push(total / rgb.length);
    }
    level.sort((x, y) => x - y);
    const size = Math.hypot(...look) || 1;
    rows.push({
      beat,
      time: +a.toFixed(1),
      clips: show.scenes.filter((s) => s.start < b && (s.end ?? show.duration) > a).map((s) => s.name),
      answered: Object.fromEntries(Object.entries(answers).map(([k, v]) => [k, v.best.answered])),
      light: +(100 * level[level.length >> 1]).toFixed(1),
      contrast: +(level[Math.floor(level.length * 0.95)] / Math.max(0.003, level[Math.floor(level.length * 0.2)])).toFixed(1),
      look: Array.from(look, (v) => v / size),
    });
  }
  for (const row of rows) {
    let best = 0;
    for (const other of rows)
      if (Math.abs(other.beat - row.beat) >= 32) {
        const same = row.look.reduce((s, v, k) => s + v * other.look[k], 0);
        if (same > best) [best, row.like] = [same, other.beat];
      }
    row.repeat = +best.toFixed(2);
    const heard = Object.values(row.answered);
    const ignored = heard.length ? 1 - heard.reduce((x, y) => x + y, 0) / heard.length : 0;
    row.score = +(ignored * 2 + Math.max(0, 1 - row.contrast / 6) + Math.max(0, best - 0.9) * 5 + (row.light < 1 ? 0.5 : 0)).toFixed(2);
  }
  return rows.map(({ look, ...row }) => row).sort((x, y) => y.score - x.score);
}

// One telling moment per clip: where the picture is richest, a frame that is
// bright and uneven rather than a flat flash or a gap.
export function shots(show) {
  return show.scenes
    .filter((s) => (s.end ?? show.duration) - s.start > 1.2)
    .map((s) => {
      let best = -1,
        at = s.start;
      for (let t = s.start + 0.2; t < (s.end ?? show.duration) - 0.1; t += 0.1) {
        const { rgb } = show.frame(t);
        let sum = 0,
          square = 0;
        for (const v of rgb) {
          sum += linear[v];
          square += linear[v] ** 2;
        }
        const mean = sum / rgb.length;
        const value = Math.sqrt(Math.max(0, square / rgb.length - mean * mean));
        if (value > best) [best, at] = [value, t];
      }
      return { clip: s.name, time: +at.toFixed(2) };
    });
}

const names = ["red", "orange", "yellow", "green", "cyan", "blue", "violet", "pink"];
const lightOf = (show, from, to) => {
  const c = [0, 0, 0];
  let n = 0;
  for (let t = from; t < to; t += 1 / RATE) {
    const { rgb } = show.frame(Math.min(show.duration, Math.max(0, t)));
    for (let j = 0; j < rgb.length; j += 3) for (let k = 0; k < 3; k++) c[k] += linear[rgb[j + k]];
    n += rgb.length / 3;
  }
  return c.map((v) => v / Math.max(1, n));
};
// The room's colour by hue: the light on the walls is the sum of every pixel.
export function hueName([r, g, b]) {
  const hi = Math.max(r, g, b),
    d = hi - Math.min(r, g, b);
  if (hi < 0.002) return "dark";
  if (d < 0.3 * hi) return "white";
  const h = ((hi === r ? ((g - b) / d + 6) % 6 : hi === g ? (b - r) / d + 2 : (r - g) / d + 4) * 60 + 360) % 360;
  return names[h < 12 || h >= 348 ? 0 : h < 40 ? 1 : h < 70 ? 2 : h < 160 ? 3 : h < 205 ? 4 : h < 255 ? 5 : h < 290 ? 6 : 7];
}

export function room(show, bundle, parts) {
  const { events } = song(bundle);
  return show.scenes
    .filter((s) => (s.end ?? show.duration) - s.start > 1.5)
    .map((s) => {
      const end = s.end ?? show.duration,
        c = lightOf(show, s.start, end);
      const heard = react(show, Object.fromEntries(parts.map((p) => [p, events[p] ?? []])), s.start, end);
      return {
        time: +s.start.toFixed(1),
        clip: s.name,
        room: hueName(c),
        light: +((100 * (c[0] + c[1] + c[2])) / 3).toFixed(1),
        bars: Object.fromEntries(Object.entries(heard).map(([k, v]) => [k, v.groups.find((g) => g.group === "bars").answered])),
      };
    });
}

// Mean light of the eight beats before a drop (less the last two), its last
// half beat, its first beat and its first eight. A drop hits by contrast.
export function drops(show, bundle, beats) {
  const { time } = clock(bundle.timeline);
  const light = (a, b) => {
    const c = lightOf(show, a, b);
    return +((100 * (c[0] + c[1] + c[2])) / 3).toFixed(1);
  };
  return beats.map((d) => {
    const before = light(time(d - 8), time(d - 2)),
      after = light(time(d), time(d + 8));
    return { beat: d, before, hush: light(time(d - 0.5), time(d) - 0.03), hit: light(time(d), time(d + 1)), after, lift: +(after / Math.max(0.1, before)).toFixed(2) };
  });
}

async function main([action, file, ...args]) {
  const option = (name) => {
    const at = args.indexOf("--" + name);
    return at >= 0 ? args.splice(at, 2)[1] : undefined;
  };
  const blind = args.includes("--blind");
  if (blind) args.splice(args.indexOf("--blind"), 1);
  const parts = option("parts")?.split(",") ?? [],
    signals = option("signals")?.split(",") ?? [],
    extra = option("events");
  const json = async (path) => JSON.parse(await readFile(path, "utf8"));
  if (action === "variants") {
    const timeline = await json(file);
    const more = extra ? await json(extra) : {};
    const full = { ...timeline, events: { ...timeline.events, ...more.events }, signals: { ...timeline.signals, ...more.signals } };
    const [defs, out, event, from, to, names] = args;
    const { time } = clock(full);
    const hits = full.events[event].filter(([t]) => t >= time(+from) && t < time(+to) - 0.5);
    return writeFile(out, variants(full, await readFile(defs, "utf8"), names.split(","), hits, +from, +to));
  }
  const bundle = validate(await json(file));
  await warm(bundle, 8);
  const show = playable(bundle.timeline, bundle.score, 8);
  if (action === "film") {
    await mkdir(args[0], { recursive: true });
    for (const { from, image } of film(show, bundle, { parts, signals, blind }))
      await writeFile(`${args[0]}/film-${String(from + 100).padStart(3, "0")}.png`, image);
    return;
  }
  if (action === "gesture") {
    const [out, event, from, to] = args;
    return writeFile(out, gesture(show, song(bundle).events[event].filter(([t]) => t >= +from && t < +to)));
  }
  if (action === "weak") return console.log(weak(show, bundle, parts).map((r) => JSON.stringify(r)).join("\n"));
  if (action === "shots") return console.log(JSON.stringify(shots(show)));
  if (action === "room") return console.log(room(show, bundle, parts).map((r) => JSON.stringify(r)).join("\n"));
  if (action === "drops") return console.log(drops(show, bundle, args[0].split(",").map(Number)).map((r) => JSON.stringify(r)).join("\n"));
  throw Error("Choose film, gesture, variants, weak, shots, room or drops");
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await main(process.argv.slice(2));
