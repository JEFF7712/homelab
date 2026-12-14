// timeline: 58b44af2cb3e72037dbfde922530b63b181bf23968abaaf65aad1b6472f89d6c
// concept: A night flight: runway lights toward the couch, a rose haze for the voice and neon pulses that grow each chorus.
title("Arrivals II · Stateside");
// A night flight. Runway lights run toward the couch on every beat, the
// voice is a rose haze that hangs on the bars, and each chorus pulses the
// whole room in neon. The motif grows each time it returns: lights alone,
// then ripples from the bars, then a turning beam that leaves trails.

const dusk = gradient("#07031a", "#2a17c9", "#ff4fa3", "#ffe0ef");
const neon = cyclic("#ff2d95", "#7a3cff", "#00d9ff");
const ice = hex("#9fe3ff");
const rose = hex("#ff4f9e");
const amber = hex("#ffb36b");

// Runway lights: a head runs each fixture in pixel order every few beats.
const runway = (col, beats = 1, tail = 0.35) => {
  const d = fract(beat / beats) - u;
  return col * (d < 0 ? bell(d * 30) * 0.5 : exp((-3 * d) / tail));
};
// The voice as haze that hangs in the air after the line ends.
const haze = (col, keep = 0.92) => smoke(voice(col) * 1.3, keep);
// The room breathes on every beat; the bass sets how deep.
const pulse = (pal, depth = 1) =>
  spread(pal, ACROSS, 0.12) * (0.2 + depth * (0.3 + env("bass")) * exp(-5 * since("beat")));

clip(sec(0), 0, drift(dusk, 0.08, 1.4, 0.35) + haze(rose), { fade: [8, 0], name: "Dusk" });
clip(0, build(0), haze(rose) + drift(dusk, 0.1, 1.4, 0.25), { name: "Boarding" });
clip(0, build(0), runway(ice, 2) * 0.7, { on: ["windows", "counter"], blend: "add", fade: [8, 2] });
clip(build(0), drop(0), gather(rose, centre("bars"), 3.2) * 1.6 + WHITE * cp * cp * 0.35 * on("bars"), { name: "Taxi" });

clip(drop(0), 72, pulse(neon, 0.9), { name: "Lift-off" });
clip(drop(0), 72, runway(ice, 1) * 0.8, { on: ["windows", "counter", "dining"], blend: "add" });
clip(drop(0), drop(0) + 8, burst(neon, centre("bars"), 5), { blend: "add" });

clip(72, 96, haze(rose) + drift(dusk, 0.1, 1.4, 0.25), { name: "Cruise" });
clip(72, 96, runway(ice, 2) * 0.5, { on: "windows", blend: "add" });

clip(96, 160, pulse(neon, 1), { name: "Night flight" });
clip(96, 160, ripple(neon, "bar", centre("bars"), 3.5, 0.3), { blend: "add" });
clip(96, 160, runway(ice, 1) * 0.6, { on: ["windows", "counter"], blend: "add" });

clip(160, 208, drift(dusk, 0.05, 1.8, 0.4) + twinkle(neon, 0.12, 0.6) * 0.7 + haze(rose, 0.95), { fade: [4, 0], name: "Above the clouds" });
clip(208, build(1), haze(rose, 0.97) * 0.6, { name: "Hold" });
clip(build(1), drop(1), gather(WHITE, centre("bars"), 3.2) * 1.6 + rose * cp * cp * 0.4 * on("bars"), { name: "Descent" });

clip(drop(1), 280, pulse(neon, 1.1), { name: "Arrival" });
clip(drop(1), 280, ripple(neon, "beat", centre("bars"), 4, 0.25) * 0.8, { blend: "add" });
clip(drop(1), 280, trail(lighthouse(ice, centre("room"), 8, 0.05), -0.6, 0.88), { blend: "add" });
clip(drop(1), drop(1) + 8, burst(neon, centre("bars"), 6), { blend: "add" });

clip(280, END, haze(rose) + runway(amber, 4) * 0.4, { fade: [0, 16], name: "Gate" });
