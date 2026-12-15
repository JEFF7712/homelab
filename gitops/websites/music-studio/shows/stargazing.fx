// timeline: 3174244996c9c22eca294e41c99b984be4e7afa3994d58e0e906bf37e88c8bd4
// concept: A trip in two halves: warm gold and magenta psychedelia, a violet haze for the break, then black at the beat switch and ice blue into a red last chorus. Every instrument has a home, the 808 slides along the counter and the room goes black for half a beat before each big arrival.
title("STARGAZING");
// A trip in two halves. Instruments first: the kick punches the counter and
// dining strip, the snare slaps the bars, hats spark on the windows, the 808
// glows and slides along the counter at its pitch, the synths and guitar draw
// their notes along the window and dining rails, the piano drops single
// stars, and Travis is a narrow band on the bars that climbs with his
// falsetto. Each section has its own two- or three-colour palette: warm
// psychedelic gold and magenta for the first half, a violet haze for the
// break, ice blue and red after the beat switch. White is kept for hits.
// The room goes black for half a beat before each big arrival: the first
// drums, the bass drop in the break, the beat switch and the last chorus.

// Palettes, two or three colour families each.
const ember = gradient("#7a1fd1", "#ff3d8b", "#ff9a3c");
const amber = gradient("#b33900", "#ff8a00", "#ffd166");
const trip = gradient("#c2187a", "#ff4fd8", "#ffc93c");
const lagoon = gradient("#007a78", "#16d1c0", "#ffd166");
const haze = gradient("#2a0b6b", "#7a2bd6", "#e05cff");
const ice = gradient("#0a2fff", "#2d9bff", "#9ff3ff");
const blood = gradient("#ff1a3c", "#ff5a1f", "#ffc2a6");

// Pitch signals span MIDI 24..96; map an instrument's own range onto a fixture.
const pitchAt = (pitch, lo, hi) => clamp(((env(pitch) * 72 + 24) - lo) / (hi - lo));

// The rig.
const kick = (col, level) => punch(col, "kick", 6) * on("counter", "dining") * level;
const snare = (col, level) => slap(col, "snare", 12) * on("bars") * level;
const hats = (level) => sparkle(WHITE, "hat", 0.06, 14) * on("windows") * level;
// The 808: a long glow on the counter that swells with the bass and sits at its pitch.
const eight = (pal, lo, hi, level) => {
  const at = pitchAt("bass.pitch", lo, hi);
  return pal(0.2 + 0.6 * at) * env("bass") * (0.35 + bell((u - at) / 0.22)) * on("counter") * 1.3 * level;
};
// Synth and guitar notes drawn at their pitch along the rails, with tails.
const synths = (pal, level) => {
  const at = pitchAt("other.pitch", 48, 84);
  return trail(pal(at) * bell((u - at) / 0.06) * (0.3 * env("other") + strength("other_note") * exp(-6 * since("other_note"))), 0, 0.82) * on("windows", "dining") * 1.4 * level;
};
const guitar = (pal, level) => {
  const at = pitchAt("guitar.pitch", 58, 96);
  return trail(pal(1 - 0.4 * at) * bell((u - at) / 0.05) * strength("guitar_note") * exp(-3 * since("guitar_note")), 0, 0.88) * on("windows") * 1.6 * level;
};
// The piano: each note a star somewhere in the room that fades slowly.
const piano = (col, level) => {
  const k = count("piano_note");
  const star = bell(dist(centre("room") + [mix(-2.5, 2.5, hash(k, 1)), mix(-0.6, 0.6, hash(k, 2)), mix(-1.8, 1.8, hash(k, 3))]) / 0.35);
  return col * star * strength("piano_note") * exp(-1.2 * since("piano_note")) * 1.5 * level;
};
// Travis on the bars, climbing with the falsetto.
const travis = (col, level) => band(col, "vocals.pitch", "vocals", 0.1) * on("bars") * level;
// A slow psychedelic swirl underneath, so the room is never empty.
const swirl = (pal, level) => pal(wave(fbm([rx * 2 + t * 0.04, ry * 2, rz * 2 - t * 0.03], 3) * 1.6 + cb / 32)) * level;

const rig = (pal, level) => kick(pal(0.1), level) + snare(pal(1), level) + hats(0.7 * level) + eight(pal, 26, 44, level) + synths(pal, level) + guitar(pal, level) + travis(pal(0.65), level);

// S1: the synth alone.
clip(sec(0), 8, swirl(ember, 0.18) + synths(ember, 1), { fade: [6, 0], name: "Intro" });
// S2: the beat creeps in; black for half a beat before the drums and bass land.
clip(8, 15.5, swirl(ember, 0.2) + synths(ember, 1) + hats(0.5), { name: "Creeping in" });
clip(15.5, 16, BLACK, { blend: "replace", name: "Dark" });
clip(16, 40, swirl(ember, 0.22) + slam(ember(0.6), 0, 2) * 0.5 + rig(ember, 0.9), { name: "Drums in" });
// S3-S6: the first half, a new warm palette for each section.
clip(40, 80, swirl(amber, 0.18) + rig(amber, 0.95), { name: "Verse: amber" });
clip(80, 144, swirl(trip, 0.16) + rig(trip, 0.9) + piano(WHITE, 0.6), { name: "Chorus: magenta trip" });
clip(144, 192, swirl(lagoon, 0.18) + rig(lagoon, 0.95), { name: "Verse: lagoon" });
clip(192, 288, swirl(trip, 0.16) + rig(trip, 0.9) + ripple(trip, "snare", centre("bars"), 4, 0.3) * 0.4, { name: "Chorus: ripples" });
// S7: the break. The drums fall away into a violet haze; piano stars, the falsetto high.
clip(288, 328, aurora(haze, 0.08, 0.6) * 0.45 + swirl(haze, 0.15) + synths(haze, 0.9) + guitar(haze, 1) + piano(hex("#ffd6ff"), 1) + travis(haze(0.8), 1.1) + kick(haze(0.1), 0.6) + hats(0.4), { name: "Break: haze" });
// Surge into the bass drop: a build, black, then the 808 hits.
clip(328, 335.5, aurora(haze, 0.12, 0.6) * 0.45 + synths(haze, 1) + travis(haze(0.8), 1.1) + gather(hex("#e05cff"), centre("bars"), 3) * 0.8, { name: "Surge" });
clip(328, 335.5, buildup(WHITE, "beat", 0.2, 0.6) * on("bars"), { blend: "add" });
clip(335.5, 336, BLACK, { blend: "replace", name: "Dark" });
// S8: the 808 under the falsetto, a slow tide across the room.
clip(336, 392, swirl(haze, 0.15) + slam(haze(0.7), 0.2, 2) * 0.5 + eight(haze, 24, 44, 1.1) + synths(haze, 1) + guitar(haze, 1) + piano(hex("#ffd6ff"), 1) + travis(haze(0.8), 1.1) + sweep(haze, ACROSS, 16, 0.3) * 0.3 * env("bass"), { name: "Break: 808 tide" });
// S9: the beat switch. The voice drops out, the new beat's bass creeps in
// under a cold blue room; black for half a beat, then the drums slam.
clip(392, 399.5, ice(0.2) * 0.15 + eight(ice, 24, 40, 1) + synths(ice, 0.8) + wipe(ice(0.5), ACROSS) * 0.3, { name: "The switch" });
clip(399.5, 400, BLACK, { blend: "replace", name: "Dark" });
clip(400, 456, swirl(ice, 0.2) + slam(WHITE * 0.6, 0, 3) + rig(ice, 1) + cascade(ice(1), "snare", 0.02) * 0.6, { name: "New beat: ice" });
// S10: the second verse, ice with red snares.
clip(456, 552, swirl(ice, 0.15) + rig(ice, 0.9) + snare(blood(0.2), 0.8) + lighthouse(ice(0.8), centre("room"), 16, 0.05) * 0.35, { name: "Verse: ice and red" });
// Build into the last chorus, black, then the peak in red.
clip(552, 559.5, swirl(ice, 0.18) + rig(ice, 1), { name: "Build" });
clip(552, 559.5, buildup(WHITE, "snare", 0.3, 0.8) * on("bars", "windows"), { blend: "add" });
clip(559.5, 560, BLACK, { blend: "replace", name: "Dark" });
clip(560, 648, swirl(blood, 0.35) + slam(WHITE * 0.6, 0, 2.5) + rig(blood, 1.4) + burst(blood, centre("bars"), 5, 2) * exp(-2 * since("bar")) * 0.4 + piano(WHITE, 0.8), { name: "Last chorus: red" });
// S12: the last bars, back into the haze.
clip(648, END, swirl(haze, 0.2) + rig(haze, 0.8) + aurora(haze, 0.08, 0.6) * 0.3, { fade: [0, 10], name: "Out" });
