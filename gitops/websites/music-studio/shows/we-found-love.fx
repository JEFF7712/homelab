// timeline: aa54a8b58400dbeb6c218a09ccfc713f377221cdc07a07e94f697dcbf9a8af43
// concept: A party: the four-on-the-floor kick pumps the whole room in the drops, claps strobe the bars through the builds, the synth lead runs rainbow along the window wall and Rihanna is a red band on the bars.
title("We Found Love");
// A party record, so the whole room dances. Instruments first: the
// four-on-the-floor kick pumps the entire room in the drops, the claps strobe
// the bars through the builds, 16th hats sparkle the windows, the synth lead
// runs rainbow along the window and dining rails, the bass rolls along the
// counter and Rihanna's voice is a red band on the bars. Colour is saturated
// everywhere and the hue jumps every bar in the drops; builds tighten with
// rising light and faster strobes; the breakdown drops to the voice and synth.

const rave = cyclic("#ff1744", "#ff9100", "#ffea00", "#00e676", "#00b0ff", "#d500f9");
const red = hex("#ff1a2d");
const hot = hex("#ff2d95");

// The rig.
const pump = (level) => punch(rave(floor(bar) * 0.17 + 0.3 * rx), "kick", 6, 4) * level;
const claps = (level) => slap(WHITE, "snare", 18) * on("bars") * level;
const hats = (level) => sparkle(WHITE, "hat", 0.08, 16) * on("windows") * level;
const lead = (level) => trail(riff(rave, "other", 0.08), -0.6, 0.85) * on("windows", "dining") * 1.6 * level;
const bass = (level) => bassline(rave, "bass", "bass", 0.25) * on("counter") * level;
const rihanna = (col, level) => band(col, "vocals.pitch", "vocals", 0.1) * on("bars") * level;
// A dim colour bed that turns with the bars, so the room is never grey.
const bed = (level) => rave(bar / 16 + 0.25 * rx + 0.15 * rz) * level;
// Builds: light climbs the bars faster and faster.
const climb = (level) => rave(bar / 8) * bell((u - fract(cb * mix(0.5, 2, cp))) / 0.08) * on("bars") * cp * level;

clip(sec(0), 48, bed(0.15) + lead(0.8) + rihanna(red, 1), { fade: [8, 0], name: "Yellow diamonds" });
clip(48, 112, bed(0.2) + claps(1) + hats(0.8) + lead(0.8) + rihanna(red, 1) + climb(0.8), { name: "Build: claps" });
clip(112, 144, bed(0.25) + lead(1.2) + hats(1.2) + pump(0.6) + climb(1), { name: "Lead" });
clip(144, 176, bed(0.3) + pump(1.4) + bass(1.2) + lead(1.2) + hats(0.8), { name: "Drop one" });
clip(176, 272, bed(0.25) + pump(1.1) + bass(1) + lead(0.9) + hats(0.7) + claps(0.6) + rihanna(red, 1), { name: "We found love" });
clip(272, 320, bed(0.12) + lead(0.9) + rihanna(hot, 1), { name: "Breakdown" });
clip(320, 352, bed(0.2) + claps(1.1) + hats(0.9) + lead(0.9) + rihanna(red, 1) + climb(1), { name: "Build: claps again" });
clip(352, 384, bed(0.25) + lead(1.3) + hats(1.3) + pump(0.7) + climb(1.2), { name: "Lead again" });
clip(384, 416, bed(0.35) + pump(1.6) + bass(1.3) + lead(1.4) + hats(1), { name: "Drop two" });
clip(416, 448, bed(0.35) + pump(1.5) + bass(1.2) + lead(1.3) + hats(0.9) + claps(0.35) + rihanna(WHITE, 1), { name: "Last chorus" });
clip(448, END, bed(0.15) + rihanna(red, 0.8), { fade: [0, 8], name: "Out" });
