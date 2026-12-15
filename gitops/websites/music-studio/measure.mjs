// Numbers for one passage of a baked show, per fixture group, so a director
// can check what the eye would see: how bright, how much is lit, which colour
// families, and where the light travels. With a second show baked without
// some clips, what those clips add.
import { family } from "./craft.mjs";

const RATE = 20;
const LIT = 20;
const FAMILY = ["red", "orange", "yellow-green", "green", "cyan", "blue", "violet", "pink"];
export const GROUPS = ["windows", "bars", "dining", "counter"];

const frames = (show, from, to) => {
  const out = [];
  for (let t = from; t < to; t += 1 / RATE) out.push(show.frame(t).rgb);
  return out;
};

// Brightness-weighted mean of an axis over a group's pixels, per frame.
function centroid(rgb, member, axis) {
  let w = 0,
    total = 0;
  for (const j of member) {
    const v = Math.max(rgb[j * 3], rgb[j * 3 + 1], rgb[j * 3 + 2]);
    w += v;
    total += v * axis[j];
  }
  return w > 0 ? total / w : null;
}

// How the light's centre moves along an axis: the mean speed (axis units a
// second) and the share of that motion in the net direction (1 = always one way).
function travel(series) {
  let speed = 0,
    net = 0,
    steps = 0;
  for (let k = 1; k < series.length; k++) {
    if (series[k] === null || series[k - 1] === null) continue;
    const d = series[k] - series[k - 1];
    speed += Math.abs(d);
    net += d;
    steps++;
  }
  if (!steps) return { speed: 0, oneWay: 0 };
  return { speed: +((speed / steps) * RATE).toFixed(2), oneWay: speed ? +(net / speed).toFixed(2) : 0 };
}

function group(list, member, geo) {
  let total = 0,
    peak = 0,
    lit = 0,
    count = 0;
  const families = new Float64Array(8);
  for (const rgb of list)
    for (const j of member) {
      const r = rgb[j * 3],
        g = rgb[j * 3 + 1],
        b = rgb[j * 3 + 2];
      const hi = Math.max(r, g, b);
      total += (r + g + b) / 3;
      peak = Math.max(peak, hi);
      count++;
      if (hi < LIT) continue;
      lit++;
      const k = family(r, g, b);
      if (k >= 0) families[k] += hi;
    }
  const sum = families.reduce((a, b) => a + b, 0) || 1;
  const along = travel(list.map((rgb) => centroid(rgb, member, geo.arrays.rx)));
  const up = travel(list.map((rgb) => centroid(rgb, member, geo.arrays.ry)));
  return {
    mean: Math.round(total / Math.max(1, count)),
    peak,
    lit: +(lit / Math.max(1, count)).toFixed(2),
    colours: [...families.keys()]
      .filter((k) => families[k] / sum >= 0.1)
      .sort((a, b) => families[b] - families[a])
      .map((k) => `${FAMILY[k]} ${Math.round((families[k] / sum) * 100)}%`),
    // rx runs across the room (lounge to kitchen), ry up.
    across: along,
    up,
  };
}

const members = (geo, name) => [...geo.groups[name].keys()].filter((j) => geo.groups[name][j]);

export function measure(show, geo, from, to) {
  const list = frames(show, from, to);
  return Object.fromEntries(["room", ...GROUPS].map((name) => [name, group(list, members(geo, name), geo)]));
}

// What some clips add: per group, the mean brightness they add and the share
// of pixel-frames they visibly change.
export function contribution(full, without, geo, from, to) {
  const a = frames(full, from, to),
    b = frames(without, from, to);
  return Object.fromEntries(
    ["room", ...GROUPS].map((name) => {
      const member = members(geo, name);
      let added = 0,
        changed = 0,
        count = 0;
      for (let q = 0; q < a.length; q++)
        for (const j of member) {
          let diff = 0,
            delta = 0;
          for (let c = 0; c < 3; c++) {
            const d = a[q][j * 3 + c] - b[q][j * 3 + c];
            delta += d / 3;
            diff = Math.max(diff, Math.abs(d));
          }
          added += delta;
          if (diff > LIT) changed++;
          count++;
        }
      return [name, { added: Math.round(added / Math.max(1, count)), changed: +(changed / Math.max(1, count)).toFixed(2) }];
    }),
  );
}
