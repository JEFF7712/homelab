// timeline: c29331e118834cc5aa094e56a3f8b4fb22b886660d0ba800eff099a23be88496
// concept: Paparazzi in a Graduation sky: each sung 'flashing lights' fires a camera flash and two echoes across the room, snares launch Murakami rings up the bars, and the hook widens with every return.
title("Flashing Lights");
// Paparazzi in a Graduation sky. The strings paint the cover's night-to-sunset
// sky across the room. Every sung "Flashing lights (lights, lights)" fires a
// camera flash somewhere in the room and two echoes elsewhere, each leaving a
// Murakami ring. Snares launch rings up the bars like the cover's bear. The
// hook widens on each return: bars, then the windows, then every fixture with
// trails; the outro hands the room back to the sky.

const sky = gradient("#12062b", "#4a1a86", "#a43a9e", "#ff6f91", "#ffb36b");
const pop = cyclic("#ff2d95", "#ffe14d", "#2dd4ff", "#b6ff4d");
const flash = hex("#fff6e8");
const amber = hex("#ffae5c");

// The cover's sky by height: purple night overhead, sunset low, drifting
// clouds, brighter when the strings swell.
const heavens = (level) => {
  const cloud = fbm([rx * 3, ry * 2 + t * 0.05, rz * 3], 3) - 0.5;
  // The horizon glows but stays below the sky so the low strips keep contrast.
  return sky(clamp(0.9 - 0.75 * ry + 0.5 * cloud)) * level * (0.55 + 0.6 * env("other")) * (0.4 + 0.6 * ry);
};

// One camera flash at a random point in the room, then its ring of colour.
const shot = (k, age, size) => {
  if (age < 0) return BLACK;
  // Land on a fixture: windows, bars, dining or counter, somewhere along it.
  const pick = hash(k, 2);
  const base = pick < 0.25 ? centre("windows") : pick < 0.5 ? centre("bars") : pick < 0.75 ? centre("dining") : centre("counter");
  const spot = base + [mix(-0.9, 0.9, hash(k, 1)), 0, 0];
  const d = dist(spot);
  return flash * exp(-9 * age) * bell(d / (0.8 * size)) * 1.6
    + pop(hash(k, 4)) * bell((d - age * 2.2 * size) / 0.25) * exp(-2 * age);
};
// "Flashing lights (lights, lights)": a flash and two echoes in new places.
const lights = (event, size = 1) => {
  const k = count(event);
  const a = since(event);
  return shot(k, a, size) + shot(k + 0.33, a - 0.42, size) * 0.6 + shot(k + 0.66, a - 0.84, size) * 0.35;
};
// Snare rings climbing each fixture, each in the next ring colour.
const launch = (speed = 2.2) => rise(pop(fract(count("snare") * 0.27)), "snare", speed, 0.07);
// The kick as warm floor light on the low strips.
const thump = (level) => hit(amber * level, "kick", 7);

clip(sec(0), 8, heavens(0.55), { fade: [12, 2], name: "Graduation sky" });

clip(8, 40, heavens(0.5), { name: "Hook" });
clip(8, 40, lights("lyric"), { blend: "add" });
clip(8, 40, launch(), { on: "bars", blend: "add" });
clip(8, 40, thump(0.5), { on: ["counter", "dining"], blend: "add" });

clip(40, 100, heavens(0.3) + voice(amber) * 0.45, { name: "Verse one" });
clip(40, 100, sparkle(WHITE * 0.6, "hat", 0.05, 12), { on: "windows", blend: "add" });
clip(40, 100, thump(0.35), { on: ["counter", "dining"], blend: "add" });
clip(88, 96, lights("hit", 0.7) * 0.8, { blend: "add", name: "Paparazzi" });

clip(100, 136, heavens(0.45), { name: "Hook returns" });
clip(100, 136, lights("lyric") + voice(amber) * 0.5, { blend: "add" });
clip(100, 136, launch(), { on: ["bars", "windows"], blend: "add" });
clip(100, 136, thump(0.5), { on: ["counter", "dining"], blend: "add" });

clip(136, 172, heavens(0.25) + voice(hex("#ff8a3d")) * 0.55, { name: "It's been a while" });
clip(136, 172, sparkle(amber * 0.6, "hat", 0.05, 12), { on: "windows", blend: "add" });
clip(136, 172, thump(0.4), { on: ["counter", "dining"], blend: "add" });

clip(172, 196, heavens(0.18) + voice(amber) * 0.4, { name: "Memory's museum" });
clip(172, 196, sparkle(WHITE * 0.4, "hat", 0.04, 12), { on: "windows", blend: "add" });

clip(196, 228, heavens(0.4), { name: "Hook, lighter" });
clip(196, 228, lights("lyric") + voice(amber) * 0.5, { blend: "add" });
clip(196, 228, launch(), { on: ["bars", "windows"], blend: "add" });

clip(228, 260, heavens(0.7), { name: "Hook, everywhere" });
clip(228, 260, lights("lyric", 1.4) + lights("snare", 0.5) * 0.5, { blend: "add" });
clip(228, 260, trail(launch(2.6), -0.5, 0.85), { blend: "add" });
clip(228, 260, thump(0.6), { on: ["counter", "dining"], blend: "add" });

clip(260, 296, heavens(0.5), { fade: [0, 8], name: "Lights out" });
clip(260, 296, lights("lyric") + launch(), { blend: "add", fade: [0, 16] });
clip(296, END, heavens(0.6), { fade: [4, 12], name: "Sky again" });
