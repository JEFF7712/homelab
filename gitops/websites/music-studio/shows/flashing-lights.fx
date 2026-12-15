// timeline: c29331e118834cc5aa094e56a3f8b4fb22b886660d0ba800eff099a23be88496
// concept: Hip-hop rig: the synths step across the couch bars like a sequencer, the strings' melody is drawn along the window wall, claps flash the bars on 2 and 4, the synth bass plays along the counter, and every sung 'flashing lights' fires a camera flash with two echoes.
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
// Pitch signals span MIDI 24..96; map an instrument's own range onto a fixture.
const pitchAt = (pitch, lo, hi) => clamp(((env(pitch) * 72 + 24) - lo) / (hi - lo));
// The strings' top line (MIDI 57 to 80) as a light that follows the melody
// along the rail, flaring on each note.
const melodyLine = (pal, level) => {
  const at = pitchAt("other.pitch", 55, 82);
  const accent = strength("other_note") * exp(-6 * since("other_note"));
  return pal(at) * bell((u - at) / 0.07) * (0.35 * env("remainder") + 0.9 * accent) * level;
};
// The synth bass (B1 to B2) note by note at its pitch along the counter.
const bassNotes = (pal, level) => {
  const at = pitchAt("bass.pitch", 33, 49);
  return pal(0.4 + 0.5 * at) * bell((u - at) / 0.1) * strength("bass_note") * exp(-5 * since("bass_note")) * 1.4 * level;
};
// The rig.
const kick = (level) => punch(amber, "kick", 7) * on("counter", "dining") * level;
// The claps land on beats 2 and 4 throughout, so they follow the beat grid
// (the band-split snare detector misses some of them).
const clap = (col, level) => {
  const a = fract(bar * 2 - 0.5) * 1.3;
  const sweep = bell((1 - u - a * 8) / 0.35);
  return (col + WHITE * 0.5 * sweep) * exp(-10 * a) * (0.4 + 0.6 * sweep) * on("bars") * level;
};
// The synth 16ths step across the couch bars, one bar per note like a
// sequencer, with a bright spot at the note's pitch height.
const sequencer = (pal, level) => {
  const slot = (centre("bars").x - x) / 0.26 + 3.5;
  const k = count("other_note");
  const lit = bell((slot - fract(k / 8) * 8) / 0.45);
  const spot = bell((u - pitchAt("other.pitch", 55, 82)) / 0.12);
  return pal(fract(k / 8)) * lit * (0.5 + spot) * strength("other_note") * exp(-5 * since("other_note")) * on("bars") * level;
};
const hats = (level) => sparkle(WHITE, "hat", 0.07, 14) * on("windows") * level;
const synthBass = (level) => (bassNotes(sky, level) + bassline(sky, "bass", "bass_note", 0.25) * 0.3 * level) * on("counter");
const strings = (level) => trail(melodyLine(pop, 1.6), 0, 0.8) * on("windows", "dining") * level;
const rap = (col, level) => band(col, "vocals.pitch", "vocals", 0.09) * on("bars") * level;
const rig = (level) => kick(1.2 * level) + clap(rose, level) + hats(0.7 * level) + synthBass(level) + strings(level) + sequencer(pop, 2 * level) + rap(amber, 0.85 * level);

// Intro: synth bass and strings only.
clip(sec(0), 8, backdrop(0.25) + synthBass(1) + strings(1) + sequencer(pop, 1.2), { fade: [8, 0], name: "Intro" });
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
clip(228, 264, backdrop(0.25) + rig(1.3) + trail(melodyLine(pop, 1.2), 0, 0.8) * on("bars", "counter") * 0.6, { name: "Hook four" });
clip(228, 264, lights("lyric", 1.4), { blend: "add" });
// Outro: the hook without words, then drums out.
clip(264, 296, backdrop(0.2) + rig(1), { name: "Outro" });
clip(264, 296, lights("lyric"), { blend: "add" });
clip(296, END, backdrop(0.3) + strings(0.9) + synthBass(0.6) + sequencer(pop, 1) + rap(amber, 0.8), { fade: [0, 12], name: "Drums out" });
