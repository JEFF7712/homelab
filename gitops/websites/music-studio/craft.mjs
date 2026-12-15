// Offline craft review over rendered frames: the lighting-design habits the
// director follows (rupan agreed them 2026-12-15). Darkness before big
// moments, big moments brighter than the rest, white kept for hits, two or
// three colour families per section. Heuristics for revision, like motion.mjs.

const rate = 10;

// Hue family of one pixel (eight 45-degree families), or -1 when it is dark,
// near white or too pale to read as a colour.
export function family(r, g, b) {
  const hi = Math.max(r, g, b),
    lo = Math.min(r, g, b);
  if (hi < 40 || hi - lo < 0.35 * hi) return -1;
  const d = hi - lo;
  const h = hi === r ? ((g - b) / d + 6) % 6 : hi === g ? (b - r) / d + 2 : (r - g) / d + 4;
  return Math.floor(h / 0.75) % 8;
}

export function craft(show) {
  const count = Math.floor(show.duration * rate);
  const mean = new Float64Array(count);
  let lit = 0,
    white = 0;
  const families = show.scenes.map(() => new Float64Array(8));
  for (let q = 0; q < count; q++) {
    const t = q / rate;
    const { rgb } = show.frame(t);
    const scene = show.scenes.findIndex((s) => t >= s.start && t < (s.end ?? Infinity));
    let total = 0;
    for (let j = 0; j < rgb.length; j += 3) {
      const r = rgb[j],
        g = rgb[j + 1],
        b = rgb[j + 2];
      total += r + g + b;
      const hi = Math.max(r, g, b);
      if (hi < 60) continue;
      lit += hi;
      if (Math.min(r, g, b) > 0.75 * hi) white += hi;
      const k = family(r, g, b);
      if (k >= 0 && scene >= 0) families[scene][k] += hi;
    }
    mean[q] = total / rgb.length;
  }
  return { mean, white: lit ? white / lit : 0, families };
}

export function craftIssues(show) {
  const { mean, white, families } = craft(show);
  const issues = [];
  // Darkness: at least one near-dark moment away from the song's ends.
  const edge = 8 * rate;
  let dark = 0;
  for (let q = edge; q < mean.length - edge; q++) if (mean[q] < 6) dark++;
  if (mean.length > 4 * edge && dark < 2)
    issues.push(
      "No dark moment: cut the room to near black for a beat or a bar before the biggest moment (a BLACK clip with blend: \"replace\"), then hit.",
    );
  // Scale: the brightest long section should stand out from the typical one.
  const levels = show.scenes
    .map((s) => {
      const a = Math.floor(s.start * rate),
        b = Math.min(mean.length, Math.floor((s.end ?? show.duration) * rate));
      if (b - a < 5 * rate) return null;
      let total = 0;
      for (let q = a; q < b; q++) total += mean[q];
      return total / (b - a);
    })
    .filter((v) => v !== null)
    .sort((a, b) => a - b);
  if (levels.length >= 3) {
    const median = levels[Math.floor(levels.length / 2)],
      top = levels[levels.length - 1];
    if (top < 1.35 * median)
      issues.push(
        `The brightest section (mean ${Math.round(top)}) is barely above a typical one (${Math.round(median)}). Keep every section lit but hold verses lower so the peaks feel bigger.`,
      );
  }
  if (white > 0.15)
    issues.push(
      `Near-white is ${Math.round(white * 100)}% of the light. Keep white for hits and peaks; colour carries the rest.`,
    );
  const busy = [];
  families.forEach((f, k) => {
    const total = f.reduce((a, b) => a + b, 0);
    if (!total) return;
    const used = Array.from(f).filter((v) => v > 0.1 * total).length;
    if (used > 3) busy.push(`${show.scenes[k].name ?? k + 1} (${used})`);
  });
  if (busy.length)
    issues.push(
      `More than three colour families in ${busy.join(", ")}. Keep two or three per section and change palette where the music lands.`,
    );
  return issues;
}

// Timing: a big change in the room (brightness jumping up, or the colours
// changing) near where the music lands should land with it. Shows placed on
// detected section starts gave drops away early (We Found Love's first drop
// a bar early, STARGAZING turning red three seconds before its beat switch).
// arrivals are [seconds, strength] (the events file's arrival stream).
const WINDOW = 1.5;
const TOLERANCE = 0.35;

function series(show) {
  const count = Math.floor(show.duration * rate);
  const mean = new Float64Array(count);
  const colours = [];
  for (let q = 0; q < count; q++) {
    const { rgb } = show.frame(q / rate);
    const f = new Float64Array(8);
    let total = 0;
    for (let j = 0; j < rgb.length; j += 3) {
      const r = rgb[j],
        g = rgb[j + 1],
        b = rgb[j + 2];
      total += r + g + b;
      const k = family(r, g, b);
      if (k >= 0) f[k] += Math.max(r, g, b);
    }
    mean[q] = total / rgb.length;
    colours.push(f);
  }
  return { mean, colours };
}

const average = (values, a, b) => {
  let s = 0;
  for (let q = a; q < b; q++) s += values[q];
  return s / Math.max(1, b - a);
};

const distribution = (colours, a, b) => {
  const d = new Float64Array(8);
  for (let q = Math.max(0, a); q < Math.min(colours.length, b); q++) for (let c = 0; c < 8; c++) d[c] += colours[q][c];
  const s = d.reduce((x, y) => x + y, 0);
  return s ? d.map((v) => v / s) : null;
};
// The mean hue in degrees of a family distribution (family k spans
// 45k to 45k + 45), or NaN when there is no colour.
const hueOf = (d) => {
  if (!d) return NaN;
  let x = 0,
    y = 0;
  d.forEach((v, k) => {
    const a = ((k * 45 + 22.5) * Math.PI) / 180;
    x += v * Math.cos(a);
    y += v * Math.sin(a);
  });
  return ((Math.atan2(y, x) * 180) / Math.PI + 360) % 360;
};
const arc = (a, b) => (Number.isNaN(a) || Number.isNaN(b) ? 360 : Math.min(Math.abs(a - b), 360 - Math.abs(a - b)));

// Big changes as [seconds, "brightness" | "colour"], at their sharpest frame.
export function changes(show, data = series(show)) {
  const { mean, colours } = data;
  const w = Math.round(WINDOW * rate);
  const score = { brightness: new Float64Array(mean.length), colour: new Float64Array(mean.length) };
  for (let q = w; q < mean.length - w; q++) {
    const before = average(mean, q - w, q),
      after = average(mean, q, q + w);
    if (after - before >= 20 && after >= 1.6 * before) score.brightness[q] = after - before;
    const a = new Float64Array(8),
      b = new Float64Array(8);
    for (let k = 0; k < w; k++)
      for (let c = 0; c < 8; c++) {
        a[c] += colours[q - w + k][c];
        b[c] += colours[q + k][c];
      }
    const sa = a.reduce((x, y) => x + y, 0),
      sb = b.reduce((x, y) => x + y, 0);
    if (sa > 0 && sb > 0) {
      let tv = 0;
      for (let c = 0; c < 8; c++) tv += Math.abs(a[c] / sa - b[c] / sb) / 2;
      if (tv >= 0.5) score.colour[q] = tv;
    }
  }
  const out = [];
  for (const kind of ["brightness", "colour"]) {
    const s = score[kind];
    for (let q = 1; q < s.length - 1; q++) {
      if (!s[q]) continue;
      let peak = true;
      for (let k = Math.max(0, q - rate); k <= Math.min(s.length - 1, q + rate); k++)
        if (s[k] > s[q] || (s[k] === s[q] && k < q)) peak = false;
      if (peak) out.push([q / rate, kind]);
    }
  }
  return out.sort((x, y) => x[0] - y[0]);
}

const clock = (t) => `${Math.floor(t / 60)}:${(t % 60).toFixed(1).padStart(4, "0")}`;

// A change counts against an arrival when it gives the arrival away (before
// it: the room already as bright as after the arrival, or already in the
// arrival's colours), or when the arrival itself passes unmarked and the
// change follows late. A build that rises toward a brighter drop is fine.
export function timingIssues(show, arrivals = [], barSeconds = 2) {
  const issues = [];
  if (!arrivals.length) return issues;
  const data = series(show);
  const found = changes(show, data);
  const w = Math.round(WINDOW * rate);
  for (const [t, kind] of found) {
    let near = null;
    for (const [a] of arrivals)
      if (Math.abs(a - t) <= 2 * barSeconds && (near === null || Math.abs(a - t) < Math.abs(near - t))) near = a;
    if (near === null || Math.abs(near - t) <= TOLERANCE) continue;
    const q = Math.round(t * rate),
      qa = Math.round(near * rate);
    if (near > t) {
      const giveaway =
        kind === "brightness"
          ? average(data.mean, q, q + w) >= 0.8 * average(data.mean, qa, qa + w)
          : (() => {
              // The change already brings in the arrival's main hue (within
              // 45 degrees; red straddles two families, so compare angles).
              const arrival = hueOf(distribution(data.colours, qa, qa + w));
              return (
                arc(hueOf(distribution(data.colours, q, q + w)), arrival) <= 45 &&
                arc(hueOf(distribution(data.colours, q - w, q)), arrival) > 45
              );
            })();
      if (!giveaway) continue;
    } else if (found.some(([u, k]) => k === kind && Math.abs(u - near) <= TOLERANCE)) continue;
    const gap = near - t;
    issues.push(
      `The ${kind === "colour" ? "colours change" : "room brightens"} at ${clock(t)}, ${Math.abs(gap).toFixed(1)} s ${gap > 0 ? "before" : "after"} the music lands at ${clock(near)}${gap > 0 ? ", giving it away" : ""}. Move it onto the arrival (check by ear when the arrival is only a stem entering); the bars before keep the old look.`,
    );
  }
  return issues;
}
