// timeline: aa54a8b58400dbeb6c218a09ccfc713f377221cdc07a07e94f697dcbf9a8af43
// concept: A house party on a dance floor of light: the riff flips the tiles, the crowd jumps on the kick, every build-up snare drops a tile until the floor is full, Rihanna dances as a gold ribbon, and 'We found love' is a heart that is drawn, beats, fills up and finally trades red and white with the whole room.
title("We Found Love");
// A house party. The couch is a dance floor of 32 tiles and everyone on it.
//   riff    six hits a bar flip the floor's pattern, or hop big blocks about
//   kick    the crowd jumps: every other column leaps, then the others
//   offbeat the ceiling answers in gold, boom-tss
//   snares  drop a tile each onto the floor until it is full, then the drop
//   voice   a gold ribbon dancing over the floor
// The words bring the pictures: yellow diamonds, light through an open door,
// a heartbeat, and for "We found love" a heart, first in outline, then whole
// and beating, then on top of everything. The Talk That Talk cover's red and
// pink lips, gold rings and white. Composed in linear light.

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
const tint = (k) => {
  const c = floor(mod(k, 3));
  return c < 1 ? RED : c < 2 ? GOLD : PINK;
};

const far = () => abs(slot() - 3.5);
const rA = () => since("riff");
const nR = () => count("riff");
const kA = () => since("boom");
const oA = () => since("off");

// THE FLOOR. Six designs, one a hit; the colour turns over every bar.
const design = () => {
  const p = mod(nR() - 1, 6);
  return p < 1 ? step(row(), 0.5) : p < 2 ? step(1.6, far()) : p < 3 ? step(abs(row() - 1.5), 0.6) : p < 4 ? step(far(), 1.6) : p < 5 ? step(2.5, row()) : step(0.5, mod(slot() + row(), 2));
};
const floorFlip = (level) => couch() * tileEdge() * design() * tint(floor((nR() - 1) / 2)) * (0.22 + 0.78 * exp(-5 * rA())) * level;
// Four big blocks hopping to the other half on every hit, trading colours.
const hop = (level) => {
  const c = floor(slot() / 2);
  return couch() * smoothstep(0.02, 0.06, fract(u * 2)) * step(0.5, mod(c + floor(u * 2) + nR(), 2)) * tint(c + nR()) * (0.25 + 0.75 * exp(-5 * rA())) * level;
};
// Drop two: one huge formation a beat, one colour a beat.
const formation = (level) => {
  const p = mod(floor(beat + 0.03), 4);
  const on1 = p < 1 ? step(u, 0.5) : p < 2 ? step(1.6, far()) : p < 3 ? step(0.5, u) : step(far(), 1.6);
  return couch() * on1 * tint(floor(beat + 0.03)) * (0.25 + 0.75 * exp(-3.5 * kA())) * level;
};
// Squares opening from the middle.
const squares = (level) => {
  const d = max(far() - 0.5, abs(row() - 1.5) - 0.5);
  return couch() * tileEdge() * step(abs(d - mod(nR() - 1, 4)), 0.3) * tint(floor((nR() - 1) / 4)) * (0.25 + 0.75 * exp(-4 * rA())) * level;
};
// The riff on the rails, in blocks, when the couch is busy.
const railTiles = (col, level) => rails() * col * step(0.5, mod(floor(u * 6) + f + nR(), 2)) * (0.15 + 0.85 * exp(-6 * rA())) * level;

// THE CROWD. Alternate columns leap to full height on the kick and fall.
const crowd = (level, reach = 1) => {
  const top = reach * (0.1 + 0.95 * exp(-2.6 * kA()));
  return couch() * step(0.5, mod(slot() + floor(beat + 0.03), 2)) * smoothstep(top + 0.02, top - 0.02, u) * tint(floor(beat + 0.03)) * level
    + couch() * step(mod(slot() + floor(beat + 0.03), 2), 0.5) * smoothstep(0.12, 0.08, u) * RED * 0.5 * level;
};
const thump = (level) => low() * RED * exp(-6 * kA()) * level;
const tips = (level) => couch() * smoothstep(0.88, 0.92, u) * ICE * exp(-16 * oA()) * level;
const tss = (level) => rails() * GOLD * step(0.5, mod(floor(u * 5) + floor(beat), 2)) * exp(-8 * oA()) * 0.6 * level;
const strobeClap = (level) => (on("windows") + low()) * ICE * exp(-12 * since("clap")) * level;
const confetti = (level) => couch() * step(0.9, hash(slot(), floor(u * 12), count("off"))) * mix(ICE, tint(floor(hash(slot(), floor(u * 12), 7) * 3)), 0.8) * exp(-4 * oA()) * level;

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
const runner = () => {
  const a = atan2(u - 0.55, (slot() - 3.5) / 7) / TAU;
  const d = abs(fract(a - nR() / 12 + 0.5) - 0.5);
  return bell(min(d, abs(d - 0.5)) / 0.07);
};
const bigHeart = (level) => RED * heart(0.86 + 0.18 * exp(-4.5 * kA())) * (0.45 + 0.75 * exp(-4 * kA())) * level;
const beatAge = () => ph * 0.469;
const pulse = () => exp(-4.5 * beatAge());

// RIHANNA. The ribbon.
const vo = () => env("voice.punch");
const ribbon = (col, level) => {
  const y1 = 0.5 + 0.4 * vo() * sin(TAU * (slot() / 7 - cb / 4));
  return couch() * col * bell((u - y1) / (0.045 + 0.09 * vo())) * smoothstep(0.03, 0.2, vo()) * (0.4 + 0.6 * vo()) * 1.3 * level;
};
const sungRails = (col, level) => on("dining") * col * smoothstep(vo() + 0.04, vo() - 0.04, abs(2 * u - 1)) * step(0.05, vo()) * level;

// YELLOW DIAMONDS.
const gem = (cx, size) => couch() * smoothstep(size + 0.05, size - 0.05, abs(slot() - cx) / 2 + abs(u - 0.5) / 0.55);
const gems = (level) => {
  const stage = floor(cb / 8) + (beat > 250 ? 2 : 0);
  const side = mod(nR(), 2) < 1 ? 1 : 0 - 1;
  const size = 0.3 + 0.7 * exp(-3 * rA());
  const wide = stage < 2 ? 2 : 2.6;
  const one = GOLD * gem(3.5 + side * wide, size);
  const two = stage > 2 ? PINK * gem(3.5 - side * wide, size) : BLACK;
  return max(max(one, two) * level, self(0) * (stage < 1 ? 0 : 0.84));
};
const facets = (level) => {
  const s0 = 0.3 + 0.55 * mod(nR() - 1, 3);
  return GOLD * gem(3.5, s0) * (1 - gem(3.5, s0 - 0.42)) * (0.25 + 0.75 * exp(-3 * rA())) * 1.2 * level;
};

// THE STACK. Every snare of a build lands a tile, white as it lands; the first
// build stacks from the ground, the second grows from the middle. Full floor,
// a beat of darkness, drop.
const landed = () => cp - since("roll") / (cl * 0.469);
const stack = (order, col) => {
  const n0 = landed() * 34;
  const in1 = step(order, n0);
  const new1 = smoothstep(n0 - 3.2, n0 - 1, order) * in1;
  return couch() * tileEdge() * (col * in1 * mix(0.35, 0.8, cp) + ICE * new1 * exp(-9 * since("roll")) * 1.2);
};
const ground = () => row() * 8 + mod(slot() * 3 + row() * 5, 8);
const outward = () => (max(far() - 0.5, (abs(row() - 1.5) - 0.5) * 3) * 8 + mod(slot() * 3 + row() * 5, 8));
const climbRails = (col) => rails() * col * step(abs(2 * u - 1), cp) * (0.25 + 0.75 * exp(-8 * since("roll"))) * 0.8 + low() * col * cp * 0.6;
const blast = () => ICE * exp(-8 * ct);

// ---- The synth alone, then the first verse: diamonds.
clip(0, 16, led(facets(mix(0.25, 0.8, cp)) + rails() * GOLD * 0.12 * cp), { fade: [4, 0], name: "Diamonds" });
clip(16, 48, led(gems(mix(0.7, 1, cp)) + sungRails(GOLD, 0.9) + on("windows") * GOLD * 0.1 * cp + low() * RED * 0.25 * cp), { name: "Yellow diamonds in the light" });
// ---- The claps arrive; she dances over the floor.
clip(48, 80, led(ribbon(GOLD, 1) + couch() * RED * (0.02 + 0.07 * exp(-6 * since("clap"))) + strobeClap(0.45) + railTiles(PINK, 0.7) * on("dining")), { name: "The way I'm feeling" });
// ---- We found love: the heart, drawn, and a little fuller with every line.
clip(80, 112, led(PINK * outline(0.92 + 0.1 * pulse()) + ICE * outline(0.92 + 0.1 * pulse()) * runner() * exp(-5 * rA()) * 0.45 + RED * heart(0.92 + 0.1 * pulse()) * (0.04 + 0.14 * floor(cb / 8)) * (0.5 + 0.5 * pulse()) + strobeClap(0.4) + railTiles(PINK, 0.8) * on("dining")), { name: "We found love: a heart in outline" });
// ---- Build and drop one.
clip(112, 143, led(stack(ground(), mix(RED, GOLD, row() / 3)) + climbRails(RED)), { name: "The climb" });
clip(143, 144, BLACK, { name: "Hold it" });
clip(144, 152, led(max(blast(), crowd(1) + tips(0.4) + thump(1) + tss(1))), { name: "Drop: everybody jumps" });
clip(152, 160, led(hop(1) + thump(1) + tss(1)), { name: "Drop: blocks hop" });
clip(160, 168, led(crowd(1) + tips(0.4) + thump(1) + tss(1) + confetti(0.6)), { name: "Drop: jump again" });
clip(168, 176, led(floorFlip(1.1) + thump(1) + tss(1)), { name: "Drop: the floor flips" });
// ---- Verse two: light through an open door; then only a heartbeat.
const door = () => {
  const w = min(0.6 + 3.2 * vo(), 1.6 + floor(cb / 8));
  return couch() * (ICE * step(far(), w) * (0.1 + 0.4 * vo()) + GOLD * 0.7 * step(w, far()) * step(far(), w + 1));
};
clip(176, 200, led(door() + thump(1) + rails() * RED * exp(-6 * kA()) * 0.5), { name: "Light through an open door" });
clip(200, 208, led(RED * heart(0.66 + 0.24 * exp(-5 * kA())) * (0.4 + 0.6 * exp(-5 * kA())) + low() * RED * exp(-6 * kA()) * 0.6), { name: "Feel the heartbeat in my mind" });
clip(208, 232, led(ribbon(GOLD, 1) + couch() * RED * smoothstep(0.26, 0.24, u) * tileEdge() * exp(-5 * kA()) + thump(0.8) + tss(0.6)), { name: "The way I'm feeling, with the kick" });
clip(232, 239.5, led(stack(ground(), PINK) + climbRails(PINK)), { name: "Quick climb" });
clip(239.5, 240, BLACK, { name: "Hold it" });
// ---- We found love: whole, and beating.
clip(240, 256, led(max(blast(), (floor(cb / 4) == 1 ? PINK * outline(0.92 + 0.12 * exp(-4.5 * kA())) * 1.1 + bigHeart(0.12) : floor(cb / 4) == 2 ? bigHeart(1) * (step(0.5, mod(step(3.5, slot()) + floor(beat + 0.02), 2)) * 0.95 + 0.05) : bigHeart(1)) + thump(1) + railTiles(PINK, 0.9))), { name: "We found love: the heart beats" });
// The same heart, as a hole in a gold floor.
const flipped = () => mod(floor(cb / 4), 2);
const around = () => couch() * (1 - heart(0.95 + 0.12 * exp(-4.5 * kA())));
clip(256, 272, led((flipped() < 1 ? around() * GOLD * (0.45 + 0.5 * exp(-4 * kA())) : bigHeart(1)) + thump(1) + railTiles(flipped() < 1 ? GOLD : PINK, 0.8)), { name: "We found love: the heart cut out" });
// ---- The lights go down: diamonds again.
clip(272, 288, led(facets(0.5) * smoothstep(0, 0.3, cp) + RED * outline(1 + ct * 0.5) * exp(-1.2 * ct)), { name: "Quiet" });
clip(288, 316, led(gems(0.95) + sungRails(GOLD, 0.9) + low() * RED * 0.25 * cp), { name: "Side by side" });
clip(316, 320, led(facets(0.6) * (1 - cp)), { name: "Breath" });
// ---- An empty heart fills from the bottom, a little with every clap, full just
// before the build.
const filling = () => {
  const full = (floor(cb + 0.05) + smoothstep(0, 0.12, since("clap"))) / 30;
  return PINK * outline(1) * (0.45 + 0.55 * exp(-5 * since("clap"))) + RED * heart(1) * smoothstep(full + 0.02, full - 0.02, u) * (0.5 + 0.5 * exp(-4 * since("clap"))) + ICE * heart(1) * bell((u - full) / 0.03) * exp(-7 * since("clap"));
};
clip(320, 352, led(filling() + sungRails(PINK, 0.9) + strobeClap(0.35)), { name: "We found love: the heart fills up" });
// ---- Build and drop two.
clip(352, 383, led(stack(outward(), mix(PINK, RED, fract(outward() / 16))) + climbRails(PINK)), { name: "The storm" });
clip(383, 384, BLACK, { name: "Hold it" });
clip(384, 392, led(max(blast(), formation(1.2) + thump(1) + tss(1))), { name: "Drop two: giant steps" });
clip(392, 400, led(hop(1.1) + thump(1) + tss(1)), { name: "Drop two: blocks hop" });
clip(400, 412, led(crowd(1.1) + tips(0.4) + thump(1) + tss(1) + confetti(1)), { name: "Drop two: everybody jumps" });
clip(412, 415.5, led(squares(1) + tss(0.8)), { name: "Turn" });
clip(415.5, 416, BLACK, { name: "Hold it" });
const struckHeart = () => mix(RED * 1.1, ICE, 0.85 * exp(-9 * kA())) * heart(0.94 + 0.12 * exp(-4.5 * kA())) * (0.6 + 0.6 * exp(-3 * kA()));
// ---- Last chorus: the heart, the crowd, then the heart trading red and white
// with the whole room, then both, with glitter thrown out from the middle.
const glitter = () => {
  const d = dist(centre("bars"));
  const lit1 = step(0.92, hash(f, floor(u * 14), floor(beat * 4)));
  return ICE * lit1 * bell((d - 0.2 - kA() * 7) / 0.8) * 0.9;
};
clip(416, 424, led(max(blast(), bigHeart(1.1) + thump(1.2) + railTiles(PINK, 1))), { name: "Last chorus: the heart" });
clip(424, 432, led(crowd(1.1) + tips(0.4) + thump(1.2) + tss(1.2) + confetti(1)), { name: "Last chorus: the crowd" });
clip(432, 440, led(mix(ICE * 0.3, RED * 1.1, mod(floor(beat + 0.02), 2) < 1 ? heart(1) : 1 - heart(1)) * (couch() + rails() * 0.6) * (0.5 + 0.5 * exp(-4 * kA())) + thump(1.2)), { name: "Last chorus: red on white, white on red" });
clip(440, 448, led(struckHeart() + glitter() * (1 - heart(1.12)) + rails() * tint(floor(beat)) * (0.35 + 0.65 * exp(-4 * kA())) + low() * RED * (0.3 + 0.9 * exp(-5 * kA()))), { name: "Last chorus: struck white, whole room" });
clip(448, END, led(RED * heart(0.68 + 0.2 * pulse()) * (0.3 + 0.7 * pulse()) + PINK * outline(0.68 + 0.2 * pulse()) * 0.5), { fade: [0, 5], name: "Still beating" });
