// timeline: 0ce22f211c2dd45c40a2844dd826ed94da9daf2ba24879d0273240a4648a72ff
// concept: One day and one night on eight strings: every guitar strum rakes across the bars and they bulge and ring; the voice is a sun that rises blue, burns, and sets orange; after the beat switch the keys light windows in a dark city, the voice is a moon, the 808 a tide, and the strings come back in gold.
title("Nights");
// One day and one night, played on a guitar and then on a piano.
//   guitar      the song's signature: the eight bars are eight strings. Every
//               strum rakes across them, down, then up, and each string bulges
//               and rings out
//   voice       the sun, swelling with every word: it rises, it sets, and after
//               the switch it is a moon. While the strings have the wall it
//               warms the dining side instead
//   kick, snare pump the room's colour; the snare cracks along the windows
//   stops       the room goes out with the band
//   keys        after the switch: windows lighting up in a dark city
//   808         a tide from the floor. At the very end the strings return
// Blue noon, green afternoon, orange sunset, violet dusk; then deep night.
// Composed in linear light.

const led = (c) => pow(clamp(c), 1 / 2.8);
const ICE = [0.8, 0.9, 1];
const SKY = [0, 0.2, 1];
const GREEN = [0, 1, 0.22];
const SUN = [1, 0.3, 0.02];
const ORANGE = [1, 0.12, 0];
const ROSE = [1, 0, 0.3];
const VIOLET = [0.35, 0, 1];
const DEEP = [0.03, 0.03, 1];
const LAMP = [1, 0.3, 0.02];
const MOON = [0.16, 0.45, 1];
const slot = () => round((centre("bars").x - x) / 0.26 + 3.5);
const far = () => abs(slot() - 3.5);
const bx = () => (slot() - 3.5) * 0.26;
const couch = () => on("bars");
const rails = () => on("windows", "dining");
const low = () => on("counter");
const vo = () => env("voice.punch");
const kA = () => since("boom");
const cA = () => since("crack");

const room = (col, level, wall = 0.05) => (rails() + low()) * col * level + couch() * col * level * wall;
const pump = (base1 = 0.35) => base1 + (1 - base1) * exp(-4 * kA());
const crackle = (level) => on("windows") * ICE * exp(-13 * cA()) * level;
// The band stops dead for a beat; so does the room.
const halt = (b) => step(b, beat) * step(beat, b + 1);
const playing = () => 1 - clamp(halt(77) + halt(139) + halt(181) + halt(213) + halt(245) + halt(632));

// THE STRINGS.
const way = () => mod(count("strum"), 2);
const lag = () => since("strum") - (way() < 1 ? slot() : 7 - slot()) * 0.02;
const ring = () => (lag() < 0 ? 0 : exp(-3.6 * lag()));
const strings = (edge, fill1, level = 1) => {
  // The note sets where on the string it was fretted, the strum how far it swings.
  const at = mix(0.36, 0.64, env("strum.pos"));
  const w = (0.5 - abs(at - 0.5)) * (0.55 + 0.45 * strength("strum")) * ring() * (0.8 + 0.2 * cos(lag() * 55));
  return couch() * step(0.015, w) * (edge * bell((abs(u - at) - w) / 0.045) * (0.35 + 0.65 * ring()) + fill1 * step(abs(u - at), w) * (0.12 + 0.95 * ring() * ring())) * level;
};
const strumRoom = (col, level) => rails() * col * bell((u - (way() < 1 ? 1 : 0) - (way() < 1 ? -1 : 1) * since("strum") * 3) / 0.2) * level;
// A second way to play them: a light runs up every string as the strum reaches
// it, bounces at the top, and leaves the string glowing.
const plucks = (head, tail, level = 1) => {
  const p = lag() * 2.4;
  const at = p < 1 ? p : 2 - p;
  return couch() * step(0, lag()) * (head * bell((u - at) / 0.1) * exp(-1.6 * lag()) + tail * step(u, p) * exp(-4 * lag()) * 0.7) * (0.6 + 0.4 * strength("strum")) * level;
};
// Single notes of the fast guitar: a pick climbing one string after another.
const picked = (a, b, level = 1) => {
  // Its pitch chooses the string, so the line it plays is drawn across the wall.
  const n1 = floor(env("lead.pos") * 7.99);
  const d = abs(slot() - n1);
  const s1 = since("lead");
  return couch() * (mix(a, ICE, 0.35 * exp(-26 * s1)) * step(d, 0.4) * exp(-2.5 * s1) + b * bell((d - 1 - 6 * s1) / 0.8) * exp(-5 * s1) * 0.8) * level;
};

// THE SUN.
const disc = (h, r) => smoothstep(r + 0.035, r - 0.035, length([bx(), u - h, 0]));
const sun = (h, size, col, level = 1) => couch() * col * disc(h, size * (0.62 + 0.38 * vo())) * (0.3 + 0.7 * vo()) * level;
const rays = (h, size, col, level = 1) => couch() * col * bell((length([bx(), u - h, 0]) - size - 0.14 - 0.5 * since("strum")) / 0.07) * exp(-3.5 * since("strum")) * level;

// While the strings have the wall, the voice warms the dining side.
const warm = (level) => on("dining") * SUN * vo() * level;

const left = () => cl - cb;
const sucked = (scene) => {
  const g = 1 - smoothstep(3, 0.95, left());
  return left() < 0.8 ? BLACK : scene * (couch() * step(far(), 0.6 + 3.4 * g) * step(abs(u - 0.5), 0.03 + 0.5 * g) + (rails() + low()) * g);
};
const flash = (col = ICE, level = 1.1) => couch() * col * level * exp(-5 * ct);

// ---- Day.
clip(0, 38, led(sucked(room(SKY, mix(0.05, 0.3, cp)) + strings(mix(SKY, ICE, 0.45), SKY, mix(0.6, 0.9, cp)))), { name: "Guitar alone" });
clip(38, 86, led(playing() * (max(flash(mix(SKY, ICE, 0.25), 0.9), room(SKY, 1.1 * pump()) + strings(mix(SKY, ICE, 0.45), SKY, 1.2) + warm(1.2) + crackle(0.6)))), { name: "The band: blue morning" });
clip(86, 142, led(playing() * (room(SKY, 0.8 * pump()) + sun(mix(0.1, 0.5, cp), 0.42, SUN, 1.3) + rays(mix(0.1, 0.5, cp), 0.42, SKY, 1.1) + crackle(0.5))), { name: "Sunrise: the voice" });
clip(142, 150, led(sucked(playing() * (room(SKY, 0.4) + strings(mix(SKY, ICE, 0.45), SKY, 0.6)))), { name: "Hold" });
clip(150, 206, led(playing() * (max(flash(), room(GREEN, 1.15 * pump()) + strings(mix(GREEN, ICE, 0.35), GREEN, 1.25) + warm(1.2) + crackle(0.7)))), { name: "Chorus: green" });
clip(206, 270, led(playing() * (room(SKY, 0.95 * pump()) + plucks(mix(GREEN, ICE, 0.25), GREEN, 1.4) + warm(1.3) + crackle(0.5))), { name: "Afternoon: light up the strings" });
// ---- The sun's going down.
clip(270, 334, led(sucked(room(mix(ORANGE, ROSE, 0.85 * cp), mix(0.75, 1, cp) * pump(0.45)) + sun(mix(0.6, 0.02, smoothstep(0.1, 1, cp)), mix(0.48, 0.66, cp), mix(SUN, ORANGE, 0.8 * cp), 1.4) + strings(ROSE, ROSE, 1.1) * (1 - disc(mix(0.6, 0.02, smoothstep(0.1, 1, cp)), mix(0.52, 0.7, cp))) + crackle(0.5))), { name: "The sun's going down" });
clip(334, 374, led(max(flash(mix(SUN, ICE, 0.2), 1.1), room(ROSE, 1.2 * pump()) + strings(SUN, ORANGE, 1.5) + warm(1.2) + crackle(0.7))), { name: "Chorus: the last light" });
clip(374, 430, led(room(DEEP, 0.95 * pump()) + strings(mix(SKY, ICE, 0.2), SKY, 1) * (1 - disc(0.5, 0.52)) + sun(0.5, 0.48, ROSE, 1.3) + crackle(0.4)), { name: "Dusk" });
const swell = () => env("low.level");
clip(430, 470, led(sucked(room(DEEP, 0.12 + 0.55 * swell()) + couch() * DEEP * step(u, 0.1 + 0.5 * swell()) * 0.5 + couch() * ROSE * bell((u - 0.5 - 0.35 * vo() * sin(TAU * (slot() / 6 - cb / 8))) / 0.08) * vo() * 1.3 + strumRoom(ROSE, 0.8))), { name: "All my night" });
// ---- The guitar runs away.
clip(470, 502, led(sucked(room(DEEP, 0.7 * pump()) + picked(mix(SKY, ICE, 0.12), VIOLET, 1.1) + warm(1) + crackle(0.6))), { name: "The guitar runs" });
// The peak of the day: every note strikes from both ends of the wall, every
// kick fills it, and the whole room burns.
const blaze1 = (level) => {
  const n1 = floor(env("lead.pos") * 3.99);
  const s1 = since("lead");
  return couch() * (mix([1, 0.2, 0], ICE, 0.3 * exp(-26 * s1)) * step(abs(far() - 0.5 - n1), 0.4) * exp(-3.5 * s1) + ROSE * exp(-4.5 * kA()) * 0.9) * level;
};
clip(502, 550, led(max(flash(), room(mod(floor(cb / 8), 2) < 1 ? ROSE : VIOLET, 1.4 * pump(0.3)) + blaze1(mix(0.85, 1.05, cp)) + rails() * SUN * exp(-9 * since("lead")) * 0.4 + crackle(0.8))), { name: "Every string at once" });
clip(550, 558, led(sucked(room(ORANGE, 0.4 * (1 - cp)) + picked(SUN, ROSE, 1 - 0.6 * cp))), { name: "Out" });

// ==== NIGHT.
// The city: eight buildings, six floors. Each key lights a few windows, which
// go out slowly.
const floorN = () => floor(u * 6);
const pane = () => smoothstep(0.12, 0.2, fract(u * 6)) * smoothstep(0.88, 0.8, fract(u * 6));
const litBy = (k) => step(0.86, hash(slot(), floorN(), count("keys") - k)) * (k < 1 ? 0.25 + 1.1 * exp(-2.5 * since("keys")) : 0.42 / (k + 0.4) * exp(-0.5 * since("keys")));
const city = (level) => couch() * pane() * LAMP * min(1.1, sum(4, (k) => litBy(k))) * level;
const moon = (level) => couch() * MOON * disc(0.58, 0.46 * (0.6 + 0.4 * vo())) * (0.15 + 0.85 * vo()) * level;
const deep1 = (level) => room(DEEP, level * (0.55 + 0.45 * exp(-3 * kA())), 0.08);
// The 808: water up the wall and through the room, then back.
const wave1 = (reach) => reach * swell() * (0.8 + 0.12 * sin(TAU * (slot() / 6 - cb / 6)));
const tide = (reach, col, level = 1) => couch() * (col * step(u, wave1(reach)) * 0.7 + mix(col, ICE, 0.3) * bell((u - wave1(reach)) / 0.05) * smoothstep(0.05, 0.2, swell())) * level;
clip(558, 590, led(deep1(0.4) + city(1)), { fade: [2, 0], name: "The switch: lights in the city" });
clip(590, 630, led(deep1(0.45) + city(0.7) + moon(1)), { name: "The moon speaks" });
clip(630, 638, led(sucked(playing() * (deep1(0.3) + city(0.8)))), { name: "Hold your breath" });
clip(638, 718, led(max(flash(), room(DEEP, 0.15 + 1.1 * swell(), 0) + tide(0.75, DEEP, 1.2) + city(0.9) * step(wave1(0.75) + 0.04, u) + low() * MOON * exp(-6 * kA()) + crackle(0.5))), { name: "The tide" });
clip(718, 758, led(room(VIOLET, 0.12 + 1.1 * swell(), 0.12) + couch() * MOON * disc(0.5, 0.75 * (0.45 + 0.55 * vo())) * (0.12 + 0.95 * vo()) + on("windows") * LAMP * 1.4 * step(0.6, hash(floor(u * 7), count("keys"))) * exp(-1.6 * since("keys")) + low() * MOON * exp(-6 * kA()) + crackle(0.5)), { name: "Full moon" });
clip(758, 822, led(max(flash(LAMP, 0.9), room(mix(VIOLET, DEEP, step(0.5, mod(floor(cb / 8), 2))), 0.2 + 1.15 * swell(), 0.1) + tide(0.3, DEEP, 1) + strings(LAMP, LAMP, 1.15) * step(wave1(0.3) + 0.04, u) + on("dining") * LAMP * vo() * 1.3 + low() * MOON * exp(-6 * kA()) + crackle(0.6))), { name: "The strings come back at night" });
clip(822, END, led(deep1(0.25 * (1 - cp)) + city(1 - cp)), { fade: [0, 3], name: "Every night" });
