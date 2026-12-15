// timeline: aa54a8b58400dbeb6c218a09ccfc713f377221cdc07a07e94f697dcbf9a8af43
// concept: A party with a palette per section: gold, orchid, ice-blue leads and fire drops. Every drop is set up the same way: the claps climb, the room goes black for half a beat, then the kick slams in and pumps the whole room.
title("We Found Love");
// A party record, so the whole room dances. Instruments first: the
// four-on-the-floor kick pumps the entire room in the drops, the claps strobe
// the bars through the builds, hats sparkle the windows, the synth lead runs
// along the window and dining rails, the bass rolls along the counter and
// Rihanna's voice is a band on the bars. Each section has its own two- or
// three-colour palette, so a new section reads as new; white is kept for
// claps, hats and the drops' hits. Every drop is set up the same way: the
// claps climb, the room goes black for the last half beat, then it slams.

const gold = gradient("#ff6a00", "#ffb000", "#ffe066");
const orchid = gradient("#5b0fb0", "#c026d3", "#ff4fb8");
const ice = gradient("#0038ff", "#0091ff", "#00e5ff");
const blaze = cyclic("#ff1a2d", "#ff6a00", "#ffc400");
const night = gradient("#1a0b6b", "#3a2bd6", "#ff1a4a");
const neon = cyclic("#ff1a6e", "#c026d3", "#ffc400");
const red = hex("#ff1a2d");
const pink = hex("#ff4fb8");

// The rig, coloured by the section's palette.
const pump = (pal, level) => punch(pal(fract(floor(bar) * 0.37) * 0.8 + 0.2 * rx), "kick", 6, 4) * level;
const claps = (level) => slap(WHITE, "snare", 18) * on("bars") * level;
const hats = (level) => sparkle(WHITE, "hat", 0.08, 16) * on("windows") * level;
const lead = (pal, level) => trail(riff(pal, "other", 0.08), -0.6, 0.85) * on("windows", "dining") * 1.6 * level;
const bass = (pal, level) => bassline(pal, "bass", "bass", 0.25) * on("counter") * level;
const rihanna = (col, level) => band(col, "vocals.pitch", "vocals", 0.1) * on("bars") * level;
// A colour bed that moves through the section's palette, so the room is never grey.
const bed = (pal, level) => pal(wave(bar / 16 + 0.25 * rx + 0.15 * rz)) * level;
// Builds: light climbs the bars faster and faster.
const climb = (pal, level) => pal(fract(bar / 8)) * bell((u - fract(cb * mix(0.5, 2, cp))) / 0.08) * on("bars") * cp * level;
// The set-up for a drop: claps on every other hit, then every hit, rising.
const setup = (level) => buildup(WHITE, "beat", 0.3, 0.8) * on("bars", "windows") * level;

// S1: piano and synth, the voice alone.
clip(sec(0), 48, bed(gold, 0.18) + lead(gold, 0.8) + rihanna(red, 1), { fade: [8, 0], name: "Yellow diamonds" });
// S2-S3: the claps arrive and the hook widens.
clip(48, 80, bed(orchid, 0.2) + claps(0.9) + hats(0.8) + lead(orchid, 0.8) + rihanna(pink, 1), { name: "Claps" });
clip(80, 112, bed(orchid, 0.25) + claps(1) + hats(0.9) + lead(orchid, 1) + rihanna(pink, 1) + climb(orchid, 0.8), { name: "Hook" });
// S4: the synth lead alone; build into the first drop.
clip(112, 140, bed(ice, 0.22) + lead(ice, 1.2) + hats(1) + climb(ice, 1), { name: "Lead" });
clip(132, 139.5, setup(1), { blend: "add" });
clip(139.5, 140, BLACK, { blend: "replace", name: "Dark" });
// S5: drop one.
clip(140, 176, bed(blaze, 0.3) + slam(WHITE * 0.5, 0, 4) + pump(blaze, 1.4) + bass(blaze, 1.2) + lead(blaze, 1.1) + hats(0.8), { name: "Drop one" });
// S6-S8: verses over the beat, then the hook with drums.
clip(176, 208, bed(night, 0.2) + pump(night, 0.9) + bass(night, 1) + lead(night, 0.7) + hats(0.6) + rihanna(red, 1), { name: "Verse" });
clip(208, 236, bed(orchid, 0.22) + pump(orchid, 1) + bass(orchid, 1) + lead(orchid, 0.8) + hats(0.6) + rihanna(pink, 1), { name: "Verse two" });
clip(236, 272, bed(neon, 0.28) + pump(neon, 1.1) + bass(neon, 1) + lead(neon, 1) + hats(0.7) + claps(0.5) + rihanna(WHITE, 0.9), { name: "We found love" });
// S9: the breakdown, the voice and a slow pulse.
clip(272, 316, bed(night, 0.14) + lead(night, 0.8) + rihanna(pink, 1), { name: "Breakdown" });
// S10: the claps again, building to the second lead.
clip(316, 352, bed(orchid, 0.2) + claps(1.1) + hats(0.9) + lead(orchid, 0.9) + rihanna(pink, 1) + climb(orchid, 1), { name: "Claps again" });
clip(344, 351.5, setup(1), { blend: "add" });
clip(351.5, 352, BLACK, { blend: "replace", name: "Dark" });
// S11: the lead again, building to drop two.
clip(352, 380, bed(ice, 0.25) + slam(ice(0.6), 0.3, 3) * 0.4 + lead(ice, 1.3) + hats(1.2) + climb(ice, 1.2), { name: "Lead again" });
clip(372, 379.5, setup(1.1), { blend: "add" });
clip(379.5, 380, BLACK, { blend: "replace", name: "Dark" });
// S12: drop two.
clip(380, 412, bed(blaze, 0.32) + slam(WHITE * 0.5, 0, 4) + pump(blaze, 1.5) + bass(blaze, 1.3) + lead(blaze, 1.3) + hats(1), { name: "Drop two" });
clip(411.5, 412, BLACK, { blend: "replace", name: "Dark" });
// S13: the peak, the whole room in the last chorus.
clip(412, 448, bed(neon, 0.38) + slam(WHITE * 0.6, 0, 3) + pump(neon, 1.7) + bass(neon, 1.3) + lead(neon, 1.4) + hats(1) + claps(0.4) + rihanna(WHITE, 1), { name: "Last chorus" });
clip(448, END, bed(night, 0.15) + rihanna(red, 0.8), { fade: [0, 8], name: "Out" });
