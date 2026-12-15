// Bake an effect-language show into frames. Every frame is rendered in order
// once, so prev() and self() see the frame before, scrubbing is a lookup and
// the room player sends exactly the frames the studio showed. Output limits
// (mean power and room-wide flashes) apply to the finished frames.
import { compileProgram, RUNTIME } from "./fx-lang.js";
import { compile, layout } from "./score.js";
import { LIBRARY } from "./fx-lib.js";

export const STEMS = ["vocals", "bass", "drums", "other"];
export const LIMITS = { power: 0.6, flash: 0.1, flashesPerSecond: 3 };

// Room geometry the language sees: groups, fixtures and per-pixel arrays.
export function geometry(bars = 8) {
  const { fixtures, pixels, positions3d } = layout(bars);
  const count = pixels.length;
  const fixtureNames = [];
  let bar = 0;
  for (const [name, , vertical] of fixtures)
    fixtureNames.push(
      vertical ? `bar${++bar}` : name === "Window L" ? "window-left" : name === "Window R" ? "window-right" : name.toLowerCase(),
    );
  const f = new Int32Array(count),
    i = new Float64Array(count),
    n = new Float64Array(count),
    start = new Int32Array(count);
  let at = 0;
  fixtures.forEach(([, size], k) => {
    for (let q = 0; q < size; q++) {
      f[at + q] = k;
      i[at + q] = q;
      n[at + q] = size;
      start[at + q] = at;
    }
    at += size;
  });
  const world = pixels.map((p) => p.world);
  const axis = (k) => {
    const v = world.map((w) => w[k]),
      lo = Math.min(...v),
      size = Math.max(...v) - lo || 1;
    return Float64Array.from(v, (x) => (x - lo) / size);
  };
  const groupOf = {
    room: () => true,
    windows: (j) => pixels[j].group === "windows",
    bars: (j) => pixels[j].group === "bars",
    dining: (j) => pixels[j].group === "dining",
    counter: (j) => pixels[j].group === "counter",
    ...Object.fromEntries(fixtureNames.map((name, k) => [name, (j) => f[j] === k])),
  };
  const groups = Object.fromEntries(
    Object.entries(groupOf).map(([name, test]) => [name, Uint8Array.from({ length: count }, (_, j) => (test(j) ? 1 : 0))]),
  );
  const centres = Object.fromEntries(
    Object.entries(groups).map(([name, member]) => {
      const points = world.filter((_, j) => member[j]);
      return [name, [0, 1, 2].map((k) => (Math.min(...points.map((p) => p[k])) + Math.max(...points.map((p) => p[k]))) / 2)];
    }),
  );
  return {
    count,
    fixtures,
    fixtureNames,
    positions3d,
    groups,
    centres,
    arrays: {
      membership: Object.values(groups),
      x: Float64Array.from(world, (w) => w[0]),
      y: Float64Array.from(world, (w) => w[1]),
      z: Float64Array.from(world, (w) => w[2]),
      u: Float64Array.from(pixels, (p) => p.u),
      i,
      n,
      f,
      rx: axis(0),
      ry: axis(1),
      rz: axis(2),
      p: world,
    },
    start,
  };
}

const decode = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));

// A pitch signal is 0 wherever the part is silent or unvoiced (breaths,
// consonants, gaps between notes), which would throw anything placed by
// pitch to the bottom and back. Hold the last sounded pitch through those
// gaps and glide between notes over about 60 ms; loudness says when the
// part is actually sounding.
export function glide(data, fps, seconds = 0.06) {
  const out = new Uint8Array(data.length);
  const k = 1 - Math.exp(-1 / (fps * seconds));
  let held = 0,
    value = 0;
  for (let q = 0; q < data.length; q++) {
    if (data[q]) held = data[q];
    if (!held) continue;
    value = value ? value + (held - value) * k : held;
    out[q] = Math.max(1, Math.round(value));
  }
  return out;
}

// Envelopes, events and the beat grid of one recording.
export function songSignals(timeline) {
  const { duration, beats, stems, sections = [], drops = [] } = timeline;
  if (!(Number.isFinite(duration) && duration > 0 && duration <= 3600))
    throw Error("Expected a timeline with a duration under an hour");
  if (!Array.isArray(beats) || beats.length < 2 || beats.some((v, i) => !Number.isFinite(v) || (i && v <= beats[i - 1])))
    throw Error("Expected an increasing beat grid");
  const envs = {};
  if (stems) {
    for (const k of STEMS) if (stems[k]) envs[k] = { fps: stems.fps, data: decode(stems[k]) };
    const present = STEMS.filter((k) => envs[k]);
    if (present.length) {
      const length = Math.min(...present.map((k) => envs[k].data.length));
      const all = new Uint8Array(length);
      for (let q = 0; q < length; q++) all[q] = present.reduce((s, k) => s + envs[k].data[q], 0) / present.length;
      envs.all = { fps: stems.fps, data: all };
    }
  }
  const dense = timeline.signals;
  if (dense)
    for (const [name, value] of Object.entries(dense))
      if (name !== "fps" && typeof value === "string")
        envs[name] = {
          fps: dense.fps,
          data: name.endsWith(".pitch") ? glide(decode(value), dense.fps) : decode(value),
        };
  const event = (pairs) => {
    const sorted = pairs.filter(([t]) => Number.isFinite(t)).sort((a, b) => a[0] - b[0]);
    return { times: Float64Array.from(sorted, (p) => p[0]), strengths: Float64Array.from(sorted, (p) => p[1] ?? 1) };
  };
  const downbeats = timeline.downbeats ?? beats.filter((_, q) => q % 4 === 0);
  const events = {
    beat: event(beats.map((t) => [t, 1])),
    bar: event(downbeats.map((t) => [t, 1])),
    section: event(sections.map((s) => [s.start, 1])),
    drop: event(drops.map((d) => [d.time, d.strength ?? 1])),
    build: event(drops.map((d) => [d.build_start, d.strength ?? 1])),
  };
  for (const [name, pairs] of Object.entries(timeline.events ?? {}))
    if (/^[a-z][a-z0-9_]*$/.test(name) && Array.isArray(pairs)) events[name] = event(pairs.map((p) => (Array.isArray(p) ? p : [p, 1])));
  const barTimes = events.bar.times.length >= 2 ? events.bar.times : Float64Array.from(downbeats);
  const grid = Float64Array.from(beats);
  return { duration, grid, barTimes, sections, drops, envs, events };
}

// Position on a grid of increasing times, extrapolating at both ends.
function position(times, t) {
  const last = times.length - 1;
  if (t <= times[0]) return (t - times[0]) / (times[1] - times[0]);
  if (t >= times[last]) return last + (t - times[last]) / (times[last] - times[last - 1]);
  let lo = 0,
    hi = last;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (times[mid] <= t) lo = mid;
    else hi = mid;
  }
  return lo + (t - times[lo]) / (times[lo + 1] - times[lo]);
}
function timeAt(times, b) {
  const last = times.length - 1;
  if (b <= 0) return times[0] + b * (times[1] - times[0]);
  if (b >= last) return times[last] + (b - last) * (times[last] - times[last - 1]);
  const lo = Math.floor(b);
  return times[lo] + (b - lo) * (times[lo + 1] - times[lo]);
}
// Index of the last time <= t, or -1.
function lastAt(times, t) {
  let lo = -1,
    hi = times.length;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (times[mid] <= t) lo = mid;
    else hi = mid;
  }
  return lo;
}

function timing(song) {
  const at = (s) => position(song.grid, s);
  const pick = (list, key) => (i) => (Number.isInteger(i) && i >= 0 && i < list.length ? at(list[i][key]) : undefined);
  return {
    first: at(0),
    last: at(song.duration),
    sec: (s) => (s >= 0 && s <= song.duration ? at(s) : undefined),
    start: pick(song.sections, "start"),
    end: pick(song.sections, "end"),
    drop: pick(song.drops, "time"),
    build: pick(song.drops, "build_start"),
  };
}

// The language's names for this room and song.
function names(geo, song) {
  return {
    groups: geo.groups,
    centres: geo.centres,
    envs: Object.keys(song.envs),
    events: Object.keys(song.events),
  };
}

// A pixel buffer that answers prev(k) and self(k) along each fixture.
class Memory {
  constructor(geo) {
    this.data = new Float32Array(geo.count * 3);
    this.start = geo.start;
    this.index = geo.arrays.i;
    this.size = geo.arrays.n;
  }
  read(j, k) {
    const d = this.data;
    if (k === 0) return [d[j * 3], d[j * 3 + 1], d[j * 3 + 2]];
    const pos = Math.min(this.size[j] - 1, Math.max(0, this.index[j] + k));
    const a = Math.floor(pos),
      t = pos - a,
      b = Math.min(this.size[j] - 1, a + 1);
    const pa = (this.start[j] + a) * 3,
      pb = (this.start[j] + b) * 3;
    return [d[pa] + (d[pb] - d[pa]) * t, d[pa + 1] + (d[pb + 1] - d[pa + 1]) * t, d[pa + 2] + (d[pb + 2] - d[pa + 2]) * t];
  }
}

// Compile a show without rendering it. Throws FxError with a position.
export function compileShow(source, timeline, { bars = 8 } = {}) {
  const geo = geometry(bars);
  const song = songSignals(timeline);
  const program = compileProgram(
    [
      { name: "library", source: LIBRARY },
      { name: "show", source },
    ],
    { ...names(geo, song), timing: timing(song) },
  );
  return { geo, song, program };
}

// Compile and bake. Returns the show interface the studio and player use.
// Frames in a show of this length; callers that preallocate (the room
// player's shared buffer) size it with this.
export const frameCount = (duration, fps = 40) => Math.floor(duration * fps) + 1;

// frames may be a preallocated buffer; progress(done) reports baked frames.
// without lists clip names to leave out (to measure what a layer adds).
export function createShow(source, timeline, { bars = 8, fps = 40, limits = LIMITS, frames: target, progress, without = [] } = {}) {
  const started = Date.now();
  const { geo, song, program } = compileShow(source, timeline, { bars });
  const names = new Set(program.clips.map((c) => c.name));
  for (const name of without)
    if (!names.has(name)) throw Error(`No clip named '${name}'; clips: ${[...names].join(", ")}`);
  const memories = program.memories.map(() => ({ read: new Memory(geo), write: new Memory(geo) }));
  const module = new Function("R", "GEO", "MEM", program.source)(RUNTIME, geo.arrays, memories);
  const clips = program.clips.map((c, k) => {
    const start = Math.max(0, timeAt(song.grid, c.from)),
      end = Math.min(song.duration, timeAt(song.grid, c.to));
    const member = new Uint8Array(geo.count);
    for (const g of c.on) geo.groups[g].forEach((v, j) => (member[j] |= v));
    const idx = Int32Array.from([...member.keys()].filter((j) => member[j]));
    return {
      ...c,
      start,
      end,
      idx,
      run: module.clips[k],
      self: program.usesSelf ? [new Memory(geo), new Memory(geo)] : null,
      memories: memories.filter((_, m) => program.memories[m] === k),
      active: false,
    };
  }).filter((c) => !without.includes(c.name));
  const total = frameCount(song.duration, fps),
    size = geo.count * 3;
  const frames = target ?? new Uint8Array(total * size);
  if (frames.length !== total * size) throw Error("The frame buffer does not fit this show");
  const acc = new Float32Array(size);
  const prev = new Memory(geo);
  module.setPrev(prev);
  const stats = { frames: total, powerCapped: 0, flashLimited: 0, limitedAt: [], peak: 0, mean: 0, nonFinite: 0 };
  const flash = { extreme: 0, direction: 0, changes: [], last: new Float32Array(size), lastLuma: 0 };
  const frame = frameState(song, fps);
  let lumaTotal = 0;
  for (let q = 0; q < total; q++) {
    const t = q / fps;
    module.setFrame(frame(t));
    acc.fill(0);
    for (const c of clips) {
      const on = t >= c.start && t < c.end;
      if (!on) {
        if (c.active) {
          c.self?.forEach((m) => m.data.fill(0));
          for (const m of c.memories) (m.read.data.fill(0), m.write.data.fill(0));
        }
        c.active = false;
        continue;
      }
      c.active = true;
      const beat = frame.beat,
        fromBeat = c.from,
        toBeat = c.to;
      const cb = beat - fromBeat;
      const [fadeIn, fadeOut] = c.fade;
      const k =
        c.gain *
        (fadeIn > 0 ? Math.min(1, cb / fadeIn) : 1) *
        (fadeOut > 0 ? Math.min(1, (toBeat - beat) / fadeOut) : 1);
      if (k <= 0) continue;
      module.setClip({
        ct: t - c.start,
        cb,
        cp: Math.min(1, Math.max(0, (t - c.start) / (c.end - c.start))),
        cl: toBeat - fromBeat,
        count: (name) => {
          const { times } = song.events[name];
          return lastAt(times, t) - lastAt(times, c.start - 1e-9);
        },
      });
      if (c.self) {
        c.run(c.idx, acc, k, c.self[0], c.self[1].data);
        c.self.reverse();
      } else c.run(c.idx, acc, k, null, null);
      for (const m of c.memories) [m.read, m.write] = [m.write, m.read];
    }
    for (let v = 0; v < size; v++) {
      const x = acc[v];
      if (!(x === x)) (stats.nonFinite++, (acc[v] = 0));
      else acc[v] = x > 0 ? (x < 1 ? x : 1) : 0;
    }
    prev.data.set(acc);
    const out = frames.subarray(q * size, (q + 1) * size);
    lumaTotal += limit(acc, out, flash, t, limits, stats);
    if (progress && (q + 1) % 200 === 0) progress(q + 1);
  }
  stats.mean = Math.round((lumaTotal / total) * 1000) / 1000;
  stats.bakeMs = Date.now() - started;
  const scenes = clips.map(({ name, start, end, from, on, blend }) => ({ name, start, end, beat: from, on, blend }));
  return bakedShow(
    {
      title: program.title,
      duration: song.duration,
      fps,
      fixtures: geo.fixtures,
      fixtureNames: geo.fixtureNames,
      positions3d: geo.positions3d,
      pixels: geo.count,
      scenes,
      stats,
    },
    frames,
    song,
  );
}

// A published program carries the events and dense signals it uses (they
// are keyed to its analysis); merge them into the timeline it plays on.
export function withSongData(timeline, score) {
  if (!score?.events && !score?.signals) return timeline;
  return {
    ...timeline,
    events: { ...timeline.events, ...score.events },
    signals: score.signals ? { ...timeline.signals, ...score.signals } : timeline.signals,
  };
}

// Either score form as a playable show: a cue score compiles and a program
// bakes. Bakes are remembered per score so tools can share one.
const playables = new WeakMap();
export function playable(timeline, score, bars = 8) {
  if (typeof score?.program !== "string") return compile(timeline, score, bars);

  const cached = playables.get(score)?.get(bars);
  if (cached?.timeline === timeline) return cached.show;
  const show = createShow(score.program, withSongData(timeline, score), { bars });
  remember(timeline, score, bars, show);
  return show;
}

// Record a show baked elsewhere (a worker or a disk cache) for playable().
export function remember(timeline, score, bars, show) {
  if (!playables.has(score)) playables.set(score, new Map());
  playables.get(score).set(bars, { timeline, show });
}

// The playable show from baked frames, also used where a worker baked them.
// song is songSignals(timeline) or the timeline itself.
export function bakedShow(meta, frames, song) {
  if (!song.grid) song = songSignals(song);
  const size = meta.pixels * 3,
    total = frames.length / size;
  if (!Number.isInteger(total) || total < 1) throw Error("Baked frames do not match the room");
  return {
    ...meta,
    frames,
    frame(t) {
      t = Math.max(0, Math.min(Number(t) || 0, meta.duration));
      const q = Math.min(total - 1, Math.floor(t * meta.fps + 1e-6));
      let index = 0;
      meta.scenes.forEach((s, k) => {
        if (t >= s.start && t < s.end) index = k;
      });
      return {
        rgb: frames.subarray(q * size, (q + 1) * size),
        index,
        beat: position(song.grid, t),
        levels: STEMS.map((k) => envValue(song.envs[k], t)),
      };
    },
  };
}

function envValue(env, t) {
  if (!env) return 0;
  const f = Math.min(env.data.length - 1, Math.max(0, t * env.fps)),
    a = Math.floor(f),
    b = Math.min(env.data.length - 1, a + 1);
  return (env.data[a] + (env.data[b] - env.data[a]) * (f - a)) / 255;
}

// Per-frame values the generated module reads.
function frameState(song, fps) {
  const state = {
    t: 0,
    beat: 0,
    ph: 0,
    bar: 0,
    bph: 0,
    sec: 0,
    sp: 0,
    dt: 1 / fps,
    env: (name) => envValue(song.envs[name], state.t),
    envAt: (name, ago) => envValue(song.envs[name], state.t - Math.min(4, Math.max(0, ago || 0))),
    since: (name) => {
      const { times } = song.events[name];
      const k = lastAt(times, state.t);
      return k < 0 ? 1000 : state.t - times[k];
    },
    until: (name) => {
      const { times } = song.events[name];
      const k = lastAt(times, state.t) + 1;
      return k >= times.length ? 1000 : times[k] - state.t;
    },
    strength: (name) => {
      const { times, strengths } = song.events[name];
      const k = lastAt(times, state.t);
      return k < 0 ? 0 : strengths[k];
    },
    label: (name) => (song.sections[state.sec]?.label === name ? 1 : 0),
  };
  const update = (t) => {
    state.t = t;
    state.beat = position(song.grid, t);
    state.ph = state.beat - Math.floor(state.beat);
    state.bar = song.barTimes.length >= 2 ? position(song.barTimes, t) : state.beat / 4;
    state.bph = state.bar - Math.floor(state.bar);
    const s = song.sections.findLastIndex((x) => x.start <= t);
    state.sec = Math.max(0, s);
    const cur = song.sections[state.sec];
    state.sp = cur ? Math.min(1, Math.max(0, (t - cur.start) / Math.max(1e-6, cur.end - cur.start))) : 0;
    update.beat = state.beat;
    return state;
  };
  return update;
}

// Room level for flash limiting: the mean channel value, as motion.mjs
// measures it, so the limiter and the review agree.
const luma = (b) => {
  let s = 0;
  for (let j = 0; j < b.length; j++) s += b[j];
  return s / b.length;
};

// Where the limiter acted, as [from, to, "power" | "flash"] runs (frames
// within a quarter second join), so a director can find them.
function mark(stats, kind, t) {
  const run = stats.limitedAt.findLast((r) => r[2] === kind);
  if (run && t - run[1] <= 0.25) run[1] = Math.round(t * 100) / 100;
  else if (stats.limitedAt.length < 100) stats.limitedAt.push([Math.round(t * 100) / 100, Math.round(t * 100) / 100, kind]);
}

// Cap mean power, then hold back room-wide luminance swings that would make
// more than flashesPerSecond flashes in any second. A flash is a pair of
// opposite swings of at least `flash` in mean luminance.
function limit(acc, out, state, t, limits, stats) {
  let mean = 0;
  for (let v = 0; v < acc.length; v++) mean += acc[v];
  mean /= acc.length;
  const scale = mean > limits.power ? limits.power / mean : 1;
  if (scale < 1) (stats.powerCapped++, mark(stats, "power", t));
  const frame = state.scratch ?? (state.scratch = new Float32Array(acc.length));
  for (let v = 0; v < acc.length; v++) frame[v] = acc[v] * scale;
  let L = luma(frame);
  const swing = L - state.extreme;
  if (state.direction !== 0 && Math.sign(swing) === state.direction) state.extreme = L;
  else if (Math.abs(swing) >= limits.flash) {
    state.changes = state.changes.filter((c) => t - c < 1);
    if (state.changes.length >= 2 * limits.flashesPerSecond) {
      // One swing too many: move only part of the way from the last frame.
      const last = state.lastLuma,
        target = state.extreme + Math.sign(swing) * limits.flash * 0.9;
      const a = Math.abs(L - last) > 1e-6 ? Math.min(1, Math.max(0, (target - last) / (L - last))) : 0;
      for (let v = 0; v < frame.length; v++) frame[v] = state.last[v] + (frame[v] - state.last[v]) * a;
      L = luma(frame);
      stats.flashLimited++;
      mark(stats, "flash", t);
    } else {
      state.changes.push(t);
      state.direction = Math.sign(swing);
      state.extreme = L;
    }
  }
  state.last.set(frame);
  state.lastLuma = L;
  for (let v = 0; v < frame.length; v++) {
    const value = Math.round(frame[v] * 255);
    out[v] = value;
    if (value > stats.peak) stats.peak = value;
  }
  return L;
}
