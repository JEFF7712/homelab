// timeline: c29331e118834cc5aa094e56a3f8b4fb22b886660d0ba800eff099a23be88496
// concept: The room is the band, and every sound has its own shape: the kick arches out from the couch, the clap slashes across the bars, the strings strike single bars, the voice ripples out from the centre. Where one part leads, the rest move to the rails and counter or fill its pauses; the last hook stacks up into a wheel turned by the kick that splits into two blades turned by the strings.
title("Flashing Lights");
// The room is the band. Every sound has its own shape as well as its own
// colour, the same all song:
//   kick    a shockwave arching out over the couch from the floor
//   clap    a white slash across the bars, tilting the other way each time
//   bass    the wall's colour; each new note sweeps in from the side
//   strings single bars struck in cyan, swinging over the couch and back
//   voice   a waveform that opens at the centre and ripples outward
// Every sung "Flashing lights, lights, lights" jumps wall to wall in colour;
// full white is kept for the paparazzi line and the last hook, where a wheel
// turned by the kick becomes two blades turned by the strings.
// Where one part leads (the voice in the verses, the first riff) the others
// play on the rails and the counter; as the song stacks up, so do the bars.
// The parts come from the song's own 32-beat loop. Composed in linear light.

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

const bx = () => (slot() - 3.5) * 0.26;
const by = () => y - 1.24;

// BASS. A colour for each note: D, F sharp, B, A, C sharp, E.
const tone = () => {
  const n0 = floor(env("bassline.note") * 6);
  return n0 < 1 ? PINK : n0 < 2 ? VIOLET : n0 < 3 ? RED : n0 < 4 ? ORANGE : n0 < 5 ? PINK : AMBER;
};
// The new colour crosses the couch in an eighth of a second, a bright edge
// first, and stays as long as the note does.
const bass = (level) => {
  const a = since("bassline");
  const side = mod(count("bassline"), 2) < 0.5 ? slot() / 7 : 1 - slot() / 7;
  const front = a * 8 - side;
  const hold = env("bassline.level");
  const wallLight = front > 0 ? tone() * (0.1 + 0.3 * exp(-7 * front)) * hold : self(0) * 0.9;
  return (couch() * wallLight + low() * tone() * hold * hold * 0.8 + rails() * tone() * hold * 0.12) * level;
};
// KICK. An arch thrown up from the couch's foot; at full size it runs on
// along the rails and the counter.
const arch = (from, speed, width) => bell((length([bx() - from, by() + 0.05, 0]) - 0.08 - since("boom") * speed) / width);
const kickTone = () => mix(tone(), RED, 0.35);
const kick = (level) => {
  const a = since("boom");
  return (couch() * (arch(0, 4.6, 0.17) * 1.5 * exp(-2.6 * a) + smoothstep(0.16, 0.08, u) * exp(-6 * a)) + low() * exp(-8 * a) * 0.7) * kickTone() * level;
};
// Two arches from the couch's ends, crossing.
const kickPair = (level) => {
  const a = since("boom");
  return (couch() * (arch(0 - 0.9, 5.4, 0.16) + arch(0.9, 5.4, 0.16)) * 1.4 * exp(-2.6 * a) + low() * exp(-8 * a) * 0.7) * kickTone() * level;
};
const kickRoom = (level) => {
  const a = since("boom");
  const d = dist(centre("bars"));
  return (1 - couch()) * kickTone() * bell((d - 0.6 - a * 11) / 0.8) * exp(-1.5 * a) * 1.4 * level;
};
// CLAP. The slash.
const slash = (way) => bell((u - 0.5 - way * (slot() - 3.5) * 0.13) / (0.045 + 0.1 * exp(-30 * since("clap"))));
const tilt = () => (mod(count("clap"), 2) < 0.5 ? 1 : 0 - 1);
const clap = (level) => FLASH * (couch() * slash(tilt()) * exp(-6 * since("clap")) + rails() * 0.4 * exp(-15 * since("clap"))) * level;
const slashes = (level) => FLASH * (couch() * max(slash(1), slash(0 - 1)) * exp(-6 * since("clap")) + rails() * 0.5 * exp(-15 * since("clap"))) * level;
// Ghost snares: a knock at the bars' tips.
const ghost = (level) => FLASH * couch() * smoothstep(0.86, 0.92, u) * exp(-18 * since("ghost")) * strength("ghost") * level;

// STRINGS. Ten hits a bar strike ten positions, out and back.
const key = () => {
  const k = mod(count("riff") - 1, 10);
  return k < 5 ? k * 1.75 : 7 - (k - 5) * 1.75;
};
const struck = (at, width) => bell((slot() - at) / width) * couch();
const strike = (col, at, level) => max(col * struck(at, 0.42) * strength("riff") * exp(-3.5 * since("riff")) * 0.9 * level, self(0) * 0.8)
  + FLASH * struck(at, 0.35) * 0.35 * exp(-45 * since("riff")) * level;
const strings = (level = 1) => strike(CYAN, key(), level);
const bothHands = (level = 1) => max(strike(CYAN, key(), level), strike(CYAN, 7 - key(), level)) * (1 - 0.65 * exp(-8 * since("clap")));
// A struck bar pushes everyone else out of its light.
const behind = (scene, amount = 0.9) => scene * (1 - amount * struck(key(), 0.42) * exp(-5 * since("riff")));
const stringRails = (level) => CYAN * rails() * bell((u - 0.1 - 0.8 * key() / 7) / 0.12) * exp(-6 * since("riff")) * strength("riff") * level;

// VOICE. The centre bars hear it now, the outer ones a moment later.
const wave2 = (signal, col, core, level) => {
  const d = abs(slot() - 3.5) - 0.5;
  const v = smoothstep(0.12, 1, min(env(signal, d * 0.045), env(signal))) * (1 - 0.09 * d);
  const edge = clamp(abs(u - 0.5) * 2 / max(0.05, v));
  return couch() * mix(core, col, smoothstep(0, 0.5, edge)) * smoothstep(0.03, 0 - 0.03, abs(u - 0.5) - 0.5 * v) * step(0.06, v) * (0.35 + 0.65 * v) * level;
};
const sing = (col, level) => wave2("voice.punch", col, mix(col, FLASH, 0.12), level * 0.5);
const voiceRails = (col, level) => {
  const open = env("voice.punch");
  return col * rails() * smoothstep(open + 0.04, open - 0.04, abs(2 * u - 1)) * step(0.05, open) * (0.25 + 0.75 * open) * level;
};

// THE HOOK LINE. On beats 2 to 5 of every eight: couch, windows, dining, kitchen.
const call = () => mod(beat - 2, 8);
const picture = (k) => (k < 1 ? ORANGE : k < 2 ? VIOLET : k < 3 ? CYAN : PINK);
const iris = (age) => (1 - couch()) + couch() * smoothstep(0.05, 0 - 0.02, abs(u - 0.5) - 0.56 * exp(-5 * max(0, age - 0.12)));
const bulb = (age, col, white) => (age < 0 ? BLACK : mix(col, FLASH, white * exp(-12 * age)) * (0.75 * exp(-2.6 * age) + 0.4 * exp(-14 * age)) * iris(age));
// Only the inner bars, for a band that is leaving.
const inner = (n0) => (1 - couch()) + couch() * step(abs(slot() - 3.5), n0);
const flashes = (white = 0.08, level = 1) => bulb((call() - wall()) * S, picture(wall()), white) * level * (white < 0.5 ? inner(1.6) : 1);
const duck = () => 0.15 + 0.85 * max(smoothstep(7.6, 8, call()), smoothstep(3.8, 5.5, call()));

// SUPPORT, for sections where the couch belongs to someone else: the clap is
// the windows, the kick runs out along the dining rail and lights the counter,
// and the bass is a plain glow behind the leader that breathes with the kick.
const clapAway = (level) => FLASH * on("windows") * exp(-11 * since("clap")) * level;
const kickAway = (level) => {
  const a = since("boom");
  return kickTone() * (on("dining") * bell((abs(2 * u - 1) - a * 3.2) / 0.3) * exp(-3.5 * a) * 1.2 + low() * exp(-6 * a)) * level;
};
const glow = (level) => tone() * env("bassline.level") * (couch() * (0.03 + 0.13 * exp(-6 * since("boom"))) + low() * 0.4 + rails() * 0.07) * level;
const voiceDining = (col, level) => voiceRails(col, level) * on("dining");
// The arch fills the voice's pauses and gives way the moment it sings.
const gaps = (scene) => scene * couch() * (1 - smoothstep(0.1, 0.35, max(env("voice.punch"), env("voice.punch", 0.1))));
// The arch waits while a slash is up, so the two trade beats.
const trade = (scene) => scene * (1 - couch() * exp(-3 * max(0, since("clap") - 0.25)) * step(since("clap"), 1));
// ---- Intro: each string note plucks one bar out of a dim violet wall.
const pluck = () => {
  const k = count("remainder");
  return max(mix(AMBER, PINK, step(1 - 0.75 * smoothstep(0.55, 0.9, cp), hash(k, 3))) * struck(3.5 + (mod(k * 3, 8) - 3.5) * mix(0.15, 1, smoothstep(0, 0.6, cp)), 0.4) * (since("remainder") < 0.05 ? 0.5 + 0.5 * strength("remainder") : 0), self(0) * mix(0.92, 0.965, cp));
};
clip(sec(0), 7, led(pluck() + couch() * VIOLET * mix(0.02, 0.09, cp) * (0.4 + 0.6 * env("pad.punch")) + rails() * VIOLET * 0.5 * env("pad.punch") * smoothstep(0.3, 1, cp) + low() * PINK * 0.3 * smoothstep(0.45, 0.8, cp)), { fade: [6, 0], name: "Strings alone" });
clip(7, 8, BLACK, { name: "Breath" });

// ---- Hook one. Kick, slash, colour; the riff waits sixteen beats, then strikes.
clip(8, 24, led((bass(0.9) * (1 - 0.6 * couch()) + trade(kick(1.1)) + clap(1)) * mix(1, duck(), step(1.9, cb)) + tone() * couch() * exp(-3 * ct) + flashes() * step(1.9, cb)), { name: "Hook: kick, slash, colour" });
clip(24, 40, led((behind(glow(1)) + clapAway(0.9) + kickAway(0.9) + strings(1.15)) * duck() + flashes()), { name: "Hook: the strings strike" });

// ---- Verse one.
clip(40, 56, led(sing(AMBER, 1.25) + clapAway(0.8) + kickAway(0.8) + glow(0.8) * (1 - couch()) + gaps(kick(0.9))), { name: "Verse: the voice" });
clip(56, 72, led(behind(glow(1)) + clapAway(0.9) + kickAway(0.8) * low() + strings(1.25) + voiceDining(AMBER, 0.9)), { name: "Verse: strings answer" });
clip(72, 88, led(sing(ORANGE, 1.35) + clapAway(0.8) + kickAway(0.8) + glow(0.8) * (1 - couch()) + gaps(kick(0.9))), { name: "Verse: the voice again" });
clip(88, 92, led(behind(glow(1)) + clapAway(0.9) + kickAway(0.8) * low() + strings(1.25) + voiceDining(ORANGE, 0.9)), { name: "Verse: strings answer again" });
const shutter = () => {
  const a = since("riff");
  return step(0.6, hash(f, count("riff"), 9)) * (FLASH * exp(-15 * a) + RED * 0.35 * exp(-4 * a));
};
clip(92, 99, led(shutter() + low() * RED * 0.3), { name: "Paparazzi" });
clip(99, 100, BLACK, { name: "Breath" });

// ---- Hook two: two kicks cross; both hands on the keys.
clip(100, 104, led(behind(glow(1) + slashes(0.8)) + kickAway(1) + bothHands(1.1)), { name: "Hook two: in" });
clip(104, 120, led(bass(0.9) * (1 - 0.6 * couch()) + trade(kickPair(1.1)) + slashes(0.9) * (1 - on("dining")) + voiceDining(PINK, 1)), { name: "Hook two: show off" });
clip(120, 136, led((behind(glow(1) + kickPair(0.6) * step(0.5, mod(floor(beat + 0.02), 2) < 0.5 ? 1 : 0) + clap(0.8)) + kickAway(0.8) + bothHands(1.1)) * duck() + flashes()), { name: "Hook two: both hands" });

// ---- Verse two. The voice alone, almost no band; then they come back.
clip(136, 152, led(sing(CYAN, 1.4) + clapAway(0.5) + kickAway(0.5) + glow(0.8) * (1 - couch()) + gaps(kick(0.9))), { name: "Verse two: close" });
clip(152, 168, led(behind(glow(1)) * mix(0.4, 1, step(8, cb)) + clapAway(0.9) + kickAway(0.8) * low() + strings(1.3) + voiceDining(PINK, 0.9)), { name: "Verse two: strings answer" });
clip(168, 184, led(sing(AMBER, 1.45) + clapAway(0.95) + kickAway(0.95) + glow(0.8) * (1 - couch()) + gaps(kick(0.9))), { name: "Verse two: louder" });
clip(184, 196, led(behind(glow(1) + slashes(0.7) * (1 - on("dining"))) + kickAway(0.9) * low() + bothHands(1.15) + voiceDining(RED, 1)), { name: "Verse two: both answer" });
clip(196, 200, led(sing(AMBER, 1.6)), { name: "Come home" });

// ---- Hook three. Everyone back on one beat; the claps close like a shutter.
const blades = (level) => FLASH * couch() * smoothstep(0.04, 0, abs(u - 0.5) - 0.5 * exp(-11 * since("clap"))) * exp(-4 * since("clap")) * step(since("clap"), 0.4) * step(0.5, mod(slot() + floor(count("clap")), 2)) * level;
clip(200, 216, led(tone() * exp(-3 * ct) + bass(0.9) * (1 - 0.6 * couch()) + trade(kick(1.1)) + blades(0.85) + clapAway(0.6) + voiceDining(CYAN, 1)), { name: "Hook three: the band returns" });
clip(216, 226, led((behind(glow(1)) + clapAway(0.9) + kickAway(1) + strings(1.2)) * duck() + flashes()), { name: "Hook three: the strings" });
clip(226, 228, led(sing(CYAN, 0.35) * (1 - smoothstep(0, 0.5, cp))), { name: "The long dark" });

// THE WHEEL, for the last hook only: a blade through the couch's centre that
// kicks an eighth of a turn on every beat, its far ends sweeping the room.
const wheel = (col, level) => {
  const a = since("boom");
  const turn = (floor(cb + 0.02) + smoothstep(0, 0.16, a)) / 16 * 2;
  const c = cos(PI * turn);
  const s0 = sin(PI * turn);
  const across = abs(bx() * 0.62 * s0 - (by() - 0.49) * c);
  const ghosted = max(couch() * col * bell(across / 0.085), self(0) * 0.9);
  return ghosted * (0.45 + 0.75 * exp(-5 * a)) * level + couch() * FLASH * bell(across / 0.05) * exp(-12 * since("clap")) * level;
};
// Two blades turned by the strings themselves, one each way: ten hits, half a turn.
const blade = (w) => {
  const angle = PI * (count("riff") - 1 + smoothstep(0, 0.09, since("riff"))) / 10;
  return bell(abs(bx() * 0.62 * sin(angle * w) - (by() - 0.49) * cos(angle * w)) / 0.08);
};
const mills = (level) => {
  const a = since("riff");
  const drawn = max(couch() * (PINK * blade(1) * 1.2 + AMBER * blade(0 - 1)), self(0) * 0.8);
  return drawn * (0.5 + 0.7 * exp(-7 * a)) * level + couch() * FLASH * max(blade(1), blade(0 - 1)) * exp(-13 * since("clap")) * level;
};
// ---- Last hook: the same moves the size of the room. The kick's arch leaves
// the couch and runs the rails to the kitchen; the keys strike every wall.
const farKeys = (level) => (1 - couch()) * (mod(count("riff"), 2) < 0.5 ? CYAN : AMBER) * step(0.5, hash(f + floor(u * 2), count("riff"))) * exp(-7 * since("riff")) * strength("riff") * level;
const blast = () => RED * exp(-2.5 * ct);
clip(228, 232, led(max(blast() * (1 - 0.5 * couch() * step(0.6, ct)), behind(glow(0.8)) + bothHands(1.2) + farKeys(1))), { name: "Last hook: the blast" });
clip(232, 248, led(bass(0.45) + kickRoom(2.6) + rails() * tone() * 0.35 + wheel(mix(CYAN, AMBER, step(8, cb)), 1.1) + rails() * FLASH * 0.6 * exp(-15 * since("clap")) + low() * kickTone() * exp(-6 * since("boom"))), { name: "Last hook: the room" });
clip(248, 264, led((mills(1.1) +  rails() * VIOLET * 0.9 * exp(-7 * since("riff")) + low() * PINK * (0.3 + 1.2 * exp(-5 * since("boom"))) + kickRoom(1.6)) * (0.35 + 0.65 * duck()) + flashes(1, 1.2) * (couch() + 0.6 * (1 - couch()))), { name: "Last hook: every camera" });

// The wheel again, slow, breathing with the strings, on fewer and fewer bars.
const lastTurn = () => {
  const angle = PI * cb / 16;
  const across = abs(bx() * 0.62 * sin(angle) - (by() - 0.49) * cos(angle));
  return couch() * inner(3.7 - 3 * cp) * mix(PINK, AMBER, wave(cb / 16)) * bell(across / 0.11) * (0.2 + 0.8 * env("pad.punch"));
};
// ---- Outro: the band leaves from the outside in.
clip(264, 280, led((bass(0.4) + trade(kick(0.7)) + clap(0.6)) * inner(1.6) * (1 - rails()) + clapAway(0.4)), { name: "Outro: four bars left" });
clip(280, 296, led((behind(glow(0.7)) + kickAway(0.5) + strings(0.95)) * duck() + flashes(0.1, 0.8)), { name: "Outro: the riff once more" });
clip(296, 329, led(lastTurn() + couch() * inner(3.7 - 3 * cp) * VIOLET * 0.06 + rails() * VIOLET * 0.4 * env("pad.punch") * (1 - cp)), { fade: [0, 3], name: "Strings alone again" });
clip(329, END, led((FLASH * exp(-10 * ct) + ORANGE * exp(-1.1 * ct)) * couch()), { name: "The last picture" });
