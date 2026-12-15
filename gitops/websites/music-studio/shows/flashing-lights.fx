// timeline: c29331e118834cc5aa094e56a3f8b4fb22b886660d0ba800eff099a23be88496
// concept: Paparazzi in the Graduation cover's colours only (magenta, pink, sunset orange, two per section): synths step across the bars like a sequencer, claps flash on 2 and 4, camera flashes fire on every 'flashing lights', Kanye's melody is drawn across the bars, and the room goes black before the drums arrive and before the last hook.
title("Flashing Lights");
// Instruments first, hip-hop weight. The kick punches the counter and dining
// strip, the snare slaps the bars white, hats spark on the windows, the synth
// bass jumps along the counter note by note, the strings and synth play as
// coloured runs along the window and dining rails, and the voice is a narrow
// band on the bars. On every sung "flashing lights" a camera flash fires
// somewhere in the room with two echoes. Colour comes only from the
// Graduation cover's sky: its magenta, pink and sunset orange, two of them
// per section; white is kept for the camera flashes, claps and hats. The room goes black for half a
// beat before the drums arrive and before the last, loudest hook.

// The cover's colours (the song document's deep, main and bright shades),
// paired per section.
const dusk = gradient("#751e83", "#c16acf", "#d761ac");
const sunset = gradient("#860d63", "#d761ac", "#e8605a", "#ffb5ad");
const orchid = gradient("#751e83", "#b03fc0", "#f3adfe");
const ember = gradient("#751e83", "#c94a8a", "#e8605a");
const flash = hex("#fff6e8");

const backdrop = (pal, level) => pal(clamp(0.3 + 0.5 * ry + 0.4 * (fbm([rx * 3, ry * 2 + t * 0.05, rz * 3], 3) - 0.5))) * (0.4 + 0.6 * ry) * level;
// One camera flash on a fixture, then its ring of colour.
const shot = (k, age, size) => {
  if (age < 0) return BLACK;
  const pick = hash(k, 2);
  const base = pick < 0.25 ? centre("windows") : pick < 0.5 ? centre("bars") : pick < 0.75 ? centre("dining") : centre("counter");
  const d = dist(base + [mix(-0.9, 0.9, hash(k, 1)), 0, 0]);
  return flash * exp(-9 * age) * bell(d / (0.8 * size)) * 1.6 + sunset(hash(k, 4)) * bell((d - age * 2.2 * size) / 0.25) * exp(-2 * age);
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
const kick = (col, level) => punch(col, "kick", 7) * on("counter", "dining") * level;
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
const synthBass = (pal, level) => (bassNotes(pal, level) + bassline(pal, "bass", "bass_note", 0.25) * 0.3 * level) * on("counter");
const strings = (pal, level) => trail(melodyLine(pal, 1.6), 0, 0.8) * on("windows", "dining") * level;
// Kanye's verse melody (C#3 to D4) drawn across the bars, newest on the right.
const rap = (col, level) => contour(col, "vocals.pitch", 48, 64) * level;
// The rig in a section's palette: low end and voice in its warm end, the
// synths across it, the claps in its top colour.
const rig = (pal, level) => kick(pal(0.15), 1.2 * level) + clap(pal(1), level) + hats(0.7 * level) + synthBass(pal, level) + strings(pal, level) + sequencer(pal, 2 * level) + rap(pal(0.7), 0.85 * level);

// Intro: guitar, piano and synths, no drums. Black for the last half beat.
clip(sec(0), 7.5, backdrop(dusk, 0.25) + synthBass(dusk, 1) + strings(dusk, 1) + sequencer(dusk, 1.2), { fade: [8, 0], name: "Intro" });
clip(7.5, 8, BLACK, { blend: "replace", name: "Dark" });
// Hook one: the drums arrive with a slam; the hook's lyric fires the cameras.
clip(8, 40, backdrop(sunset, 0.2) + slam(sunset(0.5), 0, 2.5) * 0.6 + rig(sunset, 1), { name: "Hook" });
clip(8, 40, lights("lyric"), { blend: "add" });
// Verses: orchid, then magenta into sunset orange; the voice brighter.
clip(40, 68, backdrop(orchid, 0.15) + rig(orchid, 0.95) + rap(WHITE, 0.3), { name: "Verse one" });
clip(68, 100, backdrop(ember, 0.15) + rig(ember, 0.95) + rap(WHITE, 0.3), { name: "Verse one, second half" });
clip(88, 96, lights("hit", 0.6) * 0.6, { blend: "add", name: "Paparazzi" });
clip(100, 136, backdrop(sunset, 0.2) + rig(sunset, 1.05), { name: "Hook two" });
clip(100, 136, lights("lyric"), { blend: "add" });
clip(136, 172, backdrop(orchid, 0.15) + rig(orchid, 0.95) + rap(WHITE, 0.3), { name: "Verse two" });
clip(172, 196, backdrop(ember, 0.15) + rig(ember, 1) + rap(WHITE, 0.3), { name: "Verse two, second half" });
// Hook three is lighter (the drums thin out); it builds into the last hook.
clip(196, 227.5, backdrop(dusk, 0.18) + rig(dusk, 1), { name: "Hook three" });
clip(196, 227.5, lights("lyric", 1.1), { blend: "add" });
clip(220, 227.5, buildup(WHITE, "snare", 0.3, 0.8) * on("bars", "windows"), { blend: "add", name: "Build" });
clip(227.5, 228, BLACK, { blend: "replace", name: "Dark" });
// Hook four, the loudest: sunset over the whole room, the strings on the bars too.
clip(228, 260, backdrop(sunset, 0.3) + slam(WHITE * 0.5, 0, 3) + rig(sunset, 1.35) + trail(melodyLine(sunset, 1.2), 0, 0.8) * on("bars", "counter") * 0.6, { name: "Hook four" });
clip(228, 260, lights("lyric", 1.4), { blend: "add" });
// Outro: the hook without words, then drums out.
clip(260, 296, backdrop(dusk, 0.2) + rig(dusk, 0.95), { name: "Outro" });
clip(260, 296, lights("lyric"), { blend: "add" });
clip(296, END, backdrop(dusk, 0.3) + strings(dusk, 0.9) + synthBass(dusk, 0.6) + sequencer(dusk, 1) + rap(dusk(0.7), 0.8), { fade: [0, 12], name: "Drums out" });
