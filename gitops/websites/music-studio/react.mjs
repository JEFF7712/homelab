// How much the room answers each sound: the change in light in the moments
// after an event against the change while that part rests. A gesture nobody can
// connect to a sound shows up here as a ratio near 1.
import { geometry } from "./fx-show.js";

const RATE = 40;
const AHEAD = 4; // frames: a hit must show within 0.1 s
const linear = Float64Array.from({ length: 256 }, (_, v) => (v / 255) ** 2.8);

// Per fixture group and event: `ratio` of the light's rise on the event to
// its rise in the part's rests, and `answered`, the share of events beating the
// 75th percentile of those rests. `best` is the group that answers it most.
export function react(show, events, from, to, bars = 8) {
  const geo = geometry(bars);
  const groups = ["windows", "bars", "dining", "counter"];
  const a = Math.floor(from * RATE),
    n = Math.floor((to - from) * RATE);
  const frames = Array.from({ length: n + AHEAD + 1 }, (_, k) =>
    Float32Array.from(show.frame(Math.min(show.duration, (a + k) / RATE)).rgb, (v) => linear[v]),
  );
  // Light added per group between frame k-1 and the frames up to AHEAD.
  const rise = groups.map((g) => {
    const member = Array.from(geo.groups[g].keys()).filter((j) => geo.groups[g][j]);
    return Float64Array.from({ length: n }, (_, k) => {
      let best = 0;
      for (let d = 0; d < AHEAD; d++) {
        let sum = 0;
        for (const j of member)
          for (let c = 0; c < 3; c++) sum += Math.max(0, frames[k + d][j * 3 + c] - frames[Math.max(0, k - 1)][j * 3 + c]);
        best = Math.max(best, sum / member.length);
      }
      return best;
    });
  });
  const out = {};
  for (const [name, list] of Object.entries(events)) {
    const at = list.map(([t]) => Math.round(t * RATE) - a).filter((k) => k >= 0 && k < n);
    if (at.length < 3) continue;
    // The part's own rests: moments with none of its events coming or just past.
    const near = new Uint8Array(n);
    for (const k of at) near.fill(1, Math.max(0, k - AHEAD), Math.min(n, k + 2));
    const per = groups.map((g, i) => {
      const rests = Array.from(rise[i]).filter((_, k) => !near[k]).sort((x, y) => x - y);
      const base = { median: rests[rests.length >> 1] ?? 0, high: rests[Math.floor(0.75 * rests.length)] ?? 0 };
      const hits = at.map((k) => rise[i][k]).sort((x, y) => x - y);
      return {
        group: g,
        ratio: +(hits[hits.length >> 1] / Math.max(0.002, base.median)).toFixed(1),
        answered: +(hits.filter((v) => v > Math.max(0.01, base.high)).length / hits.length).toFixed(2),
      };
    });
    out[name] = { count: at.length, best: per.reduce((x, y) => (y.answered > x.answered || (y.answered === x.answered && y.ratio > x.ratio) ? y : x)), groups: per };
  }
  return out;
}
