// timeline: 862e26dc60a6c9155cbe71c81913d823a3d32cd321afe5d3ac93c18ce119a1db
// also: f23cb2a5d59fac0403c3587a0207eed99a44930be5c329b495c32c4cf001a840
// concept: Black light: the cover's glowing crown fans out from the couch across every wall with the slap bass, the falsetto rides the bars by pitch, a shadow creeps round the room in the hooks and the stops blink everything out.
title("Redbone");
// Black light. The cover's glowing crown of rods becomes rays fanning out
// across the room from the couch bars (the face), pulsing with the slap bass.
// The falsetto is a white-blue glow on the bars, the keys glint like the
// droplets, and in the hooks a shadow creeps round the room ("creepin'").
// The stops blink the room out; after the near-silent one the whole crown
// lights for the peak. The solos drift the black light toward magenta.

const uv = gradient("#03010f", "#1a0a6b", "#3a35d6", "#7fd4ff", "#e6fbff");
const violet = gradient("#05010d", "#3b0a6b", "#9a2bd6", "#ff6ad5", "#ffe6fb");
const glow = hex("#bdf2ff");

// Rays fanning from the bars (the face) across every wall: n rods, turning
// slowly, reaching further with the bass. The bars themselves stay the face.
const crown = (pal, rods, reach, turn) => {
  const c = centre("bars");
  const a = atan2(z - c.z, x - c.x) / TAU;
  const ray = pow(0.5 + 0.5 * cos(TAU * (a * rods + turn)), 4);
  const d = dist(c);
  const length = 2.2 + reach * (0.5 + env("bass"));
  return pal(clamp(0.5 + 0.45 * ray)) * ray * smoothstep(length + 0.8, length - 0.6, d) * (1 - on("bars"));
};
// The dark room between rays, alive with slow UV haze.
const blacklight = (pal, level) => pal(0.15 + 0.25 * fbm([rx * 3, ry * 2, rz * 3 + t * 0.05], 3)) * level;
// The falsetto's last second and a half of melody drawn across the bars,
// newest on the right, over its range (F#3 to G5).
const falsetto = (level) => contour(glow, "vocals.pitch", 54, 79, "vocals", 1.6) * level;
// Keys and glockenspiel as droplet glints.
const droplets = (col, level) => col * step(0.9, hash(i, f, count("other"))) * exp(-9 * since("other")) * strength("other") * level;
// A shadow sector creeping round the room once every few bars.
const creep = (bars_) => {
  const c = centre("room");
  const a = fract(atan2(z - c.z, x - c.x) / TAU - cb / (8 * bars_));
  return WHITE * (1 - 0.85 * bell(min(a, 1 - a) / 0.07));
};
// The stops blink the room out for their beat.
const blink = () => WHITE * (1 - 0.95 * step(since("stop"), 0.45));

clip(sec(0), 4, blacklight(uv, 0.5), { fade: [4, 0], name: "Black light" });
clip(4, 68, blacklight(uv, 0.35) + crown(uv, 16, 1.2, cb / 64) * 0.8 + hit(uv(0.7) * 0.3, "kick", 10), { name: "Slap bass crown" });
clip(68, 188, blacklight(uv, 0.4) + falsetto(0.8) + droplets(glow, 0.6) + crown(uv, 8, 0.6, cb / 96) * 0.35, { name: "Paranoid" });
clip(188, 236, blacklight(uv, 0.3) + falsetto(1.1) + crown(uv, 24, 1.6, cb / 48), { name: "Stay woke" });
clip(236, 308, blacklight(uv, 0.4) + falsetto(1) + crown(uv, 24, 1.8, cb / 48) + droplets(glow, 0.8), { name: "Creepin'" });
clip(236, 308, creep(4), { blend: "multiply" });
clip(308, 428, blacklight(uv, 0.4) + falsetto(1) + droplets(glow, 0.7) + crown(uv, 12, 0.9, cb / 64) * 0.5, { name: "Wait" });
clip(428, 484, blacklight(uv, 0.5) + falsetto(1.2) + crown(uv, 32, 2.6, cb / 32) * 1.3 + droplets(WHITE, 1), { name: "Peak crown" });
clip(428, 484, creep(2), { blend: "multiply" });
clip(484, 556, blacklight(uv, 0.45) + falsetto(1) + crown(uv, 24, 1.8, cb / 48) + droplets(glow, 0.9), { name: "Brilliant" });
clip(556, 644, blacklight(uv, 0.2) + hit(uv(0.6) * 0.5, "snare", 12) + crown(uv, 8, 0.4, cb / 96) * 0.3, { name: "Drums alone" });
clip(644, 788, blacklight(violet, mix(0.3, 0.5, cp)) + crown(violet, 20, 1.5, cb / 40) * mix(0.4, 1, cp) + droplets(hex("#ffd6f5"), 1), { name: "Solo" });
clip(788, END, blacklight(violet, 0.35) + crown(uv, 16, 1.2, cb / 64) * 0.7, { fade: [0, 32], name: "Fade" });
clip(sec(0), END, blink(), { blend: "multiply", name: "Stops" });
