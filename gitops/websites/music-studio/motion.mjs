// Offline motion diagnostics over rendered frames. These are heuristics for
// revision, not a photosensitivity certification or a perceptual model.
import { playable } from "./fx-show.js";

const rate = 30;

// Room mean brightness at 30 Hz and the mean per-pixel change over 0.5 s.
export function measure({ timeline, score }, bars = 4) {
  const show = playable(timeline, score, bars);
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

// After the WCAG general flash threshold: a flash is a pair of opposite
// swings in room level of at least a tenth of full scale, measured from the
// last turning point. Flag any second holding more than three flashes (six
// swings), counted as the show renderer's limiter counts them. Report each
// run once.
export function flashes(mean) {
  const threshold = 25.5;
  let extreme = mean[0] ?? 0,
    direction = 0;
  const swings = [];
  for (let i = 1; i < mean.length; i++) {
    const swing = mean[i] - extreme;
    if (direction && Math.sign(swing) === direction) extreme = mean[i];
    else if (Math.abs(swing) >= threshold) {
      swings.push(i / rate);
      direction = Math.sign(swing);
      extreme = mean[i];
    }
  }
  const runs = [];
  for (let a = 0, b = 0; b < swings.length; b++) {
    while (swings[b] - swings[a] >= 1) a++;
    if (b - a + 1 <= 6) continue;
    const last = runs.at(-1);
    if (last && swings[a] <= last.end) last.end = swings[b];
    else runs.push({ start: swings[a], end: swings[b] });
  }
  return runs;
}

// Long cues whose pixels change by under one level per half second on
// average look frozen. Skip the crossfade and the song fade-out.
export function still({ show, change }, minimum = 8, floor = 1) {
  const out = [];
  for (const [i, cue] of show.scenes.entries()) {
    const end = cue.end ?? show.scenes[i + 1]?.start ?? show.duration;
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
