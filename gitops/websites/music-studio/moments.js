// Candidate light moments for a v2 timeline, for a listener to confirm.
// Several independent detectors propose times; candidates that land close
// together merge, so the listener reviews one row per musical moment and
// the saved verdicts show which detectors found it. Pure logic.

export const SCHEMA = "music-studio-moments/1";
// Candidates closer than this merge into one moment.
export const MERGE_SECONDS = 0.6;
const STEMS = ["vocals", "drums", "bass", "other"];
// The order a merged moment takes its time from: the most precise first.
const PRECISION = ["drop", "stop", "section", "surge", "fall", "stem"];

function decode(encoded) {
  return Uint8Array.from(atob(encoded), (c) => c.charCodeAt(0));
}

function percentile(values, fraction) {
  const sorted = [...values].sort((a, b) => a - b);
  return (
    sorted[Math.min(sorted.length - 1, Math.floor(fraction * sorted.length))] ??
    0
  );
}

function smooth(levels, width) {
  const out = new Float64Array(levels.length);
  let total = 0;
  for (let i = 0; i < levels.length; i++) {
    total += levels[i];
    if (i >= width) total -= levels[i - width];
    out[i] = total / Math.min(i + 1, width);
  }
  return out;
}

const mean = (levels, start, end) => {
  let total = 0;
  for (let i = start; i < end; i++) total += levels[i];
  return end > start ? total / (end - start) : 0;
};

// Section starts where the label changes (All-In-One).
function sectionCandidates(timeline) {
  const found = [];
  let previous;
  for (const s of timeline.sections ?? []) {
    if (["start", "end"].includes(s.label) || s.label === previous) continue;
    if (previous !== undefined || s.start > 1)
      found.push({
        time: s.start,
        source: "section",
        label: s.label,
        strength: 0.5,
      });
    previous = s.label;
  }
  return found;
}

// Every drop the service marked, however weak: the listener decides.
function dropCandidates(timeline) {
  return (timeline.drops ?? []).map((d) => ({
    time: d.time,
    source: "drop",
    label: "drop",
    strength: Math.min(1, Math.max(0, d.strength)),
  }));
}

// A stem coming in or dropping out, against its own range in the song,
// with hysteresis and a minimum hold so phrasing gaps do not count.
function stemCandidates(stems, fps) {
  const found = [];
  const hold = Math.round(2 * fps);
  for (const name of STEMS) {
    if (!stems[name]) continue;
    const level = smooth(decode(stems[name]), Math.round(fps));
    const peak = percentile(level, 0.9);
    if (peak < 20) continue;
    let on = level[0] >= 0.35 * peak;
    let since = 0;
    for (let i = 1; i < level.length; i++) {
      const want = on ? level[i] >= 0.12 * peak : level[i] >= 0.35 * peak;
      if (want === on) continue;
      // Only a change that lasts counts.
      const end = Math.min(level.length, i + hold);
      const after = mean(level, i, end);
      const lasts = on ? after < 0.2 * peak : after >= 0.3 * peak;
      if (!lasts || i - since < hold) continue;
      const before = mean(level, Math.max(0, i - hold), i);
      found.push({
        time: Math.max(0, (i - Math.round(fps / 2)) / fps),
        source: "stem",
        label: name + (want ? " in" : " out"),
        strength: Math.min(1, Math.abs(after - before) / peak),
      });
      on = want;
      since = i;
    }
  }
  return found;
}

function total(stems, frames) {
  const sum = new Float64Array(frames);
  for (const name of STEMS) {
    if (!stems[name]) continue;
    const levels = decode(stems[name]);
    for (let i = 0; i < frames; i++) sum[i] += levels[i] ?? 0;
  }
  return sum;
}

// A short near-silence inside loud music that comes back: the stop before
// a drop, a cut on the beat.
function stopCandidates(sum, fps) {
  const found = [];
  const floor = percentile(sum, 0.25);
  const lookback = Math.round(4 * fps);
  let i = lookback;
  while (i < sum.length) {
    const reference = mean(sum, i - lookback, i);
    if (reference <= floor || sum[i] >= 0.2 * reference) {
      i++;
      continue;
    }
    let end = i;
    while (end < sum.length && sum[end] < 0.2 * reference) end++;
    const gap = end - i;
    const back = mean(sum, end, Math.min(sum.length, end + Math.round(fps)));
    if (gap >= 2 && gap <= 3 * fps && back >= 0.6 * reference)
      found.push({
        time: i / fps,
        source: "stop",
        label: "stop",
        strength: Math.min(
          1,
          1 - Math.min(...sum.subarray(i, end)) / reference,
        ),
      });
    i = end + 1;
  }
  return found;
}

// The overall level jumping up (surge) or falling away (fall): two seconds
// after against two seconds before, local peaks at least four seconds apart.
function noveltyCandidates(sum, fps) {
  const width = Math.round(2 * fps);
  const ratio = new Float64Array(sum.length);
  const quiet = percentile(sum, 0.1) + 1;
  for (let i = width; i < sum.length - width; i++)
    ratio[i] =
      (mean(sum, i, i + width) + quiet) / (mean(sum, i - width, i) + quiet);
  const found = [];
  const gap = Math.round(4 * fps);
  for (const [source, wanted, score] of [
    ["surge", (r) => r >= 1.6, (r) => r],
    ["fall", (r) => r <= 0.55, (r) => 1 / r],
  ]) {
    let last = -gap;
    for (let i = width; i < sum.length - width; i++) {
      const r = ratio[i];
      if (!wanted(r)) continue;
      let best = true;
      for (
        let j = Math.max(width, i - gap);
        j <= Math.min(sum.length - width - 1, i + gap);
        j++
      )
        if (
          score(ratio[j]) > score(r) ||
          (score(ratio[j]) === score(r) && j < i)
        ) {
          best = false;
          break;
        }
      if (!best || i - last < gap) continue;
      last = i;
      found.push({
        time: i / fps,
        source,
        label: source,
        strength: Math.min(1, (score(r) - 1) / 2),
      });
    }
  }
  return found;
}

function nearestBeat(beats, time) {
  let best = -1;
  for (let i = 0; i < beats.length; i++)
    if (best < 0 || Math.abs(beats[i] - time) < Math.abs(beats[best] - time))
      best = i;
  return best;
}

// Every detector's proposals, merged into one list of moments in time order.
export function candidates(timeline) {
  const stems = timeline.stems ?? {};
  const fps = stems.fps ?? 10;
  const frames = Math.max(
    0,
    ...STEMS.filter((n) => stems[n]).map((n) => decode(stems[n]).length),
  );
  const sum = total(stems, frames);
  const raw = [
    ...sectionCandidates(timeline),
    ...dropCandidates(timeline),
    ...(frames ? stemCandidates(stems, fps) : []),
    ...(frames ? stopCandidates(sum, fps) : []),
    ...(frames ? noveltyCandidates(sum, fps) : []),
  ]
    .filter((c) => c.time >= 0 && c.time < timeline.duration)
    .sort((a, b) => a.time - b.time);
  const groups = [];
  for (const c of raw) {
    const group = groups.at(-1);
    if (group && c.time - group[0].time <= MERGE_SECONDS) group.push(c);
    else groups.push([c]);
  }
  const beats = timeline.beats ?? [];
  return groups.map((group, i) => {
    const lead = [...group].sort(
      (a, b) => PRECISION.indexOf(a.source) - PRECISION.indexOf(b.source),
    )[0];
    const time = Math.round(lead.time * 100) / 100;
    return {
      id: "c" + (i + 1),
      time,
      beat: beats.length ? nearestBeat(beats, time) : null,
      labels: [...new Set(group.map((c) => c.label))],
      sources: [...new Set(group.map((c) => c.source))].sort(),
      strength:
        Math.round(Math.max(...group.map((c) => c.strength)) * 100) / 100,
    };
  });
}

// The same SHA-256 the rehearsal page keys authored scores by.
export async function timelineDigest(data) {
  const { version, duration, beats, stems, sections, drops } = data;
  const bytes = new TextEncoder().encode(
    JSON.stringify({ version, duration, beats, stems, sections, drops }),
  );
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(hash), (x) =>
    x.toString(16).padStart(2, "0"),
  ).join("");
}

// A listener's review: verdicts on candidates, moments they added (key
// press times, not corrected for reaction time) and one climax.
export function emptyReview(title, digest, timeline) {
  return {
    schema: SCHEMA,
    title,
    timelineSha256: digest,
    duration: timeline.duration,
    verdicts: {},
    added: [],
    climax: null,
  };
}

export function validReview(review, digest) {
  return (
    review?.schema === SCHEMA &&
    review.timelineSha256 === digest &&
    review.verdicts &&
    typeof review.verdicts === "object" &&
    Array.isArray(review.added)
  );
}

// The candidate a listener most likely means by a key press: the latest one
// already passed within `within` seconds, else the next one within a second.
export function nearest(list, time, within = 4) {
  let pick = null;
  for (const c of list) if (c.time <= time && time - c.time <= within) pick = c;
  return pick ?? list.find((c) => c.time > time && c.time - time <= 1) ?? null;
}

// The saved file: every candidate with its verdict (null when unreviewed).
export function exportReview(review, list) {
  return {
    schema: review.schema,
    title: review.title,
    timelineSha256: review.timelineSha256,
    duration: review.duration,
    saved: new Date().toISOString(),
    candidates: list.map((c) => ({
      ...c,
      verdict: review.verdicts[c.id] ?? null,
    })),
    added: review.added,
    climax: review.climax,
  };
}
