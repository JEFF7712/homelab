// timeline: 3174244996c9c22eca294e41c99b984be4e7afa3994d58e0e906bf37e88c8bd4
// concept: A trip in two halves: the ASTROWORLD cover's gold head and blue sky with sweeps through the whole room, a deep blue haze for the break, then black at the beat switch and red to the end. The 808 slides along the counter, the bars flash on the backbeat, Travis's melody is drawn across the bars, and the room goes black for half a beat before each big arrival.
title("STARGAZING");
// A trip in two halves. Instruments first: the kick punches the counter and
// dining strip, the snare slaps the bars, hats spark on the windows, the 808
// glows and slides along the counter at its pitch, the synths and guitar draw
// their notes along the window and dining rails, the piano drops single
// stars, and Travis is a narrow band on the bars that climbs with his
// falsetto. The first half takes the ASTROWORLD cover's two colours, the
// golden head and the blue sky, a section at a time; the break sinks into a
// deep blue haze; after the beat switch the room turns red and stays red,
// brightest in the last chorus. White is kept for hits.
// The room goes black for half a beat before each big arrival: the first
// drums, the bass drop in the break, the beat switch and the last chorus.

// Palettes: the cover's gold and blue (the song document's shades), then red.
const ember = gradient("#05527b", "#209be1", "#bc8713");
const amber = gradient("#64470d", "#bc8713", "#fbbf4e");
const trip = gradient("#05527b", "#209be1", "#bc8713", "#fbbf4e");
const lagoon = gradient("#05527b", "#209be1", "#96d3fe");
const haze = gradient("#021a45", "#05527b", "#209be1");
const crimson = gradient("#7a000e", "#e0102a", "#ff6a50");
const blaze = gradient("#c4001c", "#ff3b3b", "#ffc9c0");

// Pitch signals span MIDI 24..96; map an instrument's own range onto a fixture.
const pitchAt = (pitch, lo, hi) => clamp(((env(pitch) * 72 + 24) - lo) / (hi - lo));

// The rig.
const kick = (col, level) => punch(col, "kick", 6) * on("counter", "dining") * level;
// The snare and clap land on beats 3 and 7 of every eight-beat bar, so the
// bars follow the beat grid: the band-split snare detector fires all over the
// bar in this song (65 hits on 13 positions in one verse).
// Seconds since the last backbeat (a bar is about 3.2 s).
const back = () => fract(bph * 2 - 0.5) * 1.6;
const snare = (col, level) => {
  const a = back();
  const sweep = bell((1 - u - a * 8) / 0.35);
  return (col + WHITE * 0.5 * sweep) * exp(-12 * a) * (0.4 + 0.6 * sweep) * on("bars") * level;
};
// The backbeat fires the bars one after another, left to right.
const snareRun = (col, level) => {
  const a = back() - ((centre("bars").x - x) / 0.26 + 3.5) * 0.02;
  return col * (a < 0 ? 0 : exp(-8 * a)) * on("bars") * level;
};
// A ring spreading from the bars on each backbeat.
const snareRing = (pal, level) => {
  const a = back();
  return pal(clamp(a)) * bell((dist(centre("bars")) - a * 4) / 0.3) * exp(-0.8 * a) * level;
};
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
// Travis on the bars: his last second and a half of melody drawn across
// them, newest on the right, stretched over his range in the section.
const travis = (col, level, lo = 50, hi = 74) => contour(col, "vocals.pitch", lo, hi) * level;
// A slow psychedelic swirl underneath, so the room is never empty.
const swirl = (pal, level) => pal(wave(fbm([rx * 2 + t * 0.04, ry * 2, rz * 2 - t * 0.03], 3) * 1.6 + cb / 32)) * level;

const rig = (pal, level, lo = 50, hi = 74) => kick(pal(0.1), level) + snare(pal(1), level) + hats(0.7 * level) + eight(pal, 26, 44, level) + synths(pal, level) + guitar(pal, level) + travis(pal(0.65), level, lo, hi);

// S1: the synth alone.
clip(sec(0), 8, swirl(ember, 0.18) + synths(ember, 1), { fade: [6, 0], name: "Intro" });
// S2: the beat creeps in; black for half a beat before the drums and bass land.
clip(8, 15.5, swirl(ember, 0.2) + synths(ember, 1) + hats(0.5), { name: "Creeping in" });
clip(15.5, 16, BLACK, { blend: "replace", name: "Dark" });
clip(16, 40, swirl(ember, 0.22) + slam(ember(0.6), 0, 2) * 0.5 + rig(ember, 0.9), { name: "Drums in" });
// S3-S6: the first half, a new warm palette for each section.
clip(40, 80, swirl(amber, 0.18) + rig(amber, 0.95, 51, 67), { name: "Verse: amber" });
clip(80, 144, swirl(trip, 0.16) + rig(trip, 0.9) + piano(WHITE, 0.6), { name: "Chorus: gold and blue" });
clip(144, 192, swirl(lagoon, 0.18) + rig(lagoon, 0.95, 53, 64), { name: "Verse: lagoon" });
clip(192, 288, swirl(trip, 0.16) + rig(trip, 0.9) + snareRing(trip, 0.4), { name: "Chorus: ripples" });
// S7: the break. The drums fall away into a deep blue haze; piano stars, the falsetto high.
clip(288, 328, aurora(haze, 0.08, 0.6) * 0.45 + swirl(haze, 0.15) + lighthouse(haze(1), centre("room"), 32, 0.07) * 0.3 + synths(haze, 0.9) + guitar(haze, 1) + piano(hex("#cfe8ff"), 1) + travis(haze(0.8), 1.1, 53, 76) + kick(haze(0.1), 0.6) + hats(0.4), { name: "Break: haze" });
// Surge into the bass drop: a build, black, then the 808 hits.
clip(328, 335.5, aurora(haze, 0.12, 0.6) * 0.45 + synths(haze, 1) + travis(haze(0.8), 1.1, 53, 76) + gather(hex("#96d3fe"), centre("bars"), 3) * 0.8, { name: "Surge" });
clip(328, 335.5, buildup(WHITE, "beat", 0.2, 0.6) * on("bars"), { blend: "add" });
clip(335.5, 336, BLACK, { blend: "replace", name: "Dark" });
// S8: the 808 under the falsetto, a slow tide across the room.
clip(336, 392, swirl(haze, 0.15) + slam(haze(0.7), 0.2, 2) * 0.5 + eight(haze, 24, 44, 1.1) + synths(haze, 1) + guitar(haze, 1) + piano(hex("#cfe8ff"), 1) + travis(haze(0.8), 1.1, 57, 77) + sweep(haze, ACROSS, 16, 0.3) * 0.3 * env("bass"), { name: "Break: 808 tide" });
// S9: the beat switch. The voice drops out, the new beat's bass creeps in
// under the break's deep blue; black for half a beat, then the drums slam
// and the room turns red with the drop.
clip(392, 399.5, haze(0.2) * 0.15 + eight(haze, 24, 40, 1) + synths(haze, 0.8) + wipe(haze(0.5), ACROSS) * 0.3, { name: "The switch" });
clip(399.5, 400, BLACK, { blend: "replace", name: "Dark" });
clip(400, 456, swirl(crimson, 0.2) + slam(WHITE * 0.6, 0, 3) + rig(crimson, 1, 51, 58) + snareRun(crimson(1), 0.6), { name: "New beat: crimson" });
// S10: the second verse, crimson with red snares.
clip(456, 552, swirl(crimson, 0.15) + rig(crimson, 0.9, 51, 58) + snare(blaze(0.2), 0.8) + lighthouse(crimson(0.8), centre("room"), 16, 0.05) * 0.35, { name: "Verse: red" });
// Build into the last chorus, black, then the peak in red.
clip(552, 559.5, swirl(crimson, 0.18) + rig(crimson, 1, 51, 58), { name: "Build" });
clip(552, 559.5, buildup(WHITE, "beat", 0.3, 0.8) * on("bars", "windows"), { blend: "add" });
clip(559.5, 560, BLACK, { blend: "replace", name: "Dark" });
clip(560, 648, swirl(blaze, 0.35) + slam(WHITE * 0.6, 0, 2.5) + rig(blaze, 1.4, 52, 60) + burst(blaze, centre("bars"), 5, 2) * exp(-2 * since("bar")) * 0.4 + piano(WHITE, 0.8), { name: "Last chorus: blaze" });
// S12: the last bars, red fading out.
clip(648, END, swirl(crimson, 0.2) + rig(crimson, 0.8, 53, 72) + aurora(crimson, 0.08, 0.6) * 0.3, { fade: [0, 10], name: "Out" });

// Sweeps through the whole room, kept for arrivals: each a single band
// passing through every fixture over one bar.
clip(80, 88, pass(trip(0.9), ACROSS, 0.15), { blend: "add", name: "Sweep: chorus" });
clip(192, 200, pass(trip(1), DEPTH, 0.15), { blend: "add", name: "Sweep: chorus two" });
clip(336, 344, burst(haze, centre("counter"), 3, 1.2) * 0.8, { blend: "add", name: "Bass drop burst" });
clip(400, 408, pass(crimson(1), UP, 0.12) * 1.2, { blend: "add", name: "Sweep: new beat" });
clip(456, 464, pass(crimson(0.9), DEPTH, 0.15), { blend: "add", name: "Sweep: verse" });
clip(560, 568, pass(blaze(1), ACROSS, 0.15) * 1.2, { blend: "add", name: "Sweep: last chorus" });
clip(616, 624, pass(blaze(0.8), DEPTH, 0.15), { blend: "add", name: "Sweep: last chorus, half" });
