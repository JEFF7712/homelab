// timeline: c29331e118834cc5aa094e56a3f8b4fb22b886660d0ba800eff099a23be88496
// concept: A love story in stage pictures: every sung 'Flashing lights' is a camera flash that travels round the room and leaves a coloured afterimage on each wall, and between the hooks the room becomes the sunset, a night drive, the sea, two people drifting apart, a flood and a museum, before the cover's burst.
title("Flashing Lights");
// A love story told as stage pictures, joined by one motif. Every sung
// "Flashing lights, lights, lights" is a camera flash that travels round the
// room, couch wall, windows, dining rail, counter, and each wall keeps the
// flash's coloured afterimage. Between the hooks the room becomes the lyric:
// the Graduation sunset, a night drive, the sea and her mirror, two people
// drifting apart, a flood, a flight, a museum. The last hook is the cover's
// burst; then the lights go out one by one until a single last flash.
//
// Everything is composed in linear light and encoded once by led(), so a
// value of 0.5 really is half the light. Full bars and whole walls carry the
// pictures: fine detail disappears at the size of a room.

const S = 0.663;
const led = (c) => pow(clamp(c), 1 / 2.8);
// The cover: orange-to-violet sky, the burst's red, pink, cyan and cream.
const ORANGE = [1, 0.13, 0];
const AMBER = [1, 0.34, 0.03];
const PINK = [1, 0.01, 0.26];
const VIOLET = [0.24, 0.01, 1];
const INDIGO = [0.02, 0.02, 0.8];
const CYAN = [0, 0.5, 0.85];
const RED = [1, 0, 0.01];
const CREAM = [1, 0.7, 0.42];
const FLASH = [1, 0.92, 0.8];
const cover = (k) => {
  const c = floor(mod(k, 6));
  return c < 1 ? PINK : c < 2 ? ORANGE : c < 3 ? VIOLET : c < 4 ? AMBER : c < 5 ? CYAN : RED;
};

// Couch bars from left (0) to right (7) as seen from the room.
const slot = () => round((centre("bars").x - x) / 0.26 + 3.5);
const h = () => clamp((y - 1.09) / 1.2);
// Which wall: couch 0, windows 1, dining 2, counter 3.
const wall = () => on("windows") + 2 * on("dining") + 3 * on("counter");
const rails = () => on("windows", "dining");
const couch = () => on("bars");
const low = () => on("counter");
const clapAge = () => mod(beat - 1, 2) * S;
const kickAge = () => ph * S;

// THE MOTIF. A bulb: a white pop, then the colour the eye keeps.
const bulb = (age, col, keep = 1.1) => (age < 0 ? BLACK : FLASH * exp(-13 * age) + col * exp(-keep * age) * smoothstep(0, 0.12, age));
// The call falls on beat 2 of every eight, the echoes on 3, 4 and 5.
const call = () => mod(beat - 2, 8);
const travel = (turn, keep = 1.1) => {
  const order = turn > 0 ? wall() : mod(4 - wall(), 4);
  return bulb((call() - order) * S, cover(wall() + floor((beat - 2) / 8)), keep);
};
// How much the motif owns the room now.
const owned = () => smoothstep(7.7, 8, call()) + (1 - smoothstep(4.5, 6.5, call()));
// Single cameras in the crowd, at a rate per beat.
const crowd = (rate, chance, size = 0.16) =>
  sum(4, (k) => {
    const n0 = floor(beat * rate) - k;
    const age = (beat - n0 / rate) * S;
    const lit = step(1 - chance, hash(n0, f, 11));
    return bulb(age, cover(n0 + f), 5) * lit * bell((u - hash(n0, f, 3)) / size);
  });

// SKY. The whole room is one sunset by height; the sun line moves.
const sky = (sun) => {
  const a = h() - sun;
  return mix(mix(AMBER, PINK, smoothstep(-0.25, 0.25, a)), VIOLET, smoothstep(0.2, 0.75, a)) * smoothstep(1.1, -0.1, a);
};

// COLUMNS. The hook's groove: odd and even bars trade places on every clap.
const columns = (a, b, level = 1) => {
  const turn = mod(floor((beat - 1) / 2), 2);
  const mine = step(abs(mod(slot(), 2) - turn), 0.5);
  const hit = 0.32 + 0.68 * exp(-2.2 * clapAge()) + 0.22 * exp(-7 * kickAge());
  const col = mix(a, b, turn);
  return (couch() * mine * col * hit + low() * mix(b, a, turn) * (0.06 + 0.7 * exp(-3 * kickAge()))
    + rails() * mix(b, a, turn) * 0.3 * exp(-1.5 * clapAge())) * level;
};

// ---- Intro: sunset comes up behind the couch, the strings tap the panes.
const taps = () => 0.45 + 0.55 * exp(-3 * since("remainder")) * strength("remainder");
clip(sec(0), 0, led(sky(mix(-0.9, 0.2, smoothstep(0, 1, cp))) * mix(0.35, 0.8, cp) * (0.75 + 0.25 * noise(slot() * 0.7, t * 0.35))), { fade: [6, 0], name: "Sunrise over the couch" });
clip(0, 7, led(sky(0.2 + 0.25 * cp) * taps() * mix(0.8, 1, cp) * (couch() * step(mod(slot() + floor(beat * 2), 2), 0.5) * 0.7 + 0.3)), { name: "Strings tap the panes" });
clip(7, 8, BLACK, { name: "Breath" });

// ---- Hook one: one flash, one room, four colours.
clip(8, 40, led((couch() * PINK + rails() * VIOLET + low() * VIOLET) * exp(-1.6 * ct) + travel(1) * step(1.9, cb) + columns(VIOLET, PINK, 0.75) * (1 - 0.92 * owned() * step(1.9, cb))), { name: "Hook one: a flash goes round" });

// ---- Verse one: the drive. Street lamps pass over, brake lights on the clap.
const lamp = (width) => {
  const period = cb < 8 ? 4 : cb < 16 ? 2 : 1;
  const at = 1.25 - 1.5 * fract(cb / period);
  return AMBER * bell((rx - at) / width);
};
const star = () => {
  const a = cb / 1.6;
  return a > 1 ? BLACK : FLASH * bell((rx - (1.1 - 1.3 * a)) / 0.05) * rails() + CYAN * 0.6 * step(1.1 - 1.3 * a, rx) * exp(-6 * (rx - 1.1 + 1.3 * a)) * rails();
};
const headlights = () => {
  const a = fract((cb - 5) / 8) * 8;
  return a > 1.6 ? BLACK : [0.65, 0.8, 1] * bell((rx - (a / 1.6 * 1.3 - 0.15)) / 0.09);
};
// The city goes by the window: towers of coloured light, faster as we drive.
const city = () => {
  const k = floor(slot() + (cb < 16 ? cb : 2 * cb - 16));
  const top = 0.25 + 0.7 * hash(k, 21);
  return couch() * cover(floor(hash(k, 22) * 6)) * smoothstep(top + 0.02, top - 0.02, u) * step(0.35, hash(k, 23)) * (0.45 + 0.55 * exp(-4 * kickAge()));
};
clip(40, 64, led(star() + lamp(0.16) * 1.1 + city() * smoothstep(7, 9, cb) + headlights() * smoothstep(4, 5, cb)
  + INDIGO * 0.3 * (couch() * (1 - 0.6 * u) * (1 - smoothstep(7, 9, cb)) + rails() * 0.6)
  + RED * exp(-3.5 * clapAge()) * (low() * step(0.5, abs(2 * u - 1)) + couch() * smoothstep(0.3, 0.22, u) * (1 - smoothstep(7, 9, cb)))), { name: "Night drive" });

// ---- Views of the water: a horizon across the eight bars, the swell on the beat.
const swell = () => mix(0.3, 0.62, cp) + 0.16 * sin(TAU * (slot() / 9 - cb / 8)) + 0.07 * sin(TAU * (slot() / 4 + cb / 4)) + 0.1 * exp(-4 * kickAge());
const sea = (amount) => {
  const d = u - swell();
  const water = mix(INDIGO * 0.5, CYAN, smoothstep(-0.5, 0, d));
  const air = mix(mix(AMBER, ORANGE, cp), PINK, smoothstep(0, mix(0.8, 0.25, cp), d)) * 0.7;
  return couch() * ((d < 0 ? water : air) * amount + FLASH * bell(d / 0.045) * (0.25 + 0.75 * exp(-3 * clapAge())))
    + rails() * mix(PINK, ORANGE, wave(rx * 0.8 - cb / 32)) * 0.5 * amount
    + low() * CYAN * (0.1 + 0.6 * pow(noise(u * 7 - cb * 0.3, cb * 0.35), 3)) * amount;
};
clip(64, 80, led(sea(0.9)), { fade: [2, 0], name: "Views of the water" });
// She in the mirror: two dancers, each the other's reflection, over a dark sea.
const dancer = (col) => {
  const away = 0.5 + 1.25 * (1 - cos(TAU * cb / 4)) + 0.5 * sin(TAU * cb / 8);
  return col * bell((abs(slot() - 3.5) - away) / 0.75);
};
const mirrorRails = (col) => col * bell((abs(rx - 0.42) - 0.06 - 0.2 * (1 - cos(TAU * cb / 4))) / 0.06);
clip(80, 92, led(couch() * dancer(PINK) * (0.55 + 0.45 * exp(-3 * kickAge())) + rails() * mirrorRails(PINK) * 0.8 + low() * CYAN * 0.12 + couch() * CYAN * 0.1), { name: "She in the mirror" });
clip(92, 99, led(crowd(4, mix(0.25, 0.75, cp), 0.6)), { name: "Paparazzi" });
clip(99, 100, BLACK, { name: "Breath" });

// ---- Hook two: a spotlight walks the red carpet, then the flashes find it.
const walk = () => {
  const at = tri(cb / 32) * 7;
  const from = floor(cb / 2) * 2;
  const pos = 7 * tri((from + smoothstep(0, 0.45, (cb - from) / 2) * 2) / 32) + 0 * at;
  return CREAM * bell((slot() - pos) / 0.6) * couch() + CREAM * 0.6 * bell((rx - mix(0.75, 0.05, pos / 7)) / 0.07) * rails();
};
clip(100, 121, led(walk() + couch() * RED * 0.6 * (0.3 + 0.75 * exp(-2.6 * clapAge())) + low() * RED * (0.08 + 0.8 * exp(-3 * kickAge()))
  + rails() * VIOLET * 0.4 + crowd(2, 0.16 * smoothstep(0.3, 1, cp), 0.4) * rails()), { name: "Red carpet" });
clip(121, 136, led(travel(1, 0.8) + columns(ORANGE, PINK, 0.8) * (1 - 0.92 * owned()) + crowd(4, 0.12, 0.3) * owned()), { name: "Hook two: flashes answered" });

// ---- Verse two: two people on one wall, moving apart.
const pair = () => {
  const gap = mix(0.5, 3.5, smoothstep(0, 1, cp));
  const him = bell((slot() - (3.5 - gap)) / 0.55);
  const her = bell((slot() - (3.5 + gap)) / 0.55);
  const sing = 0.45 + 0.55 * env("vocals");
  return couch() * (AMBER * him * sing + PINK * her * mix(0.9, 0.25, cp) * (0.7 + 0.3 * wave(cb / 8)));
};
const cold = () => {
  const gap = mix(0.5, 3.5, smoothstep(0, 1, cp));
  return couch() * step(abs(slot() - 3.5), gap - 0.4) * INDIGO * (0.15 + 0.85 * exp(-3 * clapAge()));
};
const longing = () => rails() * PINK * 0.55 * bell((rx - mix(0.3, 1.1, cp)) / 0.16) + low() * AMBER * 0.4 * bell((u - mix(0.75, 0.05, cp)) / 0.14);
clip(136, 162, led(pair() + cold() + longing()), { fade: [1, 0], name: "Drifting apart" });
// Katrina: the water comes up through the room.
const flood = () => {
  const level = mix(-0.1, 1.15, pow(cp, 1.3));
  const d = h() - level - 0.05 * sin(TAU * (slot() / 5 + cb)) - 0.04 * noise(x * 3, t * 4);
  const bolt = exp(-9 * mod(cb, 3) * S) * step(3, cb) * step(0.5, hash(f, floor(cb / 3), 4));
  return (d < 0 ? mix(INDIGO, CYAN, smoothstep(-0.6, 0, d)) * (0.35 + 0.5 * noise(x * 4 + z, y * 5 - t * 2)) : BLACK) + FLASH * 0.8 * bell(d / 0.035) + FLASH * bolt * (d < 0 ? 0 : 1);
};
clip(162, 171.5, led(flood()), { name: "The flood" });
clip(171.5, 172, BLACK, { name: "Under" });

// ---- Verse two, second half: a flight, then memory's museum.
const runway = () => {
  const speed = 0.35 + 1.3 * cp;
  const lights = pow(wave(rx * 5 - cb * speed), 6);
  return rails() * CREAM * lights * 0.9 + low() * (u < 0.7 ? 1 : 0) * CYAN * pow(wave(rx * 5 + cb * speed), 6) * 0.8;
};
const cabin = () => {
  const pane = smoothstep(0.24, 0.3, u) * smoothstep(0.76, 0.7, u);
  const dusk = mix(ORANGE, VIOLET, clamp((u - 0.25) * 2 + 0.25 * sin(TAU * (slot() / 8 - cb / 8))));
  return couch() * pane * dusk * 0.85 * (0.7 + 0.3 * exp(-3 * clapAge())) + couch() * step(0.97, u) * RED * step(mod(cb, 2), 0.25) * step(6.5, slot());
};
clip(172, 184, led(runway() + cabin()), { fade: [1, 0], name: "A flight with no visa" });
// Colour-field paintings: each pair of bars hangs as one canvas, rehung every bar.
const canvas = () => {
  const n0 = floor(slot() / 2) + 4 * floor(cb / 4);
  const split = mix(0.32, 0.66, hash(n0, 2));
  const top = cover(floor(hash(n0, 5) * 6));
  const bottom = cover(floor(hash(n0, 5) * 6) + 1 + floor(hash(n0, 6) * 4));
  const frame = smoothstep(0.02, 0.06, u) * smoothstep(0.98, 0.94, u) * smoothstep(0.015, 0.045, abs(u - split));
  const shown = mod(cb, 4) * 2 >= floor(slot() / 2) ? 1 : 0;
  return couch() * (u > split ? top : bottom) * frame * shown;
};
clip(184, 192, led(canvas() + rails() * CREAM * 0.6 * pow(wave(rx * 6), 4) + low() * CREAM * 0.2), { name: "Memory's museum" });
clip(192, 200, led(AMBER * bell((slot() - 3.5) / 1.3) * smoothstep(0.05, 0.3, u) * smoothstep(0.95, 0.7, u) * couch() * mix(1, 0, smoothstep(0.45, 0.95, cp))
  + rails() * CREAM * 0.8 * bell((rx - 0.16) / 0.07) * (1 - smoothstep(0.4, 0.9, cp))), { name: "Mona Lisa, come home" });

// ---- Hook three: the same flash, colder, going round the other way.
clip(200, 216, led(columns(INDIGO, CYAN, 0.8) + rails() * VIOLET * 0.5 * bell((rx - fract(cb / 8) * 1.4 + 0.2) / 0.14)), { name: "Hook three: cold room" });
clip(216, 227.5, led(travel(0 - 1, 0.7) + columns(INDIGO, VIOLET, 0.8) * (1 - 0.92 * owned()) * step(cb, 9)), { name: "The flash comes back" });
clip(227.5, 228, BLACK, { name: "Breath" });

// ---- Hook four: the cover's burst. One solid field of colour: every beat a
// new cover colour is born at the couch and drives the last one outward, off
// the wall, along the rails and into the kitchen, with the star's points.
const burstField = (bands) => {
  const c = centre("bars");
  const angle = atan2(y - c.y, (x - c.x) * 0.7) / TAU;
  const spikes = couch() * 0.55 * abs(fract(angle * 7 + floor(beat / 4) * 0.5) - 0.5);
  const n0 = beat - dist(c) * bands * (1 + spikes);
  const edge = fract(n0) * S;
  return cover(floor(n0)) * (0.4 + 0.6 * exp(-3.5 * edge)) + FLASH * 0.55 * exp(-26 * edge);
};
// Whole bars and rails firing as cameras, one or two at a time.
const cameras = (rate, chance) => {
  const n0 = floor(beat * rate);
  return FLASH * step(1 - chance, hash(n0, f, 31)) * exp(-13 * (beat - n0 / rate) * S);
};
clip(228, 249, led(max(burstField(1.5), FLASH * exp(-6 * ct))), { name: "Hook four: the burst" });
clip(249, 260, led(max(burstField(2.2) * (1 - 0.8 * owned()), max(travel(1, 0.45), cameras(4, 0.22)))), { name: "Every camera at once" });

// ---- Outro: the crowd goes home. One light fewer every few beats.
const order = () => (f < 2 ? f * 5 + 1 : f < 10 ? mod(slot() * 5 + 2, 8) + 2 + (slot() > 3 ? 1 : 0) : f < 11 ? 4 : 7);
const stay = () => 1 - smoothstep(0, 1.5, cb - 3 - order() * 2.8);
clip(260, 296, led((columns(PINK, VIOLET, 0.85) + rails() * ORANGE * 0.18) * stay() + travel(1, 1) * step(20, cb) * mix(0.8, 0.45, cp)), { name: "Lights out, one by one" });
// Strings alone: the sunset goes back down; then one last picture.
clip(296, 326, led(sky(mix(0.35, -1.05, smoothstep(0, 1, cp))) * 0.85 * (0.7 + 0.3 * noise(slot() * 0.7, t * 0.35))), { fade: [3, 2], name: "Sunset" });
clip(328, END, led((FLASH * exp(-10 * ct) + PINK * 0.9 * exp(-0.9 * ct)) * (couch() + 0.3 * rails())), { name: "The last picture" });
