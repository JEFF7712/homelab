// timeline: 3174244996c9c22eca294e41c99b984be4e7afa3994d58e0e906bf37e88c8bd4
// concept: Two rides in a theme park at night: a roller coaster whose train flies along the track on every kick, through a corkscrew, a golden mouth that opens with the voice and a drop tower for the lone 808, the room changing colour with every bass note; then black, and a red mosh pit where white walls slam together, faster and faster.
title("STARGAZING");
// A theme park at night, in two rides.
// Before the beat switch: a roller coaster under the stars.
//   the ride    the song's signature: a track rolls across the eight bars and
//               every kick shoves the train along it. It is a valley, a
//               corkscrew, a track hanging upside down, a drop tower
//   808         the colour and the light of the whole room, note by note
//   snare       lightning on every second bar and the windows
//   voice       opens the golden mouth of the park gate, or lights the stars
// Then black, and after the switch the room is red and never leaves it:
//   kick        two walls of white run into each other and burst red
//   arpeggio    climbs a staircase across the bars, a step a note
//   the ride    returns in red, and the walls close faster and faster
//   voice       the same mouth, now red, with teeth
// A red room is saved for the switch. Composed in linear light.

const led = (c) => pow(clamp(c), 1 / 2.8);
const ICE = [0.8, 0.9, 1];
const INDIGO = [0.05, 0.02, 1];
const VIOLET = [0.4, 0, 1];
const TEAL = [0, 0.55, 0.6];
const MAG = [1, 0, 0.55];
const GOLD = [1, 0.32, 0.02];
const RED = [1, 0, 0.01];
const EMBER = [1, 0.07, 0];
const slot = () => round((centre("bars").x - x) / 0.26 + 3.5);
const far = () => abs(slot() - 3.5);
const bx = () => (slot() - 3.5) * 0.26;
const couch = () => on("bars");
const rails = () => on("windows", "dining");
const low = () => on("counter");
const vo = () => env("voice.punch");
const kA = () => since("boom");
const cA = () => since("crack");
const bass = () => env("low.level");

// THE ROOM is the bass: one colour for each note of its two-bar loop.
const tone = () => {
  const n0 = floor(env("low.note") * 6);
  return n0 < 1 ? INDIGO : n0 < 2 ? VIOLET : n0 < 3 ? MAG : TEAL;
};
const room = (col, level, wall = 0.05) => (rails() + low()) * col * level + couch() * col * level * wall;
const bassRoom = (level) => room(tone(), level * (0.12 + 0.88 * bass()) * (0.7 + 0.3 * exp(-6 * kA())), 0.06);
const lightning = (level) => (on("windows") * 0.7 + couch() * step(0.5, mod(slot() + count("crack"), 2))) * ICE * exp(-13 * cA()) * level;
const windows1 = (level) => on("windows") * ICE * exp(-13 * cA()) * level;
const spark = (level) => rails() * step(0.9, hash(floor(u * 24), count("tick"))) * ICE * exp(-22 * since("tick")) * level;

// THE RIDE. Kicks shove it forward; it never stands still between them.
const ride = () => (count("boom") + 1 - exp(-6 * kA())) * 0.085 + beat * 0.035;
const hill = (mid, amp) => mid + amp * (0.72 * sin(TAU * (slot() / 9 - ride())) + 0.28 * sin(TAU * (slot() / 4.5 - ride() * 2)));
// The snare lights the whole structure under the track, in white.
const snare1 = () => mix(ICE, tone(), 0.25) * 1.6 * exp(-11 * cA());
const track = (h, col, level = 1) => couch() * (col * step(u, h) * max(0.1 + 0.6 * pow(clamp(u / max(0.1, h)), 2.5), snare1()) + mix(col, ICE, 0.3) * bell((u - h) / 0.045)) * level;
const redTrack = (h, level) => couch() * (RED * step(u, h) * max(0.03 + 0.35 * pow(clamp(u / max(0.1, h)), 2.5), 1.5 * exp(-9 * cA())) + EMBER * 1.4 * bell((u - h) / 0.06)) * level;
const hung = (h, col, level = 1) => couch() * (col * step(h, u) * max(0.1 + 0.6 * pow(clamp((1 - u) / max(0.1, 1 - h)), 2.5), snare1()) + mix(col, ICE, 0.3) * bell((u - h) / 0.045)) * level;
const screw = (a, b, level = 1) => {
  const p = TAU * (slot() / 8 - ride());
  const h1 = 0.5 + 0.44 * sin(p);
  const h2 = 0.5 - 0.44 * sin(p);
  return couch() * (a * bell((u - h1) / 0.1) * (0.6 + 0.4 * cos(p)) + b * bell((u - h2) / 0.1) * (0.6 - 0.4 * cos(p)) + (tone() * 0.14 + ICE * 0.42 * exp(-11 * cA())) * step(min(h1, h2), u) * step(u, max(h1, h2))) * 1.5 * level;
};
// The train: every kick sends it down the track, white, across the whole wall.
const carAt = () => 24 * kA() - 0.6;
const cart = (h, level = 1) => couch() * ICE * bell((slot() - carAt()) / 0.8) * bell((u - h - 0.03) / 0.13) * 2.2 * level;
const glowBehind = (col, level) => couch() * col * bell((slot() - carAt()) / 2.2) * level;
const strand = () => 0.5 + 0.44 * sin(TAU * (slot() / 8 - ride()));
// The gate's train, running round the ceiling when the couch is taken.
const train = (col, level) => rails() * col * pow(1 - fract(u * 1.5 + ride() * 2), 5) * level;

// TRAVIS. The gate of the park: a golden mouth.
const mouth = (inner, rim, level = 1) => {
  const o = 0.1 + 0.9 * vo();
  const d = length([bx() / 0.78, (u - 0.46) / (0.54 * o), 0]);
  return couch() * (inner * step(d, 1) * (0.15 + 0.85 * smoothstep(0.1, 1, d)) * vo() + rim * bell((d - 1) / 0.16) * (0.35 + 0.65 * vo())) * level;
};
const stars = (amount, col, level) => {
  const c = floor(u * 15);
  const h = hash(slot(), c, 3);
  return couch() * step(1 - 0.42 * amount, h) * mix(col, ICE, 0.28) * (0.55 + 0.45 * sin(TAU * (t * 0.9 + h * 40))) * level;
};
const shooter = (level) => {
  const at = 14 * fract(cb / 8) - 1;
  const behind = at - slot();
  return couch() * mix(ICE, TEAL, clamp(behind / 3)) * step(0, behind) * exp(-0.8 * behind) * bell((u - 0.95 + 0.085 * slot()) / 0.07) * level * 1.6;
};

// Every arrival: pulled into one point, then nothing.
const left = () => cl - cb;
const sucked = (scene) => {
  const g = 1 - smoothstep(3, 0.95, left());
  return left() < 0.8 ? BLACK : scene * (couch() * step(far(), 0.6 + 3.4 * g) * step(abs(u - 0.5), 0.03 + 0.5 * g) + (rails() + low()) * g);
};
const flash = () => couch() * ICE * 1.1 * exp(-5 * ct);

// ---- The gate opens.
clip(sec(0), 0, led(stars(0.25, INDIGO, 0.5 * cp) + room(INDIGO, 0.07 * cp)), { name: "Stars" });
const lift = () => clamp(0.05 + 0.9 * (floor(cb) + smoothstep(0, 0.25, fract(cb))) / 15 * (slot() + 1) / 8);
clip(0, 16, led(sucked(stars(0.3, INDIGO, 0.35) * step(lift(), u) + track(lift(), INDIGO, 0.55) + room(INDIGO, 0.06 + 0.22 * cp * exp(-3 * fract(cb))))), { name: "The chain lift, click by click" });
// ---- Over the top.
clip(16, 48, led(max(flash(), bassRoom(1.1) + track(hill(0.5, 0.46), tone(), 0.9) + cart(hill(0.5, 0.46)) + glowBehind(tone(), 0.5) + windows1(0.75) + spark(0.5))), { name: "Over the top: the ride" });
clip(48, 80, led(bassRoom(0.75) + track(hill(0.26, 0.24), tone(), 0.8) + cart(hill(0.26, 0.24), 0.9) + stars(vo(), INDIGO, 1.1 * vo()) * step(0.55, u) + windows1(0.45) + spark(0.35)), { name: "Rollin', got me stargazing" });
clip(80, 96, led(bassRoom(0.9) + mouth(EMBER * 0.6, GOLD, 1.2) + train(tone(), 0.8) + windows1(0.35)), { name: "The golden mouth" });
clip(96, 128, led(bassRoom(1.1) + screw(TEAL, MAG, 0.85) + cart(strand()) + cart(1 - strand()) + windows1(0.6) + spark(0.5)), { name: "Corkscrew" });
clip(128, 144, led(bassRoom(0.9) + mouth(EMBER * 0.6, GOLD, 1.2) + train(tone(), 0.8) + windows1(0.35)), { name: "The golden mouth again" });
clip(144, 192, led(bassRoom(0.75) + hung(hill(0.74, 0.24), tone(), 0.8) + cart(hill(0.74, 0.24) - 0.06, 0.9) + stars(vo(), INDIGO, 1.1 * vo()) * step(u, 0.45) + windows1(0.45) + spark(0.35)), { name: "Upside down" });
clip(192, 224, led(max(flash(), bassRoom(1.1) + track(hill(0.5, 0.46), tone(), 0.95) + cart(hill(0.5, 0.46), 1.1) + glowBehind(tone(), 0.6) + windows1(0.7) + spark(0.5))), { name: "Second time round" });
clip(224, 240, led(bassRoom(1) + mouth(EMBER * 0.6, GOLD, 1.25) + train(tone(), 0.8) + windows1(0.35)), { name: "The mouth, wide" });
clip(240, 288, led(bassRoom(1.2) + screw(TEAL, MAG, 0.9) + cart(strand(), 1.1) + cart(1 - strand(), 1.1) + windows1(0.65) + spark(0.6)), { name: "Double corkscrew" });
// ---- The ride hangs at the top.
clip(288, 304, led(bassRoom(0.7) + track(hill(0.3, 0.22), tone(), 0.8 - 0.5 * cp) + stars(0.6, INDIGO, 0.6) * step(0.6, u) + windows1(0.4)), { name: "In the night-time" });
clip(304, 328, led(room(INDIGO, 0.2 + 0.35 * env("synth.punch")) + stars(0.25 + 0.75 * env("synth.punch"), INDIGO, 0.9) + shooter(1)), { name: "Hanging under the stars" });
clip(328, 336, led(sucked(room(INDIGO, 0.15 + 0.2 * cp) + couch() * mix(INDIGO, VIOLET, u) * step(u, 0.1 + cp) * 0.4 + couch() * ICE * bell((u - 0.1 - cp) / 0.05) * 0.5)), { name: "The tower climbs" });
// ---- Drop tower: only the 808. The whole wall falls with every note.
const fallen = () => 1.05 - 1.02 * pow(clamp(since("low") / 1.5), 1.6);
clip(336, 384, led(max(flash(), room(tone(), 0.12 + 1.2 * exp(-1.4 * since("low"))) + couch() * (tone() * step(u, fallen()) * 0.8 + mix(tone(), ICE, 0.35) * bell((u - fallen()) / 0.05) * 0.8) + stars(vo(), VIOLET, 0.9 * vo()) * step(fallen() + 0.08, u))), { name: "Drop tower" });
clip(384, 392, led(room(INDIGO, 0.12 * (1 - cp)) + stars(0.35 * (1 - cp), INDIGO, 0.6)), { name: "Stars go out" });
clip(392, 400, led(left() < 1 ? BLACK : couch() * INDIGO * step(far(), 0.6) * bell((u - 0.5) / 0.08) * 0.7 * (1 - 0.5 * cp)), { name: "One left" });

// ==== THE SWITCH.
const thump = () => since("low");
// The room itself belongs to the 808.
const redRoom = (level) => room(RED, level * (0.1 + 0.9 * exp(-3.6 * thump())), 0.05);
// The wall of death: from the edges, meeting in the middle.
const wallA = () => mod(beat, 4) * 0.4;
const gapNow = () => 4 * pow(1 - clamp(wallA() / 0.4), 1.5);
// Bar by bar: side against side, then floor against ceiling.
const apart = () => (mod(floor(beat / 4 + 0.01), 2) < 1 ? far() : abs(u - 0.5) * 8);
const clash = (level) => {
  const d = apart();
  const after = max(0, wallA() - 0.4);
  return couch() * (ICE * bell((d - gapNow()) / 0.6) * step(wallA(), 0.42) + RED * step(gapNow(), d + 0.4) * exp(-6 * after) + ICE * exp(-10 * after) * step(0.4, wallA()) * step(d, 1.6)) * level;
};
// And the kicks between two slams throw a column from one side to the other.
const shove = (level) => {
  const side = mod(count("boom"), 2) * 2 - 1;
  const at = 3.5 + side * 3.6 * (1 - 2 * exp(-9 * kA()));
  return couch() * (RED * bell((slot() - at) / 2) * (0.12 + 1.1 * exp(-4 * kA())) + ICE * bell((slot() - at) / 0.7) * exp(-10 * kA()) * 0.8) * level;
};
// Twice as often for the end.
const slams = (level, every) => {
  const s1 = mod(beat, every) * 0.4;
  const d = mod(floor(beat / every + 0.01), 2) < 1 ? far() : abs(u - 0.5) * 8;
  const g1 = 4 * pow(1 - clamp(s1 / 0.14), 1.5);
  const after = max(0, s1 - 0.14);
  return couch() * (ICE * bell((d - g1) / 0.7) * step(s1, 0.16) + RED * step(g1, d + 0.4) * (0.1 + 0.9 * exp(-4 * after)) + ICE * exp(-10 * after) * step(0.14, s1) * step(d, 1.6)) * level;
};
const pit = (level) => clash(level) + shove(level) * step(0.56, wallA());
// The arpeggio climbs a staircase: every note is the next step, up the wall
// and down again, with the last few still glowing behind it.
const stepAt = (k) => {
  const n1 = mod(count("arp") - k, 14);
  const at = n1 < 7.5 ? n1 : 14 - n1;
  const h1 = 0.14 + at * 0.12;
  return step(abs(slot() - at), 0.4) * (0.45 * step(u, h1) + 0.9 * bell((u - h1) / 0.09));
};
const stairs = (level) => couch() * (max(stepAt(0) * mix(EMBER * 1.4, ICE, 0.75 * exp(-14 * since("arp"))), max(stepAt(1) * EMBER * 0.8, max(stepAt(2) * RED * 0.6, stepAt(3) * RED * 0.3))) + RED * 0.2 * exp(-5 * kA())) * level;
const chorus1 = (level) => on("dining") * EMBER * 1.4 * vo() * level;
// The mouth again: the voice opens it, the kick lights it, the snare bares
// its teeth.
const jaws = (level) => {
  const open1 = 0.4 * vo() - 0.04;
  const tooth = 0.16 * mod(slot(), 2) - 0.035 * far();
  return couch() * step(open1 + tooth, abs(u - 0.5)) * (RED * (0.1 + 1.2 * exp(-5 * kA())) + ICE * 1.1 * exp(-10 * cA())) * level + couch() * EMBER * 1.3 * bell((abs(u - 0.5) - open1 - tooth) / 0.05) * (0.12 + vo()) * level;
};
clip(400, 432, led(max(flash(), redRoom(1.3) + pit(1.2) + spark(0.4))), { name: "The switch: walls of white" });
clip(432, 464, led(redRoom(1.3) + stairs(1.2) + lightning(0.75)), { name: "The staircase" });
clip(464, 496, led(redRoom(0.9) + jaws(1.1) + spark(0.35)), { name: "Teeth" });
clip(496, 512, led(redRoom(1) + shove(1.2) + windows1(0.6) + spark(0.35)), { name: "Side to side" });
clip(512, 528, led(redRoom(1.1) + stairs(1.2) + lightning(0.6)), { name: "The staircase, with the verse" });
clip(528, 544, led(redRoom(1) + shove(1.2) + windows1(0.6) + spark(0.35)), { name: "The pit shoves" });
clip(544, 560, led(sucked(redRoom(0.7) + shove(0.9) + couch() * RED * step(gapNow(), apart() + 0.4) * exp(-3 * max(0, wallA() - 0.4)) * 0.8)), { name: "It ain't a mosh pit" });
clip(560, 592, led(max(flash(), redRoom(1.4) + pit(1.3) + chorus1(1) + spark(0.6))), { name: "Last part: the pit" });
clip(592, 608, led(redRoom(1.4) + redTrack(hill(0.5, 0.46), 1.2) + cart(hill(0.5, 0.46), 1.2) + glowBehind(RED, 1.1) + chorus1(1) + windows1(0.8)), { name: "The ride comes back red" });
const redScrew = (level) => {
  const p = TAU * (slot() / 8 - ride());
  return couch() * (EMBER * 1.3 * bell((u - 0.5 - 0.44 * sin(p)) / 0.1) + RED * 1.5 * bell((u - 0.5 + 0.44 * sin(p)) / 0.1) + ICE * exp(-11 * cA()) * 0.45 * step(abs(u - 0.5), abs(0.44 * sin(p)))) * level;
};
clip(608, 624, led(redRoom(1.4) + redScrew(1.1) + cart(strand(), 1.1) + cart(1 - strand(), 1.1) + chorus1(1) + windows1(0.8)), { name: "The corkscrew, red" });
// Each eight beats closes twice as often: 4, 2, 1.
clip(624, 632, led(redRoom(1.4) + pit(1.3) + chorus1(1) + windows1(0.8)), { name: "Astronomical" });
clip(632, 640, led(redRoom(1.5) + slams(1.35, 2) + chorus1(1) + windows1(1) + spark(0.7)), { name: "Astronomical: twice as fast" });
clip(640, 648, led(redRoom(1.5) + slams(1.5, 1) + redScrew(0.8) + rails() * RED * exp(-5 * fract(beat + 0.02)) + spark(1)), { name: "Astronomical: every beat" });
clip(648, END, led(redRoom(1.1 * (1 - cp)) + redTrack(hill(0.4 * (1 - 0.7 * cp), 0.36 * (1 - cp)), 1 - 0.7 * cp) + cart(hill(0.4 * (1 - 0.7 * cp), 0.36 * (1 - cp)), 0.9 * (1 - cp)) + windows1(0.5 * (1 - cp))), { fade: [0, 3], name: "The ride runs out" });
