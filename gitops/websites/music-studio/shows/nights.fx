// timeline: 0ce22f211c2dd45c40a2844dd826ed94da9daf2ba24879d0273240a4648a72ff
// concept: Instruments first with a new texture every section: the guitar riff drawn at its pitch, kick, snare, bass and a smooth voice band; then a hard black beat switch and a blue flood into the night of aurora, tide and orbiting lights.
title("Nights");
// Instruments first. Part one: every guitar strum launches a light along the
// window and dining rails, the kick punches the counter, the snare slaps the
// bars, hats spark on the windows, the bass glows along the counter and the
// voice is a narrow band on the bars that follows its pitch. When the drums
// double the room gets busier; when they drop out only bass, guitar and voice
// remain. Part two after the beat switch: the synth breathes on the window
// wall, the heavy bass rolls across the counter and dining, light drums.
// Background only: gold day turning to sunset, then indigo night; every
// bar-long stop blinks the room out.

const day = gradient("#2a1406", "#c8661e", "#ffb347", "#fff1c9");
const strums = cyclic("#ffd27a", "#ffffff", "#ffb347", "#ffe8b0");
const dusk = gradient("#12061f", "#5a1a3a", "#c2412b", "#ff8a3d");
const night = gradient("#020414", "#0d1b4a", "#1f3f8a", "#4fd1a5");
const synth = cyclic("#2f6bff", "#4fd1a5", "#7f5cff");
const amber = hex("#ffb05a");
const ice = hex("#9cc8ff");
const green = hex("#5cf2a2");

// Pitch signals span MIDI 24..96; map an instrument's own range onto a fixture.
const pitchAt = (pitch, lo, hi) => clamp(((env(pitch) * 72 + 24) - lo) / (hi - lo));
// A melodic line: every note lights a mark at its pitch along the fixture,
// fading as the next ones arrive, so the riff's shape is drawn in light.
const line = (pal, pitch, event, lo, hi, width) => {
  const at = pitchAt(pitch, lo, hi);
  return pal(at) * bell((u - at) / width) * strength(event) * exp(-4 * since(event));
};
// Dim background light from the window wall; never brighter than the rig.
const glow = (pal, level) => pal(0.35 + 0.3 * fbm([rx * 3 + t * 0.03, ry * 2, rz * 3], 3)) * (1 - 0.7 * rz) * level;
// The setting sun: light from the window wall sinking as height falls.
const sun_ = (pal, level, height) => pal(clamp(0.3 + 0.5 * fbm([rx * 4, ry * 3, rz * 4 + t * 0.03], 3))) * (1 - 0.7 * rz) * smoothstep(height + 0.25, height - 0.35, ry) * level;
// The bass tide: a broad crest crossing the room every two bars.
const tide = (level) => night(0.8) * bell((rx - (fract(bar / 2) * 1.6 - 0.3)) / 0.22) * (0.4 + env("bass")) * level;
// The stops blink the room out for their beat.
const blink = () => WHITE * (1 - 0.94 * step(since("stop"), 0.36));
// Part one's rig, at a given drum intensity.
// The guitar riff (C4 to C6) drawn note by note along the window wall.
const guitar = (level) => trail(line(strums, "guitar.pitch", "guitar_note", 40, 86, 0.05), 0, 0.82) * 1.6 * level;
const drums = (pal, level) => punch(pal(0.85), "kick", 8) * on("counter") * 1.3 * level + punch(pal(0.6), "kick", 8) * on("dining") * 0.6 * level;
const snare = (col, level) => slap(col, "snare", 12) * on("bars") * level;
const hats = (level) => sparkle(WHITE, "hat", 0.06, 14) * level;
// The bass line (C1 to D2) by pitch along the counter, glowing with its loudness.
const bass = (pal, level) => (line(pal, "bass.pitch", "bass_note", 22, 40, 0.12) + bassline(pal, "bass", "bass_note", 0.25) * 0.3) * on("counter") * level;
// Frank's last second and a half of melody drawn across the bars, newest
// on the right, over his range (higher in the day half, lower at night).
const singer = (col, level, lo = 52, hi = 70) => contour(col, "vocals.pitch", lo, hi) * level;

// Rigs for the day and the night.
const day1 = (level) => guitar(1) * on("windows", "dining") + drums(day, level) + snare(amber, 0.8 * level) + bass(day, 0.9) + singer(amber, 1);
const night1 = (level) => env("remainder") * synth(fract(bar / 8) + 0.2 * rx) * 0.6 * on("windows", "dining") + (line(night, "bass.pitch", "bass_note", 26, 40, 0.15) * 1.4 + bassline(night, "bass", "bass_note", 0.3) * 0.8) * on("counter", "dining") + drums(night, 0.9 * level) + snare(green, 0.6 * level) + singer(ice, 1, 45, 60);

// Part one: day. Each section adds its own texture to the instrument rig.
clip(sec(0), 38, glow(day, 0.18) + guitar(1) * on("windows", "dining") + singer(amber, 0.6), { fade: [6, 0], name: "Guitar alone" });
clip(38, 142, glow(day, 0.18) + day1(1) + sweep(day, ACROSS, 16, 0.25) * 0.25, { name: "Verses: warm sweep" });
clip(142, 206, glow(day, 0.2) + day1(1) + ripple(day, "snare", centre("bars"), 4, 0.3) * 0.6, { name: "Chorus: snare ripples" });
clip(206, 270, glow(day, 0.2) + day1(1) + lighthouse(amber, centre("room"), 16, 0.06) * 0.5, { name: "Hook: turning beam" });
clip(270, 334, glow(day, 0.22) + day1(0.85) + hats(0.8) * on("windows") + stripes(strums, ACROSS, 10, 1) * (0.6 + 0.4 * exp(-6 * since("hat"))) * 0.25, { name: "Double time: racing stripes" });
clip(334, 374, glow(dusk, 0.25) + day1(1.3) + burst(day, centre("bars"), 5, 2) * 0.5 + singer(WHITE, 0.4), { name: "Peak: downbeat bursts" });
clip(334, 374, burst(day, centre("bars"), 5, 2) * exp(-3 * since("bar")), { blend: "add" });
clip(374, 430, glow(day, 0.2) + day1(1) + hats(0.6) * on("windows") + twinkle(cyclic("#ffffff", "#fff1c9"), 0.08, 0.8) * 0.5, { name: "Bridge: white stars" });
clip(430, 502, drift(day, 0.08, 1.4, 0.16) + guitar(1.1) * on("windows", "dining") + bass(day, 1.1) + singer(WHITE, 1.1) + trail(line(cyclic("#fff1c9", "#ffd27a"), "piano.pitch", "piano_note", 55, 90, 0.06), 0, 0.85) * on("counter"), { name: "No drums: drift and piano" });
clip(sec(0), 502, blink(), { blend: "multiply", name: "Stops" });
// The sun sets while the guitar plays on.
clip(502, 556, sun_(dusk, mix(0.6, 0.15, cp), mix(1.1, 0.1, cp)) + trail(line(cyclic("#ff8a3d", "#c2412b", "#ffd27a"), "guitar.pitch", "guitar_note", 40, 86, 0.05), 0, 0.82) * 1.6 * on("windows", "dining") + drums(dusk, 0.5), { name: "Sunset" });
// The switch: black, then the synths flood the room blue from the bars.
clip(556, 558, BLACK, { blend: "replace", name: "The switch" });
clip(558, 590, night(0.55) * 0.6 + burst(gradient("#ffffff", "#7fb8ff", "#1f3f8a"), centre("bars"), 6, 0.8) * 1.4 + env("remainder") * synth(fract(bar / 8) + 0.2 * rx) * 0.5 * on("windows", "dining"), { name: "Blue flood" });
// Part two: night.
clip(590, 632, glow(night, 0.25) + aurora(night, 0.08, 0.7) * 0.6 * (0.4 + env("remainder")) + night1(0.6) + trail(line(cyclic("#cfe8ff", "#5cf2a2"), "piano.pitch", "piano_note", 60, 84, 0.06), 0, 0.85) * on("dining"), { name: "Night: aurora" });
clip(632, 638, gather(green, centre("bars"), 3) * 1.4, { blend: "add", name: "Hold" });
clip(638, 718, glow(night, 0.22) + night1(1) + tide(1) * 0.6 + ripple(night, "kick", centre("counter"), 5, 0.3) * 0.5, { name: "Bass drop: tide" });
clip(638, 644, burst(night, centre("bars"), 4, 1) * 1.3, { blend: "add" });
clip(718, 758, glow(night, 0.25) + night1(1) + orbit(cyclic("#5cf2a2", "#7fb8ff"), centre("room"), 4, 8, 0.04) * 0.7, { name: "Chorus: orbiting lights" });
clip(758, 822, glow(night, 0.2) + night1(0.8) + lighthouse(ice, centre("room"), 12, 0.05) * 0.5, { name: "Chorus: cyan beam" });
clip(822, END, glow(night, 0.15) + singer(ice, 0.9, 45, 60), { fade: [0, 4], name: "Last word" });
