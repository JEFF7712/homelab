// timeline: aa54a8b58400dbeb6c218a09ccfc713f377221cdc07a07e94f697dcbf9a8af43
// concept: A strobe-lit club in the cover's black, white and red: the kick pumps the whole room on the beat grid, every drop drains to black and then flashes white on each kick, claps strobe the windows in blocks, the lead runs as red blocks along the counter, and Rihanna's melody is drawn in white across the bars.
title("We Found Love");
// A strobe-lit club in black, white and red. The Talk That Talk cover is a
// black-and-white portrait with red lips, so the show has no other colours:
// white light, red accents, a lot of black. The kick pumps the whole room
// white in the drops, alternating with red bar by bar; the claps strobe the
// windows and dining strip in blocks through the builds; the synth lead runs
// as red blocks along the counter; the bass is a deep red swell on the floor;
// Rihanna's melody is drawn in white across the bars. Every drop is set up
// the same way: the room drains toward black while the claps climb, it goes
// fully black for half a beat, then the first bars of the drop flash the
// whole room white on every kick.

const red = hex("#ff1a2d");
const lips = gradient("#5a0008", "#d0001c", "#ff4a50");
const warm = hex("#fff1e0");

// The rig.
// The kick is four on the floor wherever the drums play, so it follows the
// beat grid (the kick detector misses the first kicks after each drop).
// Seconds since the beat at 128 BPM.
const kicked = () => ph * 0.469;
// The kick: the whole room punches from the middle of each fixture, white or red by bar.
const pump = (level) => {
  const a = kicked();
  const ring = bell((abs(2 * u - 1) - a * 4) / 0.25);
  return (fract(floor(bar) * 0.5) < 0.25 ? warm : red) * exp(-6 * a) * (0.55 + 0.45 * ring) * level;
};
// The first bars of a drop: every kick flashes the whole room white.
const strobe = (beats) => WHITE * exp(-9 * kicked()) * step(cb, beats);
// Claps on every beat (on the grid too): a random half of the windows and
// dining strip strobes white each beat.
const claps = (level) => WHITE * exp(-14 * kicked()) * step(0.5, hash(f, floor(i / 12), floor(beat))) * on("windows", "dining") * level;
const hats = (level) => sparkle(warm, "hat", 0.08, 16) * on("counter") * level;
// The synth lead as red blocks stepping along the counter and windows.
const lead = (level) => chase(lips, 5, "other") * exp(-4 * since("other")) * strength("other") * on("counter", "windows") * 1.4 * level;
// The bass: a deep red swell on the floor.
const bass = (level) => lips(0.2 + 0.6 * env("bass")) * env("bass") * on("counter", "dining") * level;
const rihanna = (col, level, lo = 62, hi = 80) => contour(col, "vocals.pitch", lo, hi) * level;
// A dark red room tone.
const bed = (level) => lips(0.1 + 0.2 * wave(bar / 16 + 0.3 * rx)) * level;
// Builds: white light climbs the bars faster and faster, the room drains.
const climb = (level) => WHITE * bell((u - fract(cb * mix(0.5, 2, cp))) / 0.08) * on("bars") * cp * level;
const drain = () => 1 - 0.8 * cp;
const setup = (level) => buildup(WHITE, "beat", 0.3, 0.9) * on("windows", "dining", "bars") * level;

// S1: piano and synth, Rihanna alone in white.
clip(sec(0), 48, bed(0.25) + rihanna(WHITE, 1, 61, 78), { fade: [8, 0], name: "Yellow diamonds" });
// S2-S3: the claps arrive and the hook widens.
clip(48, 80, bed(0.3) + claps(0.9) + hats(0.8) + rihanna(WHITE, 1) + lead(0.5), { name: "Claps" });
clip(80, 112, bed(0.3) + claps(1) + hats(0.9) + rihanna(WHITE, 1) + lead(0.7) + climb(0.8), { name: "Hook" });
// S4: the synth lead alone; the room drains into the first drop.
clip(112, 144, (bed(0.3) + lead(1.2) + hats(1)) * drain() + climb(1), { name: "Lead" });
clip(136, 143.5, setup(1), { blend: "add" });
clip(143.5, 144, BLACK, { blend: "replace", name: "Dark" });
// S5: drop one, where the bass comes in (beat 144, 1:07.6; the section
// boundary detected at beat 140 is four beats early).
clip(144, 176, bed(0.3) + strobe(8) + burst(lips, centre("bars"), 5, 1.2) + pump(1.4) + bass(1.2) + lead(1.1) + hats(0.8), { name: "Drop one" });
// S6-S8: verses over the beat, then the hook with drums.
clip(176, 208, bed(0.25) + pump(0.5) + bass(0.9) + lead(0.6) + hats(0.6) + rihanna(red, 1), { name: "Verse" });
clip(208, 236, bed(0.25) + pump(0.6) + bass(0.9) + lead(0.7) + hats(0.6) + rihanna(WHITE, 1), { name: "Verse two" });
clip(236, 272, bed(0.3) + pump(0.8) + bass(1) + lead(0.9) + hats(0.7) + claps(0.5) + rihanna(WHITE, 1), { name: "We found love" });
// S9: the breakdown: black, a red glow and the voice.
clip(272, 316, bed(0.15) + lead(0.5) + rihanna(red, 1), { name: "Breakdown" });
// S10: the claps again, draining into the second lead.
clip(316, 352, (bed(0.3) + claps(1.1) + hats(0.9) + rihanna(WHITE, 1)) * drain() + climb(1), { name: "Claps again" });
clip(344, 351.5, setup(1), { blend: "add" });
clip(351.5, 352, BLACK, { blend: "replace", name: "Dark" });
// S11: the lead again, draining into drop two.
clip(352, 384, (bed(0.3) + slam(red, 0.2, 3) * 0.5 + lead(1.3) + hats(1.2)) * drain() + climb(1.2), { name: "Lead again" });
clip(376, 383.5, setup(1.1), { blend: "add" });
clip(383.5, 384, BLACK, { blend: "replace", name: "Dark" });
// S12: drop two, where the bass comes in (beat 384, 3:00.1).
clip(384, 411.5, bed(0.3) + strobe(8) + burst(lips, centre("bars"), 5, 1.2) + pump(1.5) + bass(1.3) + lead(1.3) + hats(1), { name: "Drop two" });
clip(411.5, 412, BLACK, { blend: "replace", name: "Dark" });
// S13: the peak: white strobes for two bars, then the whole room in the last chorus.
clip(412, 448, bed(0.4) + strobe(16) + burst(lips, centre("bars"), 5, 1) + pump(1.7) + bass(1.3) + lead(1.4) + hats(1) + claps(0.4) + rihanna(WHITE, 1), { name: "Last chorus" });
clip(412, 420, pass(WHITE, ACROSS, 0.15), { blend: "add", name: "Sweep" });
clip(448, END, bed(0.2) + rihanna(red, 0.8), { fade: [0, 8], name: "Out" });
