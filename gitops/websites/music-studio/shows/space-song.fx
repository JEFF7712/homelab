// timeline: e6f70e39e3a39e6b53f3297926291b1712cefe7d92803639338b81fbaf638273
// concept: Fall back into place: in the cover's cherry velvet everything in the room falls; organ notes drop down the bars as beads, Victoria is a far-off line on the dining rail, and on each 'Fall back into place' a plane of light falls from the ceiling rails through the bars to the counter, white at the peak.
title("Space Song");
// Fall back into place. Depression Cherry is one colour, a red velvet, so the
// whole show is that velvet's shades plus white for hits. Everything in the
// room falls: the velvet grain drifts down, the organ's bubbling notes drop
// down the couch bars as beads (pitch picks the bar) and pool at the bottom,
// where the kick glows. Victoria is far away on the dining rail across the
// room, a thin line drawn at her pitch; the slide guitar glides on the
// windows with long smoky tails; the bass is the velvet along the counter and
// each snare is one flash of light from an empty seat on it. On every "Fall
// back into place" a plane of light falls through the whole room from the
// ceiling rails to the counter: thin in the first hook, landing with the
// drums in the second, white and room-filling at the peak, slow and wide as
// the song lets go.

// The cover's shades (song document): deep #8f141f, main #e85f5e, bright #ffb5af.
const velvet = gradient("#2a0408", "#8f141f", "#c43a3f");
const cherry = gradient("#8f141f", "#c43a3f", "#e85f5e");
const blush = gradient("#c43a3f", "#e85f5e", "#ffb5af");
const dusk = gradient("#3a050b", "#8f141f", "#c43a3f");
const pale = gradient("#e85f5e", "#ffb5af", "#ffffff");

const pitchAt = (pitch, lo, hi) => clamp(((env(pitch) * 72 + 24) - lo) / (hi - lo));
// Couch bar slot 0..7 across the bars.
const slot = () => (centre("bars").x - x) / 0.26 + 3.5;

// The cover's felt: a dim grain that drifts slowly downward and breathes with the organ.
const felt = (pal, level) => pal(fbm([rx * 3, ry * 2.5 + t * 0.07, rz * 3 + t * 0.01], 3)) * (0.7 + 0.3 * env("other")) * level;

// The organ: each note drops a bead from the top of the bar its pitch picks.
// speed is pixels a frame; slow beads with long tails in the verses, quick
// short ones in the choruses.
const beads = (pal, level, speed = 0.7, keep = 0.975, lo = 60, hi = 90) => {
  const at = pitchAt("other.pitch", lo, hi);
  const seed = pal(0.3 + 0.7 * at) * bell((slot() - at * 7) / 0.6) * bell((u - 0.95) / 0.04) * strength("other_note") * exp(-25 * since("other_note"));
  return trail(seed * 1.8, speed, keep) * on("bars") * level;
};
// In the hooks the bass leaves and the beads melt into a haze as they fall.
const melt = (pal, level, lo = 60, hi = 90) => {
  const at = pitchAt("other.pitch", lo, hi);
  const seed = pal(0.3 + 0.7 * at) * bell((slot() - at * 7) / 0.6) * bell((u - 0.93) / 0.08) * strength("other_note") * exp(-8 * since("other_note"));
  return smoke(trail(seed * 1.6, 0.4, 0.985), 0.97, 0.8) * on("bars") * level;
};
// The kick: the pool at the foot of the bars where the beads land, and a breath on the counter.
const pool = (col, level) => col * strength("kick_groove") * exp(-5 * since("kick_groove")) * (bell(u / 0.2) * on("bars") + 0.3 * on("counter")) * level;
// The bass: velvet grain sliding along the counter, swelling with the bass.
const bassv = (pal, level) => {
  const g = fbm([u * 7 - t * 0.12, t * 0.15, 0], 3);
  return pal(g) * smoothstep(0.4, 0.75, g) * env("bass") * 0.55 * on("counter") * level;
};
// The snare: one flash of light from an empty seat somewhere on the counter.
const seat = (col, level) => {
  const a = since("snare_groove");
  const at = hash(count("snare_groove"), 5);
  return (col + WHITE * 0.5 * exp(-20 * a)) * bell((u - at) / 0.03) * strength("snare_groove") * exp(-6 * a) * on("counter") * 1.5 * level;
};
// Victoria on the far dining rail: a thin line at her pitch that leaves its shape behind.
const victoria = (col, level, lo = 52, hi = 70) => {
  const at = 0.1 + 0.8 * pitchAt("vocals.pitch", lo, hi);
  return trail(col * env("vocals") * bell((u - at) / 0.035), 0, 0.94) * on("dining") * 1.3 * level;
};
// The slide guitar on the windows: a glide at its pitch with long smoky tails.
const slide = (pal, level, lo = 64, hi = 96) => {
  const at = pitchAt("guitar.pitch", lo, hi);
  return smoke(pal(0.4 + 0.6 * at) * bell((u - at) / 0.04) * env("guitar") * (0.5 + strength("guitar_note") * exp(-4 * since("guitar_note"))), 0.97, 0.6) * on("windows") * 1.4 * level;
};
// The piano (last choruses): single stars on the far rails that fade slowly.
const stars = (col, level) => trail(col * bell((u - hash(count("piano_note"), 9)) / 0.012) * strength("piano_note") * exp(-2 * since("piano_note")), 0, 0.97) * on("dining", "windows") * 1.6 * level;

const rig = (pal, level, speed = 0.7, keep = 0.975) => beads(pal, level, speed, keep) + pool(pal(0.6), level) + bassv(pal, min(level, 1)) + seat(pal(1), level);

// The motif: a plane of light falling from the ceiling rails to the counter.
const fall = (col, w = 0.06) => {
  const h = 1.15 - cp * 1.35;
  return col * (bell((ry - h) / w) + 0.6 * bell((ry - h) / (w * 0.35)));
};
// Landing: the light settles into place at the foot of the bars and on the counter.
const land = (col) => col * exp(-1.5 * ct) * (bell(u / 0.3) * on("bars") + on("counter") * 0.35);

// S1: the organ alone out of the dark, the drums creeping in; the surge gathers on the bars.
clip(sec(0), 32, felt(velvet, 0.22) + beads(cherry, 0.8) + pool(cherry(0.4), 0.5), { fade: [8, 0], name: "Intro: beads" });
clip(32, 39.5, felt(velvet, 0.25) + beads(cherry, 0.9) + pool(cherry(0.5), 0.7) + gather(cherry(0.8), centre("bars"), 3) * 0.6, { name: "Surge" });
clip(39.5, 40, BLACK, { blend: "replace", name: "Dark" });
// S2: bass and slide guitar arrive; the rig in cherry.
clip(40, 104, felt(velvet, 0.25) + rig(cherry, 1) + slide(blush, 1), { name: "Intro: slide" });
clip(40, 48, burst(blush, centre("bars"), 3, 1) * 1.4, { blend: "add", name: "Arrival burst" });
// S3-S5: verses, the voice on the far rail; held lower.
clip(104, 128, felt(velvet, 0.22) + rig(cherry, 0.8, 0.45, 0.985) + victoria(blush(0.8), 1) + slide(cherry, 0.6), { name: "Verse 1" });
clip(128, 192, felt(dusk, 0.22) + rig(cherry, 0.85, 0.45, 0.985) + victoria(blush(0.8), 1), { name: "Verse 2" });
// The lyric: "from an empty seat, a flash of light".
clip(137.4, 141, (WHITE * 0.7 + blush(1) * 0.3) * bell(u / 0.25) * on("counter") * exp(-2.5 * ct), { blend: "add", name: "Flash of light" });
// S6: chorus in blush, the slide back.
clip(192, 240, felt(velvet, 0.25) + rig(blush, 0.95, 1.1, 0.96) + victoria(pale(0.3), 1) + slide(blush, 0.9), { name: "Chorus 1" });
// S7: the hook. Bass out, the room turns to haze; the voice carries it.
clip(240, 295.5, felt(cherry, 0.3) + melt(blush, 0.9) + pool(dusk(1), 0.5) + seat(blush(0.6), 0.5) + victoria(pale(0.2), 1.2), { name: "Hook 1: haze" });
clip(295.5, 296, BLACK, { blend: "replace", name: "Dark" });
// S8: the instrumental, the slide guitar's section, louder.
clip(296, 360, felt(velvet, 0.28) + rig(cherry, 1.05) + slide(pale, 1.2), { name: "Instrumental" });
clip(296, 304, burst(pale, centre("windows"), 3, 1) * 1.2, { blend: "add", name: "Arrival burst" });
// S9-S10: dark verses ("tender is the night").
clip(360, 416, felt(velvet, 0.2) + rig(dusk, 0.8, 0.35, 0.99) + victoria(cherry(1), 1), { name: "Verse 3: dark" });
// S11-S12: chorus again, busier.
clip(416, 496, felt(velvet, 0.26) + rig(blush, 1, 1.1, 0.96) + victoria(pale(0.3), 1.1) + slide(blush, 0.9), { name: "Chorus 2" });
// S13: the hook with full drums, building to the peak.
clip(496, 544, felt(cherry, 0.28) + melt(blush, 1) + pool(blush(0.5), 0.9) + seat(pale(0.2), 0.8) + bassv(dusk, 1) + victoria(pale(0.2), 1.2), { name: "Hook 2" });
clip(544, 558, felt(dusk, 0.28) + beads(blush, 0.9) + pool(blush(0.5), 1) + seat(pale(0.2), 0.9) + victoria(pale(0.2), 1.2) + gather(blush(0.9), centre("counter"), 4) * 0.7, { name: "Build" });
clip(544, 558, buildup(pale(0.5), "kick_groove", 0.15, 0.5) * on("bars"), { blend: "add", name: "Build flashes" });
// The kick skips twice; the room goes black for the bar's last two beats.
clip(558, 560, BLACK, { blend: "replace", name: "Dark" });
// S14-S15: the peak. Everything lit, white on the hits, the piano's stars.
clip(560, 592, felt(cherry, 0.3) + slam(pale(0.2), 0, 2) + rig(pale, 1.3, 1.4, 0.95) + victoria(WHITE, 1.3), { name: "Peak" });
clip(592, 640, felt(cherry, 0.35) + rig(pale, 1.4, 1.4, 0.95) + victoria(WHITE, 1.3) + stars(WHITE, 1), { name: "Peak: piano" });
// S16: letting go; wide, softer, the slide returns.
clip(640, 720, felt(dusk, 0.28) + rig(blush, 0.9, 0.6, 0.985) + victoria(pale(0.3), 1) + slide(blush, 1) + stars(pale(0.6), 0.8), { name: "Letting go" });
// S17: dissolve to black.
clip(720, END, felt(dusk, 0.25) + melt(cherry, 0.7) + slide(cherry, 0.7) + stars(blush(0.6), 0.6) + victoria(blush(0.6), 0.8), { fade: [0, 24], name: "Outro" });

// "Fall back into place": the falling plane, developing. While it falls the
// rest of the room sinks under it (multiply), and the landing puts it back.
const shadow = (w, depth) => WHITE * mix(1 - depth, 1, bell((ry - (1.15 - cp * 1.35)) / (w * 2.5)));
// Hook 1: thin and pale over the haze; the voice alone, nothing lands.
clip(247.5, 247.5 + 6, shadow(0.06, 0.75), { blend: "multiply", name: "Fall shadow" });
clip(247.5, 247.5 + 6, fall(blush(1) * 1.3, 0.06), { blend: "add", name: "Fall" });
clip(279.5, 279.5 + 6, shadow(0.06, 0.75), { blend: "multiply", name: "Fall shadow" });
clip(279.5, 279.5 + 6, fall(blush(1) * 1.3, 0.06), { blend: "add", name: "Fall" });
// Hook 2: the drums are back, so the light lands.
clip(503.9, 503.9 + 6, shadow(0.08, 0.75), { blend: "multiply", name: "Fall shadow" });
clip(503.9, 503.9 + 6, fall(pale(0.4) * 1.3, 0.08), { blend: "add", name: "Fall" });
clip(503.9 + 6, 503.9 + 6 + 4, land(blush(0.8)), { blend: "add", name: "Land" });
clip(535.5, 535.5 + 6, shadow(0.08, 0.75), { blend: "multiply", name: "Fall shadow" });
clip(535.5, 535.5 + 6, fall(pale(0.4) * 1.3, 0.08), { blend: "add", name: "Fall" });
clip(535.5 + 6, 535.5 + 6 + 4, land(blush(0.8)), { blend: "add", name: "Land" });
// The peak: a white plane, the room nearly black around it, landing in a slam.
clip(567.6, 567.6 + 6, shadow(0.1, 0.75), { blend: "multiply", name: "Fall shadow" });
clip(567.6, 567.6 + 6, fall(WHITE, 0.1), { blend: "add", name: "Fall" });
clip(567.6 + 6, 567.6 + 6 + 4, land(pale(0.6)) + slam(blush(0.12), 0, 4), { blend: "add", name: "Land" });
clip(599.5, 599.5 + 6, shadow(0.1, 0.75), { blend: "multiply", name: "Fall shadow" });
clip(599.5, 599.5 + 6, fall(WHITE, 0.1), { blend: "add", name: "Fall" });
clip(599.5 + 6, 599.5 + 6 + 4, land(pale(0.6)) + slam(blush(0.12), 0, 4), { blend: "add", name: "Land" });
clip(631.5, 631.5 + 6, shadow(0.1, 0.75), { blend: "multiply", name: "Fall shadow" });
clip(631.5, 631.5 + 6, fall(WHITE, 0.1), { blend: "add", name: "Fall" });
clip(631.5 + 6, 631.5 + 6 + 4, land(pale(0.6)) + slam(blush(0.12), 0, 4), { blend: "add", name: "Land" });
// Letting go: slower and wider.
clip(663.4, 663.4 + 10, shadow(0.14, 0.7), { blend: "multiply", name: "Fall shadow" });
clip(663.4, 663.4 + 10, fall(blush(1), 0.14), { blend: "add", name: "Fall" });
clip(663.4 + 10, 663.4 + 10 + 4, land(blush(0.6)), { blend: "add", name: "Land" });
clip(695.7, 695.7 + 10, shadow(0.14, 0.7), { blend: "multiply", name: "Fall shadow" });
clip(695.7, 695.7 + 10, fall(blush(1), 0.14), { blend: "add", name: "Fall" });
clip(695.7 + 10, 695.7 + 10 + 4, land(blush(0.6)), { blend: "add", name: "Land" });
// The last line falls into the dark.
clip(727.6, END, shadow(0.18, 0.6), { blend: "multiply", name: "Fall shadow" });
clip(727.6, END, fall(cherry(1), 0.18), { blend: "add", name: "Fall" });
