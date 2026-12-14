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
const ripple = (pal, event = "beat", from = centre("bars"), speed = 3, width = 0.25) => {
  const age = since(event);
  return pal(clamp(age)) * bell((dist(from) - age * speed) / width) * exp(-1.5 * age) * strength(event);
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

/// Keeps a fading copy of the clip's last frame shifted along the fixture: wrap any colour to leave a trail.
const trail = (src, shift = -0.5, keep = 0.9) => max(src, self(shift) * keep);

/// Lets the clip's last frame diffuse and fade like smoke: wrap any colour.
const smoke = (src, keep = 0.96, spread = 1) =>
  max(src, (self(-spread) + self(spread) + self(0)) * (keep / 3));

/// Fire fed at the start of each fixture by a signal, rising and cooling.
const fire = (pal, signal = "all", heat = 1.2) => {
  const seed = noise(i * 0.3 - t * 6, f * 7.1, t) * env(signal) * heat * step(u, 0.12);
  const flicker = 0.86 + 0.12 * noise(i * 0.5, t * 3, f);
  return max(pal(clamp(seed)) * clamp(seed * 2), self(-1.5) * flicker);
};
`;
