// timeline: c29331e118834cc5aa094e56a3f8b4fb22b886660d0ba800eff099a23be88496
// concept: Hip-hop rig: kick punches the floor strips, snare slaps the bars, synth bass jumps along the counter, strings run the window wall, and every sung 'flashing lights' fires a camera flash with two echoes.
title("Flashing Lights");
// Instruments first, hip-hop weight. The kick punches the counter and dining
// strip, the snare slaps the bars white, hats spark on the windows, the synth
// bass jumps along the counter note by note, the strings and synth play as
// coloured runs along the window and dining rails, and the voice is a narrow
// band on the bars. On every sung "flashing lights" a camera flash fires
// somewhere in the room with two echoes. The cover's purple-to-sunset sky
// stays a dim background.

const sky = gradient("#12062b", "#4a1a86", "#a43a9e", "#ff6f91", "#ffb36b");
const pop = cyclic("#ff2d95", "#ffe14d", "#2dd4ff", "#b6ff4d");
const flash = hex("#fff6e8");
const amber = hex("#ffae5c");
const rose = hex("#ff5fa8");

const backdrop = (level) => sky(clamp(0.9 - 0.75 * ry + 0.4 * (fbm([rx * 3, ry * 2 + t * 0.05, rz * 3], 3) - 0.5))) * (0.4 + 0.6 * ry) * level;
// One camera flash on a fixture, then its ring of colour.
const shot = (k, age, size) => {
  if (age < 0) return BLACK;
  const pick = hash(k, 2);
  const base = pick < 0.25 ? centre("windows") : pick < 0.5 ? centre("bars") : pick < 0.75 ? centre("dining") : centre("counter");
  const d = dist(base + [mix(-0.9, 0.9, hash(k, 1)), 0, 0]);
  return flash * exp(-9 * age) * bell(d / (0.8 * size)) * 1.6 + pop(hash(k, 4)) * bell((d - age * 2.2 * size) / 0.25) * exp(-2 * age);
};
const lights = (event, size = 1) => {
  const k = count(event);
  const a = since(event);
  return shot(k, a, size) + shot(k + 0.33, a - 0.42, size) * 0.6 + shot(k + 0.66, a - 0.84, size) * 0.35;
};
// The rig.
const kick = (level) => punch(amber, "kick", 7) * on("counter", "dining") * level;
const clap = (col, level) => slap(col, "snare", 10) * on("bars") * level;
const hats = (level) => sparkle(WHITE, "hat", 0.07, 14) * on("windows") * level;
const synthBass = (level) => bassline(sky, "bass", "bass", 0.2) * on("counter") * level;
const strings = (level) => trail(riff(pop, "other", 0.09), -0.5, 0.85) * on("windows", "dining") * 1.8 * level;
const rap = (col, level) => band(col, "vocals.pitch", "vocals", 0.09) * on("bars") * level;
const rig = (level) => kick(1.2 * level) + clap(rose, level) + hats(0.7 * level) + synthBass(level) + strings(level) + rap(amber, level);

// Intro: synth bass and strings only.
clip(sec(0), 8, backdrop(0.25) + synthBass(1) + strings(1), { fade: [8, 0], name: "Intro" });
// Hook one: drums arrive; the hook's lyric fires the cameras.
clip(8, 40, backdrop(0.2) + rig(1), { name: "Hook" });
clip(8, 40, lights("lyric"), { blend: "add" });
// Verses: the full rig, the voice brighter.
clip(40, 100, backdrop(0.15) + rig(1) + rap(WHITE, 0.4), { name: "Verse one" });
clip(88, 96, lights("hit", 0.6) * 0.6, { blend: "add", name: "Paparazzi" });
clip(100, 136, backdrop(0.2) + rig(1.1), { name: "Hook two" });
clip(100, 136, lights("lyric"), { blend: "add" });
clip(136, 196, backdrop(0.15) + rig(1) + rap(WHITE, 0.4), { name: "Verse two" });
// Last hooks: bigger, and the strings take the whole room.
clip(196, 228, backdrop(0.2) + rig(1.15), { name: "Hook three" });
clip(196, 228, lights("lyric", 1.2), { blend: "add" });
clip(228, 264, backdrop(0.25) + rig(1.3) + trail(riff(pop, "other", 0.05), -0.5, 0.8) * on("bars", "counter") * 0.6, { name: "Hook four" });
clip(228, 264, lights("lyric", 1.4), { blend: "add" });
// Outro: the hook without words, then drums out.
clip(264, 296, backdrop(0.2) + rig(1), { name: "Outro" });
clip(264, 296, lights("lyric"), { blend: "add" });
clip(296, END, backdrop(0.3) + strings(0.9) + synthBass(0.6) + rap(amber, 0.8), { fade: [0, 12], name: "Drums out" });
