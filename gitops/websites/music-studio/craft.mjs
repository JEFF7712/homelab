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
      `More than three colour families in ${busy.join(", ")}. Keep two or three per section and change palette at section boundaries.`,
    );
  return issues;
}
