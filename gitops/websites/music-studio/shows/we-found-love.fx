// timeline: aa54a8b58400dbeb6c218a09ccfc713f377221cdc07a07e94f697dcbf9a8af43
// concept: A club planned from the room inward: the synth riff bursts pillars open, open, open, open, snap, snap from the middle of the couch, in a diamond, a heart and at last the full wall; builds fill and are sucked into one point; and the drops flood the room blue, then split it pink and blue on every kick around a red heart.
title("We Found Love");
// A club, planned from the room inward: every section has one room colour, and
// the couch bars play against it. Dark blue verses, builds that fill and then
// collapse to a point, drops that flood everything.
//   synth riff  the song's signature: pillars burst open, open, open, open,
//               then snap, snap, always from the middle outward. In the verse
//               they stand in a gold diamond, in the chorus in a heart, in the
//               drops the full height of the wall
//   kick        slams the whole room's colour; the crowd jumps
//   snares      land the tiles of the build
//   voice       a pink ribbon, or the heart filling
// The builds stay at about half the light of the drops: the hit is the contrast.
// Red heart, blue room. Composed in linear light.

const led = (c) => pow(clamp(c), 1 / 2.8);
const RED = [1, 0, 0.012];
const PINK = [1, 0.015, 0.3];
const GOLD = [1, 0.36, 0.03];
const ICE = [0.75, 0.88, 1];
const slot = () => round((centre("bars").x - x) / 0.26 + 3.5);
const bx = () => (slot() - 3.5) * 0.26;
const by = () => y - 1.24;
const couch = () => on("bars");
const rails = () => on("windows", "dining");
const low = () => on("counter");
// The couch as a dance floor: 8 columns by 4 rows of tiles with dark seams.
const row = () => floor(u * 4);
const tileEdge = () => smoothstep(0.02, 0.09, fract(u * 4)) * smoothstep(0.98, 0.91, fract(u * 4));
const BLUE = [0, 0.05, 1];
const CYAN = [0, 0.5, 1];
const VIOLET = [0.3, 0, 1];
const tint = (k) => {
  const c = floor(mod(k, 3));
  return c < 1 ? PINK : c < 2 ? CYAN : VIOLET;
};
const far = () => abs(slot() - 3.5);
const kA = () => since("boom");
const oA = () => since("off");
const cA = () => since("clap");
const beatN = () => floor(beat + 0.03);

// THE ROOM. Ceiling and counter in one colour, a breath of it on the couch wall.
const room = (col, level, wallLevel = 0.05) => (rails() + low()) * col * level + couch() * col * level * wallLevel;
const snapBack = (level = 0.5) => on("windows") * ICE * exp(-15 * oA()) * level;
const pump = (base1 = 0.3) => base1 + (1 - base1) * exp(-3.2 * kA());

// THE SIGNATURE. The riff hits at 0, .75, 1.5, 2.25, 3 and 3.5 of every bar.
const hitAt = (k) => (k < 4 ? k * 0.75 : k < 5 ? 3 : 3.5);
const age = (k) => mod(beat - hitAt(k) + 0.02, 4) * 0.469;
const opened = (k) => (k < 4 ? step(abs(far() - 0.5 - k), 0.1) : k < 5 ? step(abs(far() - 2), 0.6) : step(far(), 0.6));
const within = (lo, hi) => smoothstep(lo - 0.015, lo + 0.015, u) * smoothstep(hi + 0.015, hi - 0.015, u);
const riffX = (lo, hi, col, level = 1, keep = 3) =>
  couch() * within(lo, hi) * sum(6, (k) => opened(k) * (col * exp(-keep * age(k)) + ICE * 0.55 * exp(-24 * age(k)))) * level;
// The same six hits along the rails, for when the couch belongs to someone else.
const riffRails = (col, level = 1) =>
  rails() * sum(6, (k) => (k < 4 ? step(abs(abs(2 * u - 1) - 0.125 - 0.25 * k), 0.125) : k < 5 ? step(abs(abs(2 * u - 1) - 0.5), 0.25) : step(abs(2 * u - 1), 0.25)) * (col * exp(-4 * age(k)) + ICE * exp(-16 * age(k)))) * level;
// Silhouettes it can wear.
const gemLow = (size) => 0.5 - max(0, 0.5 - 0.13 * (far() - 0.5)) * size;
const gemTop = (size) => 0.5 + max(0, 0.5 - 0.13 * (far() - 0.5)) * size;
const gems = (size, col) =>
  couch() * within(gemLow(size), gemTop(size)) * sum(6, (k) => opened(k) * ((k < 4 ? col : GOLD * 1.2) * exp(-3 * age(k)) + ICE * 0.4 * exp(-24 * age(k))));
const wingLow = (size) => 0.5 - (0.2 + 0.086 * far()) * size;
const wingTop = (size) => 0.5 + (0.2 + 0.086 * far()) * size;

// THE HEART, drawn bar by bar.
const hTop = () => (far() < 1 ? 0.76 : far() < 2 ? 1 : far() < 3 ? 0.97 : 0.8);
const hLow = () => (far() < 1 ? 0 : far() < 2 ? 0.2 : far() < 3 ? 0.42 : 0.62);
const heart = (size) => {
  const t1 = 0.56 + (hTop() - 0.56) * size;
  const l1 = 0.56 + (hLow() - 0.56) * size;
  return couch() * smoothstep(l1 - 0.015, l1 + 0.015, u) * smoothstep(t1 + 0.015, t1 - 0.015, u) * step(far(), 0.6 + 3.2 * size);
};
const outline = (size) => {
  const t1 = 0.56 + (hTop() - 0.56) * size;
  const l1 = 0.56 + (hLow() - 0.56) * size;
  return couch() * max(bell((u - t1) / 0.05), bell((u - l1) / 0.05)) * step(far(), 0.6 + 3.2 * size);
};
const heartBeat = () => 0.88 + 0.16 * exp(-4.5 * kA());
const heartRiff = (col, level = 1) => riffX(hLow(), hTop(), col, level, 3.5);

// THE CROWD, jumping in the lower half, under the signature.
const crowd = (reach, level, col = PINK) => {
  const top = reach * (0.12 + 0.95 * exp(-2.6 * kA()));
  return couch() * step(0.5, mod(slot() + beatN(), 2)) * smoothstep(top + 0.02, top - 0.02, u) * col * level;
};
const confetti = (level) => couch() * step(0.92, hash(slot(), floor(u * 12), count("off"))) * mix(ICE, tint(floor(hash(slot(), floor(u * 12), 7) * 3)), 0.5) * exp(-4 * oA()) * level;
const hop = (level) => {
  const c = floor(slot() / 2);
  const k = count("riff");
  return couch() * smoothstep(0.02, 0.06, fract(u * 2)) * step(0.5, mod(c + floor(u * 2) + k, 2)) * (tint(c + k) * (0.2 + 0.9 * exp(-4 * since("riff"))) + ICE * 0.45 * exp(-26 * since("riff"))) * level;
};
const strobeClap = (level) => on("windows") * ICE * exp(-12 * cA()) * level;

// RIHANNA. The ribbon.
const vo = () => env("voice.punch");
const ribbon = (col, level) => {
  const y1 = 0.5 + 0.4 * vo() * sin(TAU * (slot() / 7 - cb / 4));
  return couch() * (col * bell((u - y1) / (0.05 + 0.1 * vo())) + ICE * 0.4 * bell((u - y1) / 0.03)) * smoothstep(0.03, 0.2, vo()) * (0.4 + 0.6 * vo()) * 1.3 * level;
};

// THE BUILD, in beats from the end (left): tiles land and the room fills; a
// line climbs the wall again and again, twice as often each time; then all of
// it is sucked into one point, and half a beat of nothing.
const left = () => cl - cb;
const landed = () => clamp((cb - since("roll") / 0.469) / (cl - 2));
const stack = (order, cool, hot) => {
  const n0 = landed() * 33;
  const in1 = step(order, n0);
  const new1 = smoothstep(n0 - 3.2, n0 - 1, order) * in1;
  const p = landed();
  return couch() * tileEdge() * (mix(cool, hot, smoothstep(0.35, 0.95, p)) * in1 * mix(0.18, 0.42, p * p) + ICE * new1 * exp(-11 * since("roll")) * 0.8);
};
const ground = () => row() * 8 + mod(slot() * 3 + row() * 5, 8);
const outward = () => max(far() - 0.5, (abs(row() - 1.5) - 0.5) * 3) * 8 + mod(slot() * 3 + row() * 5, 8);
const climber = () => {
  const l = left();
  const at = l > 16 ? fract((32 - l) / 8) : l > 8 ? fract((16 - l) / 4) : l > 4 ? fract((8 - l) / 2) : fract(4 - l);
  return couch() * PINK * bell((u - at * 1.15 + 0.05) / 0.09) * smoothstep(17, 4, l) * 0.9;
};
const filling = (cool, hot) => {
  const p = clamp(cb / (cl - 2));
  const col = mix(cool, hot, smoothstep(0.4, 1, p));
  return (rails() * step(abs(2 * u - 1), 0.1 + p) + low() * step(1 - u, 0.1 + p)) * col * mix(0.1, 0.42, p * p) * (0.55 + 0.45 * exp(-9 * since("roll")));
};
const frenzy = () => {
  const l = left();
  const rate = l > 4 ? 2 : 4;
  const side = mod(floor(cb * rate + 0.03), 2);
  const half = mod(floor(slot() / 2) + side, 2);
  return couch() * half * mix(VIOLET, PINK, side) * smoothstep(8, 4, l) * exp(-1.6 * fract(cb * rate)) * 0.62;
};
// The last two beats: a shutter closing on the middle of the couch.
const shut = () => smoothstep(2.1, 0.95, left());
const sucked = (scene) => {
  const c = shut();
  const gate = 1 - c;
  const open1 = couch() * step(far(), 0.6 + 3.4 * gate) * step(abs(u - 0.5), 0.03 + 0.5 * gate) + rails() * step(abs(2 * u - 1), gate) * gate + low() * step(1 - u, gate) * gate;
  return left() < 0.8 ? BLACK : scene * (left() > 2.1 ? 1 : open1) + ICE * couch() * c * step(far(), 0.6 + 3.4 * gate) * step(abs(u - 0.5), 0.03 + 0.5 * gate) * 0.7 * c;
};
// The hit: the couch white, the room already in full colour. A room all in
// white would be cut to a quarter of its light by the power limit.
const flood = () => couch() * ICE * 1.1 * exp(-4.5 * ct);

// ---- Night: the signature alone, small, in the dark.
clip(0, 16, led(room(BLUE, mix(0, 0.12, cp)) + riffX(wingLow(0.35), wingTop(0.35), CYAN, mix(0.35, 0.8, cp))), { fade: [2, 0], name: "Night: the riff alone" });
clip(16, 48, led(room(BLUE, mix(0.12, 0.3, cp)) + gems(mix(0.6, 1, cp), cb < 16 ? CYAN : mix(CYAN, PINK, step(0.5, mod(floor(cb / 4), 2)))) + on("dining") * PINK * smoothstep(vo() + 0.04, vo() - 0.04, abs(2 * u - 1)) * step(0.05, vo()) * 0.7), { name: "Yellow diamonds in the light" });
clip(48, 80, led(room(VIOLET, 0.22 + 0.1 * exp(-6 * cA())) + ribbon(PINK, 1) + riffRails(CYAN, 0.7) + strobeClap(0.4)), { name: "The way I'm feeling" });
// ---- We found love: a pink heart in a blue room that brightens with each line.
clip(80, 112, led(room(BLUE, 0.22 + 0.13 * floor(cb / 8)) + PINK * outline(1) * (0.35 + 0.3 * exp(-5 * cA())) + heartRiff(PINK, 0.75 + 0.1 * floor(cb / 8)) + strobeClap(0.35)), { name: "We found love: the riff in a heart" });
// ---- Build one, drop one: blue flood.
clip(112, 144, led(sucked(max(stack(ground(), BLUE, PINK) + climber() + filling(BLUE, PINK), frenzy()))), { name: "Build one" });
clip(144, 152, led(max(flood(), room(BLUE, 1.15 * pump(0.1), 0.22) + riffX(0, 1, CYAN, 1.15)) + snapBack()), { name: "Drop: the riff, wall high" });
clip(152, 160, led(room(BLUE, 1.15 * pump(0.1), 0.1) + riffX(0.52, 1, CYAN, 1.1) + crowd(0.46, 1) + snapBack()), { name: "Drop: the crowd under it" });
clip(160, 168, led(room(VIOLET, 1.15 * pump(0.1), 0.1) + hop(1.05) + snapBack()), { name: "Drop: blocks hop" });
clip(168, 176, led(room(BLUE, 1.15 * pump(0.1), 0.1) + riffX(0.52, 1, CYAN, 1.1) + crowd(0.46, 1.1) + confetti(0.5) + snapBack(0.25)), { name: "Drop: all of it" });
// ---- Verse two: a white door in a nearly black room; one heartbeat.
clip(176, 200, led(room(BLUE, 0.1 + 0.18 * exp(-6 * kA())) + couch() * ICE * step(far(), min(0.6 + 3.2 * vo(), 1.6 + floor(cb / 8))) * (0.08 + 0.4 * vo()) + riffRails(BLUE, 0.6)), { name: "Light through an open door" });
clip(200, 208, led(RED * heart(0.7 + 0.24 * exp(-5 * kA())) * (0.35 + 0.65 * exp(-5 * kA())) + room(RED, 0.25 * exp(-6 * kA()))), { name: "Feel the heartbeat in my mind" });
clip(208, 232, led(room(VIOLET, 0.45 * pump(0.3)) + ribbon(PINK, 1.1) + riffRails(CYAN, 0.8)), { name: "The way I'm feeling, with the kick" });
clip(232, 240, led(sucked(max(stack(ground(), VIOLET, PINK) + climber() + filling(VIOLET, PINK), frenzy()))), { name: "Quick build" });
// ---- We found love: red heart, violet room, beating.
const heartState = (n0) => (n0 == 1 ? RED * outline(heartBeat()) * 1.2 : RED * heart(heartBeat()) * (n0 == 2 ? 0.06 + 0.94 * step(0.5, mod(step(3.5, slot()) + beatN(), 2)) : 1)) * (0.45 + 0.75 * exp(-4 * kA()));
clip(240, 256, led(max(flood(), room(VIOLET, pump(0.3), 0.03) + heartState(floor(cb / 4)) + riffRails(ICE, 0.35))), { name: "We found love: the heart beats" });
clip(256, 272, led(mod(floor(cb / 4), 2) < 1 ? room(BLUE, pump(0.3), 0) + couch() * (1 - heart(1)) * BLUE * 0.5 * pump(0.4) + heartRiff(RED, 1.2) : room(RED, pump(0.3), 0) + couch() * (1 - heart(1)) * RED * 0.5 * pump(0.4) + heartRiff([0, 0.15, 1], 1.4)), { name: "We found love: heart and room trade" });
// ---- Night again.
clip(272, 288, led(room(BLUE, 0.1) + RED * outline(1 + ct * 0.5) * exp(-1.2 * ct) + riffX(wingLow(0.35), wingTop(0.35), CYAN, 0.7 * smoothstep(0.3, 0.6, cp))), { name: "Night again" });
clip(288, 316, led(room(BLUE, mix(0.12, 0.35, cp)) + gems(1, mix(CYAN, PINK, step(0.5, mod(floor(cb / 4), 2)))) + on("dining") * PINK * smoothstep(vo() + 0.04, vo() - 0.04, abs(2 * u - 1)) * step(0.05, vo()) * 0.7), { name: "Side by side" });
clip(316, 320, led(room(BLUE, 0.35 * (1 - cp)) + riffX(gemLow(1 - cp), gemTop(1 - cp), PINK, 1 - 0.6 * cp)), { name: "Breath" });
// ---- The heart fills and turns the room from blue to red.
const poured = () => (floor(cb + 0.05) + smoothstep(0, 0.12, cA())) / 30;
clip(320, 352, led(room(mix(BLUE, RED, smoothstep(0.15, 0.95, poured())), mix(0.25, 0.75, cp) * (0.7 + 0.3 * exp(-5 * cA())), 0) + PINK * outline(1) * 0.5 + RED * heart(1) * smoothstep(poured() + 0.02, poured() - 0.02, u) * (0.5 + 0.5 * exp(-4 * cA())) + ICE * heart(1) * bell((u - poured()) / 0.035) * exp(-6 * cA()) + riffRails(PINK, 0.5)), { name: "We found love: the heart fills the room" });
// ---- Build two, drop two: the room itself changes colour on every bar.
clip(352, 384, led(sucked(max(stack(outward(), RED, PINK) + climber() + filling(RED, PINK), frenzy()))), { name: "Build two" });
const sideOf = () => mod((on("windows") + couch() * step(slot(), 3.5) > 0 ? 1 : 0) + beatN(), 2);
const halves = () => (sideOf() > 0.5 ? PINK : [0, 0.22, 1]);
const club = () => (mod(floor(cb / 4), 2) < 1 ? PINK : BLUE);
const DEEP = [0, 0.2, 1];
const against = () => (mod(floor(cb / 4), 2) < 1 ? DEEP : PINK);
clip(384, 392, led(max(flood(), (rails() + low()) * halves() * 1.3 * pump(0.2) + couch() * halves() * 0.3 * pump(0.2) + riffX(0, 1, halves(), 1.4) + snapBack(0.4))), { name: "Drop two: the room splits and swaps" });
clip(392, 400, led(room(club(), 1.3 * pump(0.1), 0.1) + hop(1.15) + snapBack()), { name: "Drop two: blocks hop" });
clip(400, 412, led(room(BLUE, 1.3 * pump(0.1), 0.06) + riffX(0.52, 1, CYAN, 1.3) + crowd(0.46, 1.3) + confetti(0.5) + snapBack()), { name: "Drop two: all of it" });
clip(412, 416, led(sucked(room(BLUE, 0.9 * pump(0.3), 0.1) + riffX(0, 1, CYAN, 1.1))), { name: "Pull back" });
// ---- Last chorus: the red heart in the blue flood, the crowd, heart and room
// trading colours on every beat, then struck white with everything lit.
clip(416, 424, led(max(flood(), room(BLUE, 1.2 * pump(0.35), 0) + couch() * (1 - heart(1)) * BLUE * 0.3 * pump(0.4) + heartRiff(RED, 1.1) + RED * heart(heartBeat()) * (0.3 + 0.5 * exp(-4 * kA())))), { name: "Last chorus: red heart, blue flood" });
clip(424, 432, led((rails() + low()) * halves() * 1.3 * pump(0.2) + riffX(0.52, 1, CYAN, 1.3) + crowd(0.46, 1.3) + confetti(0.5)), { name: "Last chorus: the crowd" });
clip(432, 440, led(mod(beatN(), 2) < 1 ? room(BLUE, 1.2 * pump(0.4), 0) + couch() * (RED * heart(1) * 1.2 + BLUE * (1 - heart(1)) * 0.6) * pump(0.5) : room(RED, 1.2 * pump(0.4), 0) + couch() * (BLUE * heart(1) * 1.2 + RED * (1 - heart(1)) * 0.6) * pump(0.5)), { name: "Last chorus: heart and room trade every beat" });
clip(440, 448, led(room(mod(beatN(), 2) < 1 ? PINK : BLUE, 1.35 * pump(0.4), 0) + mix(RED * 1.1, ICE, 0.85 * exp(-7 * kA())) * heart(heartBeat() + 0.06) * (0.7 + 0.6 * exp(-3 * kA())) + couch() * (1 - heart(1.05)) * BLUE * 0.4 + confetti(1) * (1 - heart(1.05))), { name: "Last chorus: everything" });
clip(448, END, led(RED * heart(0.7 + 0.2 * exp(-4.5 * ph * 0.469)) * (0.3 + 0.7 * exp(-4.5 * ph * 0.469)) + room(BLUE, 0.15)), { fade: [0, 5], name: "Still beating" });
