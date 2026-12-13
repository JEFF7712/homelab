// Offline motion diagnostics over rendered frames. These are heuristics for
// revision, not a photosensitivity certification or a perceptual model.
import { compile } from "./score.js";

const rate = 30;

// Room mean brightness at 30 Hz and the mean per-pixel change over 0.5 s.
export function measure({ timeline, score }, bars = 4) {
  const show = compile(timeline, score, bars);
  const count = Math.floor(show.duration * rate);
  const mean = new Float64Array(count);
  const change = new Float64Array(count);
  const history = [];
  for (let i = 0; i < count; i++) {
    const { rgb } = show.frame(i / rate);
    let total = 0;
    for (const v of rgb) total += v;
    mean[i] = total / rgb.length;
    history.push(rgb);
    if (history.length > rate / 2 + 1) history.shift();
    if (history.length > rate / 2) {
      const before = history[0];
      let diff = 0;
      for (let j = 0; j < rgb.length; j++) diff += Math.abs(rgb[j] - before[j]);
      change[i] = diff / rgb.length;
    }
  }
  return { show, mean, change };
}

// After the WCAG general flash idea: a flash is a room-mean peak standing at
// least a tenth of full scale above the troughs on both sides within half a
// second. Flag any second holding more than three. Report each run once.
export function flashes(mean) {
  const threshold = 25.5;
  const peaks = [];
  for (let i = 1; i < mean.length - 1; i++) {
    if (!(mean[i] > mean[i - 1] && mean[i] >= mean[i + 1])) continue;
    let left = mean[i],
      right = mean[i];
    for (let j = i - 1; j >= Math.max(0, i - rate / 2); j--)
      left = Math.min(left, mean[j]);
    for (let j = i + 1; j <= Math.min(mean.length - 1, i + rate / 2); j++)
      right = Math.min(right, mean[j]);
    if (mean[i] - Math.max(left, right) >= threshold) peaks.push(i / rate);
  }
  const runs = [];
  for (let a = 0, b = 0; b < peaks.length; b++) {
    while (peaks[b] - peaks[a] >= 1) a++;
    if (b - a + 1 <= 3) continue;
    const last = runs.at(-1);
    if (last && peaks[a] <= last.end) last.end = peaks[b];
    else runs.push({ start: peaks[a], end: peaks[b] });
  }
  return runs;
}

// Long cues whose pixels change by under one level per half second on
// average look frozen. Skip the crossfade and the song fade-out.
export function still({ show, change }, minimum = 8, floor = 1) {
  const out = [];
  for (const [i, cue] of show.scenes.entries()) {
    const end = show.scenes[i + 1]?.start ?? show.duration;
    const a = Math.ceil((cue.start + 1) * rate),
      b = Math.floor(Math.min(end, show.duration - 2) * rate);
    if (end - cue.start < minimum || b - a < rate) continue;
    let total = 0;
    for (let k = a; k < b; k++) total += change[k];
    const average = total / (b - a);
    if (average < floor) out.push({ cue: i + 1, average });
  }
  return out;
}

export function motion(bundle, bars = 4) {
  const measured = measure(bundle, bars);
  return {
    flashes: flashes(measured.mean),
    still: still(measured),
  };
}

export function motionIssues(bundle) {
  const { flashes: runs, still: frozen } = motion(bundle);
  const issues = [];
  const stamp = (t) => t.toFixed(1) + " s";
  if (runs.length)
    issues.push(
      "More than three room-wide flashes per second at " +
        runs.map((r) => stamp(r.start) + "–" + stamp(r.end)).join(", ") +
        ". Slow those layers (more beats), lower their gain or replace pulse with a travelling effect.",
    );
  if (frozen.length)
    issues.push(
      "Long phrases " +
        frozen.map((f) => f.cue).join(",") +
        " barely move. Add a slow travelling layer or a motif with motion.",
    );
  return issues;
}
