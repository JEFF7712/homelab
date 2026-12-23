// timeline: c29331e118834cc5aa094e56a3f8b4fb22b886660d0ba800eff099a23be88496
// concept: The room is the band: the kick punches up from the floor, the clap slams a white curtain down, every bass note turns the room its own colour, the strings strike the couch bars like piano keys, the voice opens and closes with each syllable, and 'Flashing lights' is a camera flash jumping from wall to wall.
title("Flashing Lights");
// The room is the band. Five sounds, five moves, the same all song, so the
// ear learns what the eye will do:
//   kick    colour punches up from the floor of every bar
//   clap    a white curtain slams down from the ceiling
//   bass    owns the room's colour: each note has its own, for as long as it holds
//   strings strike whole bars like piano keys, swinging over the couch and back
//   voice   light opens and closes with every syllable, on the rails and, when
//           the strings rest, across the couch
// and every sung "Flashing lights, lights, lights" is a camera flash that
// jumps from wall to wall. Sections change who is playing, never the rules.
// The parts come from the song's own 32-beat loop: bass holds F sharp and D for
// sixteen beats, then jumps under the string riff for sixteen.
// Composed in linear light; led() encodes once.

const S = 0.663;
const led = (c) => pow(clamp(c), 1 / 2.8);
const ORANGE = [1, 0.13, 0];
const AMBER = [1, 0.34, 0.03];
const PINK = [1, 0.01, 0.26];
const VIOLET = [0.24, 0.01, 1];
const CYAN = [0, 0.5, 0.85];
const RED = [1, 0, 0.01];
const FLASH = [1, 0.9, 0.76];

const slot = () => round((centre("bars").x - x) / 0.26 + 3.5);
const couch = () => on("bars");
const rails = () => on("windows", "dining");
const low = () => on("counter");
const wall = () => on("windows") + 2 * on("dining") + 3 * on("counter");

// BASS. A colour for each note: D, F sharp, B, A, C sharp, E.
const tone = () => {
  const n0 = floor(env("bassline.note") * 6);
  return n0 < 1 ? PINK : n0 < 2 ? VIOLET : n0 < 3 ? RED : n0 < 4 ? ORANGE : n0 < 5 ? PINK : AMBER;
};
const bass = (level) => {
  const v = env("bassline.level");
  const hit = v * v;
  return tone() * hit * (couch() * 0.2 + low() * 0.8 + rails() * 0.14) * level;
};
// KICK. A piston: full to its height at once, falling back before the next.
const kick = (level, reach = 0.6) => {
  const a = since("boom");
  const top = reach * exp(-4.5 * a);
  return (couch() * smoothstep(top + 0.03, top - 0.03, u) * exp(-3 * a) + low() * exp(-7 * a) * 0.6) * tone() * level;
};
// CLAP. A curtain dropping the height of the bars in 60 ms, then gone.
const clap = (level) => {
  const a = since("clap");
  const drop = smoothstep(0, 0.12, u - (1 - a * 16));
  return FLASH * (couch() * drop + rails() * 0.7 + low() * 0.25) * (0.85 * exp(-17 * a) + 0.15 * exp(-9 * a)) * level;
};
// Ghost snares: a small knock at the bars' tops.
const ghost = (level) => FLASH * couch() * smoothstep(0.8, 0.86, u) * exp(-16 * since("ghost")) * strength("ghost") * level;

// STRINGS. Ten hits a bar strike ten positions, out and back across the couch.
const key = () => {
  const k = mod(count("riff") - 1, 10);
  return k < 5 ? k * 1.75 : 7 - (k - 5) * 1.75;
};
const struck = (at, width) => bell((slot() - at) / width) * couch();
// The white of the attack is gone in a blink; only the colour rings on.
const ring0 = (col, at, level) => max(col * struck(at, 0.5) * strength("riff") * exp(-4 * since("riff")) * level, self(0) * 0.84);
const strike = (col, at, level) => ring0(col, at, level) + FLASH * struck(at, 0.4) * strength("riff") * 0.55 * exp(-38 * since("riff")) * level;
const strings = (col, level = 1) => strike(col, key(), level);
// Both hands: mirrored keys, and the rails answer.
const bothHands = (col, other, level = 1) => max(strike(col, key(), level), strike(other, 7 - key(), level));
const stringRails = (col, level) => {
  const at = 0.1 + 0.8 * key() / 7;
  return col * rails() * bell((u - at) / 0.13) * exp(-6 * since("riff")) * strength("riff") * level;
};
// The held notes between riffs: a slow shimmer that follows the strings' swell.
const held = (col, level) => col * rails() * env("pad.punch") * (0.4 + 0.6 * noise(u * 5 - t * 1.5, f, t * 2)) * level;

// VOICE. An aperture: shut in the gaps, wide open on a loud syllable.
const sung = () => env("voice.punch");
const voiceRails = (col, level) => {
  const open = sung();
  return col * rails() * smoothstep(open + 0.04, open - 0.04, abs(2 * u - 1)) * step(0.05, open) * (0.25 + 0.75 * open) * level;
};
const voiceCouch = (col, level) => {
  const open = sung();
  const d = abs(slot() - 3.5);
  return couch() * mix(col, FLASH, 0.35 * exp(0 - d) * open) * smoothstep(open * 4.4 + 0.3, open * 4.4 - 0.5, d) * step(0.05, open) * (0.15 + 0.85 * open * open) * level;
};

// THE HOOK LINE. On beats 2 to 5 of every eight: couch, windows, dining, kitchen.
const call = () => mod(beat - 2, 8);
const picture = (k) => (k < 1 ? ORANGE : k < 2 ? VIOLET : k < 3 ? CYAN : PINK);
const bulb = (age, col) => (age < 0 ? BLACK : FLASH * exp(-12 * age) + col * 0.9 * exp(-1.7 * age) * smoothstep(0, 0.1, age));
const flashes = (level = 1) => bulb((call() - wall()) * S, picture(wall())) * level;
// The band ducks while the flashes go round.
const duck = () => 0.25 + 0.75 * max(smoothstep(7.6, 8, call()), smoothstep(3.8, 5.5, call()));

// Who is playing.
const drums = (level) => kick(level) + clap(level) + ghost(0.6 * level);

// ---- Intro: only strings. Each one plucks a pair of bars out of the dark.
const pluck = () => {
  const a = since("remainder");
  const k = count("remainder");
  return max(mix(AMBER, PINK, step(0.5, hash(k, 3))) * struck(mod(k * 3, 8), 0.55) * exp(-3.5 * a) * (0.4 + 0.6 * strength("remainder")), self(0) * 0.93);
};
clip(sec(0), 7.5, led(pluck() + held(VIOLET, 0.9) + low() * PINK * 0.3 + couch() * mix(PINK, VIOLET, u) * 0.05), { fade: [3, 0], name: "Strings alone" });
clip(7.5, 8, BLACK, { name: "Breath" });

// ---- Hook one. The band arrives; the riff waits sixteen beats, then strikes.
clip(8, 24, led((bass(1.2) + drums(1) + held(PINK, 0.5)) * mix(1, duck(), step(1.9, cb)) + tone() * exp(-2.2 * ct) + flashes() * step(1.9, cb)), { name: "Hook: kick, clap, bass" });
clip(24, 40, led((bass(0.75) + kick(0.75, 0.4) + clap(0.85) + strings(AMBER) + stringRails(AMBER, 0.6)) * duck() + flashes()), { name: "Hook: the strings strike" });

// ---- Verse one. Kanye takes the couch while the bass holds; strings take it back.
clip(40, 56, led(bass(0.6) + kick(0.7, 0.35) + clap(0.55) + ghost(0.5) + voiceCouch(AMBER, 1) + voiceRails(AMBER, 0.5)), { name: "Verse: the voice" });
clip(56, 72, led(bass(0.7) + kick(0.6, 0.4) + clap(0.65) + strings(CYAN) + voiceRails(AMBER, 1)), { name: "Verse: strings answer" });
clip(72, 88, led(bass(0.6) + kick(0.7, 0.35) + clap(0.55) + ghost(0.5) + voiceCouch(PINK, 1) + voiceRails(PINK, 0.5)), { name: "Verse: the voice again" });
clip(88, 92, led(bass(0.7) + kick(0.6, 0.4) + clap(0.65) + strings(CYAN) + voiceRails(PINK, 1)), { name: "Verse: strings answer" });
// "'Til I got flashed by the paparazzi": every string hit is a camera.
const shutter = () => {
  const a = since("riff");
  const k = count("riff");
  return FLASH * exp(-15 * a) * step(0.62, hash(f, k, 9)) + VIOLET * 0.3 * exp(-3 * a) * step(0.62, hash(f, k, 9));
};
clip(92, 99.5, led(shutter() + bass(0.5) + kick(0.5, 0.35)), { name: "Paparazzi" });
clip(99.5, 100, BLACK, { name: "Breath" });
clip(100, 104, led(bass(1) + drums(0.9) + bothHands(AMBER, PINK) + stringRails(AMBER, 0.8)), { name: "Hook two: in" });

// ---- Hook two: both hands on the keys.
clip(104, 120, led(bass(1.2) + drums(1) + voiceRails(PINK, 1) + voiceCouch(PINK, 0.35)), { name: "Hook two: show off" });
clip(120, 136, led((bass(0.75) + kick(0.8, 0.4) + clap(0.9) + bothHands(AMBER, PINK) + stringRails(AMBER, 0.8)) * duck() + flashes()), { name: "Hook two: both hands" });

// ---- Verse two. The same players, closer and bluer.
clip(136, 152, led(bass(0.55) + kick(0.6, 0.3) + clap(0.5) + ghost(0.5) + voiceCouch(CYAN, 0.8) + voiceRails(CYAN, 0.25)), { name: "Verse two: the voice" });
clip(152, 168, led(bass(0.7) + kick(0.6, 0.4) + clap(0.65) + strings(PINK) + voiceRails(CYAN, 1)), { name: "Verse two: strings answer" });
clip(168, 184, led(bass(0.6) + kick(0.75, 0.4) + clap(0.65) + ghost(0.6) + voiceCouch(ORANGE, 1) + voiceRails(ORANGE, 0.6)), { name: "Verse two: louder" });
clip(184, 196, led(bass(0.8) + kick(0.7, 0.45) + clap(0.75) + bothHands(PINK, CYAN, 0.9) + voiceRails(ORANGE, 1)), { name: "Verse two: both answer" });
// The band stops. One voice.
clip(196, 200, led(voiceCouch(AMBER, 1) + voiceRails(AMBER, 0.4)), { name: "Come home" });

// ---- Hook three. Everyone back on one beat.
clip(200, 216, led(bass(1.3) + drums(1) + voiceRails(PINK, 1) + held(VIOLET, 0.3) + tone() * exp(-2.2 * ct)), { name: "Hook three: the band returns" });
clip(216, 227.5, led((bass(0.75) + kick(0.8, 0.4) + clap(0.9) + bothHands(AMBER, CYAN) + stringRails(CYAN, 0.8)) * duck() + flashes()), { name: "Hook three: the strings" });
clip(227.5, 228, BLACK, { name: "Breath" });

// ---- Last hook: the same moves at the size of the room. Each kick leaves the
// couch as a ring and reaches the kitchen before the next; the keys strike
// every wall.
const ring = (level) => {
  const a = since("boom");
  const d = dist(centre("bars"));
  return (1 - couch()) * tone() * bell((d - a * 8) / 0.7) * exp(-1.2 * a) * level;
};
const everywhere = (col, level) => {
  const a = since("riff");
  return (1 - couch()) * mix(col, FLASH, 0.6 * exp(-20 * a)) * step(0.45, hash(f + floor(u * 3), count("riff"))) * exp(-6 * a) * strength("riff") * level;
};
clip(228, 232, led(bass(0.9) + kick(1, 0.5) + clap(1) + ring(1) + bothHands(AMBER, CYAN) + everywhere(AMBER, 0.8) + FLASH * exp(-7 * ct)), { name: "Last hook: in" });
clip(232, 248, led(bass(1.8) + kick(1, 1.1) + clap(1) + ring(1.3) + ghost(0.8) + voiceRails(PINK, 0.8) + voiceCouch(PINK, 0.4)), { name: "Last hook: the room" });
clip(248, 264, led((bass(0.8) + kick(1, 0.5) + clap(1) + ring(0.8) + bothHands(AMBER, CYAN, 1.2) + everywhere(AMBER, 0.9)) * (0.35 + 0.65 * duck()) + flashes(1.1)), { name: "Last hook: everything" });

// ---- Outro: the players leave one at a time; the strings are last.
clip(264, 280, led(bass(1) + kick(0.8) + clap(0.8) + held(VIOLET, 0.5)), { name: "Outro: rhythm section" });
clip(280, 296, led((bass(0.8) + clap(0.6) + kick(0.5, 0.35) + strings(AMBER) + stringRails(AMBER, 0.5)) * duck() + flashes(0.9)), { name: "Outro: the riff once more" });
clip(296, 329, led((pluck() + held(VIOLET, 0.8) + couch() * mix(PINK, VIOLET, u) * 0.2 * env("pad.punch") + low() * PINK * 0.4 * env("pad.punch")) * (1 - 0.6 * cp)), { fade: [0, 4], name: "Strings alone again" });
clip(329, END, led((FLASH * exp(-10 * ct) + ORANGE * exp(-1.1 * ct)) * couch()), { name: "The last picture" });
