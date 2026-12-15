// The standard effect library, written in the effect language itself. Every
// show can call these, read their source and copy one under a new name to
// change it. A /// comment documents the definition that follows.
export const LIBRARY = String.raw`
/// Flat wash of a colour.
const wash = (col, level = 1) => col * level;

/// Breathing: the level follows a slow wave over the given beats.
const breathe = (col, beats = 8, lo = 0.2, hi = 1) => col * mix(lo, hi, wave(cb / beats + 0.5));

/// Slow living field of fractal noise drifting through the room, coloured by a gradient.
const drift = (pal, speed = 0.15, scale = 1.2, level = 0.6) =>
  pal(fbm(p * scale + [0, 0, t * speed], 3)) * level;

/// A gradient laid across the room along a direction (ACROSS, UP, DEPTH or any vector), slowly scrolling.
const spread = (pal, dir = ACROSS, scroll = 0.05) =>
  pal(fract(dot([rx, ry, rz], normalize(dir)) * 0.8 + cb * scroll / 4));

/// A soft band of light crossing the room along a direction, one pass every given beats.
const sweep = (pal, dir = ACROSS, beats = 4, width = 0.15) => {
  const head = fract(cb / beats);
  return pal(head) * bell((dot([rx, ry, rz], normalize(dir)) - head * 1.4 + 0.2) / width);
};

/// Moving stripes along a direction.
const stripes = (pal, dir = ACROSS, bands = 6, speed = 0.5) => {
  const s = dot([rx, ry, rz], normalize(dir)) * bands - cb * speed;
  return pal(fract(s / bands)) * smoothstep(0.35, 0.6, tri(s));
};

/// A beam turning around a vertical axis through a point, one turn every given beats.
const lighthouse = (col, from = centre("room"), beats = 8, width = 0.06) => {
  const a = fract(atan2(z - from.z, x - from.x) / TAU - cb / beats);
  return col * bell(min(a, 1 - a) / width);
};

/// Rings expanding from a point on each event, colour moving through the gradient as they age.
const ripple = (pal, event = "beat", from = centre("bars"), speed = 4.5, width = 0.3) => {
  const age = since(event);
  return pal(clamp(age)) * bell((dist(from) - age * speed) / width) * exp(-0.8 * age) * strength(event);
};

/// The whole target flashes on each event and decays (the flash limiter caps fast repeats).
const hit = (col, event = "beat", decay = 6) => col * exp(-decay * since(event)) * strength(event);

/// A random half of the fixtures flash on each event.
const scatter = (col, event = "beat", decay = 8) =>
  col * exp(-decay * since(event)) * step(0.5, hash(f, count(event)));

/// Random pixels flash on each event and fade.
const sparkle = (col, event = "beat", density = 0.08, decay = 5) =>
  col * step(1 - density, hash(i, f, count(event))) * exp(-decay * since(event));

/// Independent stars fading in and out.
const twinkle = (pal, density = 0.15, rate = 0.5) => {
  const seed = hash(i, f);
  const cycle = t * rate + seed;
  return pal(hash(i, f, 7)) * step(1 - density, hash(i, f, floor(cycle))) * tri(fract(cycle));
};

/// A comet along each fixture in pixel order: bright head, fading tail, one pass every given beats.
const comet = (col, beats = 2, tail = 0.25, reverse = 0) => {
  const head = fract(cb / beats) * 1.3 - 0.15;
  const d = head - (reverse ? 1 - u : u);
  return col * (d < 0 ? bell(d * 40) : exp(-3 * d / tail));
};

/// A pulse climbing each fixture after every event (bars climb upward).
const rise = (col, event = "beat", speed = 2, width = 0.12) => col * bell((u - since(event) * speed) / width);

/// Each fixture fills from its start like a level meter driven by a signal.
const meter = (pal, signal = "all", gain = 1.2) => {
  const level = clamp(env(signal) * gain);
  return pal(u) * smoothstep(level + 0.04, level - 0.04, u);
};

/// Blocks of colour stepping along fixtures on each event.
const chase = (pal, size = 6, event = "beat") => {
  const k = count(event);
  return pal(fract((floor(i / size) + k) * 0.13)) * sqr((i / size + k) * 0.5);
};

/// A voice glow low on the bars that rises and brightens with the singer.
const voice = (col, signal = "vocals") => {
  const v = env(signal);
  return col * v * bell((ry - 0.25 - 0.5 * v) * 2.5) * (0.35 + 0.65 * on("bars"));
};

/// A ring closing in on a point over the clip: anticipation for a build.
const gather = (col, from = centre("room"), reach = 4) => {
  const radius = (1 - cp) * reach;
  return col * bell((dist(from) - radius) / (0.2 + 0.6 * (1 - cp))) * (0.3 + 0.7 * cp);
};

/// A burst outward from a point at the clip start: place the clip on a drop.
const burst = (pal, from = centre("room"), speed = 4, decay = 1.5) =>
  pal(clamp(ct * 0.5)) * bell((dist(from) - ct * speed) / 0.5) * exp(-decay * ct) + pal(0) * exp(-6 * ct);

/// Leaves a fading trail: its own last output, shifted along the fixture, under any colour you wrap.
const trail = (src, shift = -0.5, keep = 0.9) => max(src, self(shift) * keep);

/// Smoke: its own last output diffuses along the fixture and fades under any colour you wrap.
const smoke = (src, keep = 0.96, spread = 1) =>
  max(src, (self(-spread) + self(spread) + self(0)) * (keep / 3));

/// Fire fed at the start of each fixture by a signal, rising and cooling.
const fire = (pal, signal = "all", heat = 1.2) => {
  const seed = noise(i * 0.3 - t * 6, f * 7.1, t) * env(signal) * heat * step(u, 0.12);
  const flicker = 0.86 + 0.12 * noise(i * 0.5, t * 3, f);
  return max(pal(clamp(seed)) * clamp(seed * 2), self(-1.5) * flicker);
};
/// A soft edge sweeping across the room along a direction over the clip: a transition. Reverse with a negative direction.
const wipe = (col, dir = ACROSS, soft = 0.15) => {
  const d = normalize(dir);
  const x = dot([rx, ry, rz], d) / max(0.0001, abs(d.x) + abs(d.y) + abs(d.z)) + (d.x + d.y + d.z < 0 ? 1 : 0);
  return col * smoothstep(cp * (1 + soft) + 0.0001, cp * (1 + soft) - soft, x);
};

/// A steady ring of light at a distance from a point.
const halo = (col, from = centre("bars"), radius = 1.5, width = 0.25) => col * bell((dist(from) - radius) / width);

/// Bright dots orbiting a vertical axis through a point, one turn every given beats.
const orbit = (pal, from = centre("room"), dots = 3, beats = 8, width = 0.04) =>
  sum(dots, (k) => {
    const a = fract(atan2(z - from.z, x - from.x) / TAU - cb / beats - k / dots);
    return pal(k / dots) * bell(min(a, 1 - a) / width);
  });

/// Drops falling down every fixture (bars fall top to bottom), new ones on each event.
const rain = (col, event = "beat", density = 0.3, speed = 1.2) => {
  const which = floor(count(event));
  const lit = step(1 - density, hash(f, which, 3));
  const head = 1 - since(event) * speed;
  const d = u - head;
  return col * lit * (d > 0 ? exp(-12 * d) : bell(d * 40));
};

/// An oscilloscope: each fixture scrolls a signal's recent history from its start.
const scope = (pal, signal = "all", gain = 1.4) => {
  const v = clamp(env(signal) * gain);
  return i < 1 ? pal(v) * v : self(-1);
};

/// Aurora: slow luminous curtains whose height and colour drift with noise.
const aurora = (pal, speed = 0.1, height = 0.6) => {
  const n = fbm([rx * 2.5, t * speed, rz * 2], 3);
  return pal(n) * smoothstep(height + 0.3, height - 0.2, ry + 0.4 * (n - 0.5)) * (0.4 + 0.6 * n);
};

/// A spot bouncing back and forth along each fixture, one way every given beats.
const bounce = (col, beats = 2, width = 0.06) => col * bell((u - tri(cb / (2 * beats))) / width);

/// Light opening from the middle of each fixture to both ends, once every given beats.
const split = (col, beats = 4, width = 0.08) => col * bell((abs(2 * u - 1) - fract(cb / beats)) / width);

/// A double pulse on each event, like a heartbeat.
const heartbeat = (col, event = "bar", decay = 10) => {
  const a = since(event);
  return col * (exp(-decay * a) + 0.6 * exp(-decay * abs(a - 0.18)) * step(0.18, a)) * strength(event);
};

/// Glitch: on each event random segments jump to a palette colour and fade.
const glitch = (pal, event = "beat", size = 8, density = 0.25, decay = 9) => {
  const k = count(event);
  const seg = floor(i / size);
  return pal(hash(f, seg, k + 1)) * step(1 - density, hash(seg, f, k)) * exp(-decay * since(event));
};
/// The bars fire one after another on each event, each bar a little later
/// (delay in seconds per bar). Keep delay * 8 shorter than the gap between events.
const cascade = (col, event = "beat", delay = 0.03, decay = 8, reverse = 0) => {
  const slot = (centre("bars").x - x) / 0.26 + 3.5;
  const a = since(event) - (reverse ? 7 - slot : slot) * delay;
  return col * strength(event) * (a < 0 ? 0 : exp(-decay * a)) * on("bars");
};

/// A build-up over the clip: flashes on every other event at partial level,
/// on every event in the last quarter, rising from lo to hi (pass "snare" when
/// the song has it). Follow it with slam.
const buildup = (col, event = "beat", lo = 0.25, hi = 0.6, decay = 10) => {
  const every = cp < 0.75 ? 2 : 1;
  const k = count(event);
  return col * mix(lo, hi, cp) * step(fract(k / every), 0.01) * exp(-decay * since(event));
};

/// The hit at the start of a clip: full at its first frame, settling to a
/// lower floor. Place it on a drop's first beat, after a buildup or a dark bar.
const slam = (col, floor = 0.3, decay = 3) => col * (floor + (1 - floor) * exp(-decay * ct));

/// Instrument rig: a punch for a drum hit (pass "kick"). The whole fixture
/// flashes and light bursts outward from its middle; strength scales it.
const punch = (col, event = "beat", decay = 9, spread = 3) => {
  const a = since(event);
  const ring = bell((abs(2 * u - 1) - a * spread) / 0.25);
  return col * strength(event) * exp(-decay * a) * (0.55 + 0.45 * ring);
};

/// Instrument rig: a slap for a snare or clap (pass "snare"). A fast top-to-bottom flash with a white core.
const slap = (col, event = "beat", decay = 14) => {
  const a = since(event);
  const sweep = bell((1 - u - a * 8) / 0.35);
  return (col + WHITE * 0.5 * sweep) * strength(event) * exp(-decay * a) * (0.4 + 0.6 * sweep);
};

/// Instrument rig: a riff (pass "other", "guitar", ...). Every note launches a
/// bright dot along each fixture, alternating direction; wrap in trail(...) for tails.
const riff = (pal, event = "beat", width = 0.05) => {
  const k = count(event);
  const a = since(event);
  const at = fract(k * 0.5) < 0.25 ? a * 2.5 : 1 - a * 2.5;
  return pal(fract(k * 0.137)) * bell((u - at) / width) * strength(event) * exp(-2.5 * a);
};

/// Instrument rig: a melody. Every note lights a dot at the note's pitch along
/// each fixture (pass its pitch signal and note event, e.g. "vocals.pitch", "vocal").
const melody = (pal, pitch, event = "beat", width = 0.05) => {
  const a = since(event);
  return pal(fract(count(event) * 0.137)) * bell((u - (0.1 + 0.8 * env(pitch))) / width) * strength(event) * exp(-3 * a);
};

/// Instrument rig: a bassline. A broad glow that swells with the bass and moves
/// to a new place on each bass note (pass "bass" as the event), so it follows the line's rhythm.
const bassline = (pal, signal = "bass", event = "beat", width = 0.3) => {
  const v = env(signal);
  const at = 0.15 + 0.7 * hash(count(event), 5);
  return pal(clamp(0.3 + 0.7 * v)) * v * v * bell((u - at) / width) * (0.6 + 0.6 * exp(-5 * since(event)));
};

/// Instrument rig: a voice drawn across the couch bars as its recent melody.
/// The right-hand bar sings now and each bar to the left a little earlier, so
/// the line's shape scrolls across the bars; each bar lights at the pitch of
/// its moment, thicker and brighter when louder. lo and hi are the singer's
/// range in MIDI notes (the song document lists it per section), spread over
/// the bar's height (pass "vocals.pitch").
const contour = (col, pitch, lo = 48, hi = 76, signal = "vocals", seconds = 1.4, width = 0.07) => {
  const slot = (centre("bars").x - x) / 0.26 + 3.5;
  const ago = clamp((7 - slot) / 7) * seconds;
  const v = env(signal, ago);
  const at = 0.1 + 0.8 * clamp((env(pitch, ago) * 72 + 24 - lo) / (hi - lo));
  const w = width * (0.6 + 0.9 * v);
  return col * v * (bell((u - at) / w) + 0.18 * bell((u - at) / (w * 4))) * (1 - 0.5 * ago / seconds) * on("bars");
};

/// A single band of light passing through the whole room once over the clip,
/// along a direction (ACROSS, UP, DEPTH or any vector): give it a short clip.
/// A negative direction reverses it (-UP falls from the ceiling to the floor).
const pass = (col, dir = ACROSS, width = 0.12) => {
  const d = normalize(dir);
  const at = dot([rx, ry, rz], d) / max(0.0001, abs(d.x) + abs(d.y) + abs(d.z)) + (d.x + d.y + d.z < 0 ? 1 : 0);
  return col * bell((at - (cp * 1.6 - 0.3)) / width);
};

/// Instrument rig: a narrow band that follows any voice or instrument's pitch
/// signal (e.g. "vocals.pitch") and loudness.
const band = (col, pitch, signal = "vocals", width = 0.12) =>
  col * env(signal) * bell((u - (0.1 + 0.8 * env(pitch))) / width);

`;
