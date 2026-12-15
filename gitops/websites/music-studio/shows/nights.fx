// timeline: 0ce22f211c2dd45c40a2844dd826ed94da9daf2ba24879d0273240a4648a72ff
// concept: Instruments first: guitar strums run the window wall, kick punches the counter, snare slaps the bars, the voice rides its pitch; day gold turns to sunset and indigo night around them.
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

// Dim background light from the window wall; never brighter than the rig.
const glow = (pal, level) => pal(0.35 + 0.3 * fbm([rx * 3 + t * 0.03, ry * 2, rz * 3], 3)) * (1 - 0.7 * rz) * level;
// The stops blink the room out for their beat.
const blink = () => WHITE * (1 - 0.94 * step(since("stop"), 0.36));
// Part one's rig, at a given drum intensity.
const guitar = (level) => trail(riff(strums, "other", 0.04), -0.6, 0.8) * level;
const drums = (pal, level) => punch(pal(0.85), "kick", 8) * on("counter") * 1.3 * level + punch(pal(0.6), "kick", 8) * on("dining") * 0.6 * level;
const snare = (col, level) => slap(col, "snare", 12) * on("bars") * level;
const hats = (level) => sparkle(WHITE, "hat", 0.06, 14) * level;
const bass = (pal, level) => bassline(pal, "bass", "bass", 0.22) * on("counter") * 0.6 * level;
const singer = (col, level) => band(col, "vocals.pitch", "vocals", 0.09) * on("bars") * level;

// Guitar alone.
clip(sec(0), 38, glow(day, 0.2) + guitar(1) * on(["windows", "dining"]) + singer(amber, 0.6), { fade: [6, 0], name: "Guitar alone" });
// The half-time beat comes in.
clip(38, 270, glow(day, 0.22) + guitar(1) * on(["windows", "dining"]) + drums(day, 1) + snare(amber, 0.8) + bass(day, 0.9) + singer(amber, 1), { name: "Half time" });
// Drums double: hats and a busier floor.
clip(270, 378, glow(day, 0.25) + guitar(1) * on(["windows", "dining"]) + drums(day, 1.2) + snare(amber, 1) + hats(0.8) * on("windows") + bass(day, 1) + singer(WHITE, 1), { name: "Double time" });
clip(378, 430, glow(day, 0.22) + guitar(1) * on(["windows", "dining"]) + drums(day, 1) + snare(amber, 0.9) + hats(0.6) * on("windows") + bass(day, 0.8) + singer(amber, 0.8), { name: "Bridge" });
// Drums out: bass, guitar and a high voice.
clip(430, 508, glow(day, 0.18) + guitar(1.1) * on(["windows", "dining"]) + bass(day, 1.1) + singer(WHITE, 1.1), { name: "No drums" });
clip(sec(0), 508, blink(), { blend: "multiply", name: "Stops" });
// Guitar alone again while the sun sets.
clip(508, 590, glow(dusk, mix(0.3, 0.05, cp)) + trail(riff(cyclic("#ff8a3d", "#c2412b", "#ffd27a"), "other", 0.04), -0.6, 0.8) * on(["windows", "dining"]) * mix(1, 0.3, cp) + drums(dusk, 0.5), { name: "Sunset guitar" });
// After the switch: voice and synth, then the heavy bass.
clip(590, 638, glow(night, 0.2) + env("other") * synth(fract(bar / 8) + 0.2 * rx) * 0.6 * on(["windows", "dining"]) + singer(ice, 1), { name: "Night synth" });
clip(632, 638, gather(green, centre("bars"), 3), { blend: "add", name: "Hold" });
clip(638, 822, glow(night, 0.22) + env("other") * synth(fract(bar / 8) + 0.2 * rx) * 0.5 * on(["windows", "dining"]) + bassline(night, "bass", "bass", 0.3) * on(["counter", "dining"]) * 0.9 + drums(night, 0.7) + snare(green, 0.6) + singer(ice, 1), { name: "Bass night" });
clip(638, 644, burst(night, centre("bars"), 4, 1), { blend: "add" });
clip(822, END, glow(night, 0.15) + singer(ice, 0.9), { fade: [0, 4], name: "Last word" });
