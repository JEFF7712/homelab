// timeline: 0ce22f211c2dd45c40a2844dd826ed94da9daf2ba24879d0273240a4648a72ff
// concept: The sun going down: gold window light, guitar glints and blinks on every stop for the day half; a visible sunset before the beat switch; indigo haze, green city lights and a rolling bass tide for the night.
title("Nights");
// The sun going down. Part one is late-afternoon light: gold falls across the
// room from the windows like the side-light on the Blonde cover, guitar
// strums glint along the rails and the voice glows amber on the bars. Every
// bar-long stop in the song blinks the whole room out for that beat. Before
// the beat switch the sun sets: the gold sinks and reddens and the drums
// leave. Part two is night: indigo haze, the cover's green as city light, a
// cool voice, and on the drop a slow bass tide rolling across the room.

const day = gradient("#3a1d0a", "#c8661e", "#ffb347", "#fff1c9");
const dusk = gradient("#12061f", "#5a1a3a", "#c2412b", "#ff8a3d");
const night = gradient("#020414", "#0d1b4a", "#1f3f8a", "#4fd1a5");
const green = hex("#5cf2a2");
const amber = hex("#ffb05a");
const ice = hex("#7fb8ff");

// Sunlight through the windows: brightest near them, falling off into the
// room, with slow moving dapples. height lowers the light as the sun sets.
const sun = (pal, level, height = 1) => {
  // rz is 0 on the window and dining wall and 1 at the couch and counter.
  const fromWindows = 1 - 0.75 * rz;
  const dapple = fbm([rx * 4 + t * 0.03, ry * 3, rz * 4], 3);
  const low = smoothstep(height + 0.25, height - 0.35, ry);
  return pal(clamp(0.25 + 0.45 * dapple + 0.15 * fromWindows)) * fromWindows * low * level;
};
// Guitar strums as glints running along the rails and counter.
const strum = (col, level) => {
  const a = since("other");
  return col * bell((u - hash(count("other"), f) ) / 0.05) * exp(-7 * a) * strength("other") * level;
};
// The voice on the bars, rising with its pitch.
const singer = (col, level) => {
  const v = env("vocals");
  const pitch = env("vocals.pitch");
  return col * v * bell((ry - 0.15 - 0.7 * pitch) * 2.2) * on("bars") * level;
};
// A bar-long stop blinks the room out; light returns on the next downbeat.
const blink = () => {
  const a = since("stop");
  return WHITE * (1 - 0.94 * step(a, 0.36) * step(0, a));
};
// Night: deep haze that breathes with the synths.
const haze = (level) => night(clamp(0.25 + 0.5 * fbm([rx * 2, ry * 2, rz * 2 + t * 0.04], 3) + 0.3 * env("other"))) * level;
// The bass tide after the drop: a broad crest crossing the room on each bar.
const tide = (level) => {
  const crest = fract(bar / 2);
  return night(0.8) * bell((rx - (crest * 1.6 - 0.3)) / 0.22) * (0.4 + env("bass")) * level;
};
// City lights at night: sparse green points that pulse with the hats.
const city = (level) => green * step(0.93, hash(i, f)) * (0.3 + 0.7 * exp(-6 * since("hat"))) * level;

// Part one: day.
clip(sec(0), 38, sun(day, 0.45) + strum(WHITE, 0.6), { fade: [8, 0], name: "Afternoon" });
clip(38, 142, sun(day, 0.6) + strum(WHITE, 0.7) + singer(amber, 0.4), { name: "Nine to five" });
clip(142, 270, sun(day, 0.7) + strum(WHITE, 0.8) + singer(amber, 0.55), { name: "Rough nights" });
clip(270, 374, sun(day, 0.9) + strum(WHITE, 1) + singer(amber, 0.6) + hit(amber * 0.25, "kick", 9), { name: "Every night fucks every day up" });
clip(374, 430, sun(day, 0.6) + strum(WHITE, 0.9), { name: "Bright bridge" });
clip(430, 502, sun(day, 0.5) + singer(amber, 0.45) + strum(WHITE, 0.5), { name: "Slowing" });
// The stops blink everything out.
clip(sec(0), 502, blink(), { blend: "multiply", name: "Blinks" });

// The sun sets: the light sinks and reddens, then the drums leave.
clip(502, 558, sun(dusk, mix(0.9, 0.4, cp), mix(1.2, 0.05, cp)) + strum(hex("#ff8a3d"), 0.5 * (1 - cp)), { name: "Sunset" });
clip(558, 590, haze(0.25 * cp) + sun(dusk, 0.15 * (1 - cp), 0.1), { name: "Dark" });

// Part two: night.
clip(590, 638, haze(0.45) + singer(ice, 0.45) + city(0.6), { name: "Night" });
clip(632, 638, gather(green, centre("bars"), 3), { blend: "add", name: "Hold" });
clip(638, 718, haze(0.5) + tide(0.9) + singer(ice, 0.5) + city(0.8), { name: "Bass tide" });
clip(638, 644, burst(night, centre("bars"), 4, 1), { blend: "add" });
clip(718, 758, haze(0.6) + tide(1) + singer(green, 0.6) + city(1), { name: "Peak" });
clip(758, END, haze(0.4) + singer(ice, 0.45) + city(0.5), { fade: [0, 24], name: "Till dawn" });
