// timeline: aa54a8b58400dbeb6c218a09ccfc713f377221cdc07a07e94f697dcbf9a8af43
// concept: Love in a hopeless place: newsprint-grey verses with only a red heartbeat for the voice, builds that climb the bars as colour seeps back, and rave drops that pump against the kick until the last hook is all colour.
title("We Found Love");
// Love in a hopeless place. The verses are the cover's cold newsprint white
// and grey; the only colour is a red heartbeat on the bars for the voice,
// like the lips on the cover. Each hook is a build: colour seeps back into
// the room while light climbs the bars faster and faster. The drops are a
// rave: lead-synth bands sweep the room on the beat, the light pumps against
// the kick like a sidechain and the hue turns every bar. The grey keeps less
// of the room each time, until the last hook is all colour.

const newsprint = gradient("#0b0b0c", "#3a3a3f", "#9b9aa3", "#f2f0ea");
const rave = cyclic("#ff1744", "#ff9100", "#ffea00", "#00e676", "#00b0ff", "#d500f9");
const red = hex("#ff1a2d");

// The hopeless place: slow grey haze, coloured by how much love has come back.
const room = (level, colour) => {
  const n = fbm([rx * 3, ry * 2, rz * 3 + t * 0.04], 3);
  return saturate(mix(newsprint(0.2 + 0.5 * n), rave(n + bar / 32) * (0.3 + 0.7 * n), colour), 0.4 + colour) * level;
};
// Her voice: a red heartbeat on the bars, beating on each phrase.
const heart = (level) => {
  const beatPulse = 0.25 + 0.75 * exp(-5 * since("vocal"));
  return red * env("vocals") * beatPulse * bell((ry - 0.5) * 4) * on("bars") * level;
};
// The build: light climbing the bars, faster as the hook goes on, colour rising.
const climb = (level) => {
  const speed = mix(1, 4, cp);
  const head = fract(cb * speed / 4);
  return rave(bar / 8 + u * 0.3) * bell((u - head) / 0.08) * on("bars") * cp * level;
};
// The pump: the room ducks on each kick and swells back, like a sidechain.
const pump = () => 0.25 + 0.75 * (1 - exp(-7 * since("kick")));
// The lead synth: bands crossing the room on the beat, hue turning each bar.
const lead = (level) => {
  const s = dot([rx, ry, rz], normalize([1, 0.2, 0.6])) * 3 - beat * 0.5;
  return rave(floor(bar) * 0.17 + 0.1 * s) * smoothstep(0.55, 0.85, tri(s)) * level;
};
// Snare flashes over the whole room in the loudest drops.
const flash = (level) => WHITE * exp(-10 * since("snare")) * strength("snare") * level;

clip(0, 48, room(0.35, 0) + heart(0.8), { fade: [16, 0], name: "Yellow diamonds in the light" });
clip(48, 80, room(0.4, 0.05) + heart(1), { name: "Hopeless place" });
clip(80, 112, room(0.4, mix(0.05, 0.4, cp)) + heart(1) + climb(1), { name: "Build one" });
clip(112, 140, room(0.3, 0.4) + lead(0.6), { name: "Lead alone" });
clip(140, 176, (room(0.4, 0.6) + lead(1.1)) * pump() + flash(0.4), { name: "Drop one" });
clip(176, 236, room(0.35, 0.15) + heart(1) + lead(0.25) * pump(), { name: "Back to grey" });
clip(236, 272, (room(0.45, mix(0.2, 0.6, cp)) + heart(1) + lead(0.5)) * pump() + climb(0.8), { name: "Hook with drums" });
clip(272, 316, room(0.3, 0.2) + heart(0.7), { name: "Quiet" });
clip(316, 352, room(0.4, mix(0.2, 0.7, cp)) + heart(1.1) + climb(1.2), { name: "Build two" });
clip(352, 380, room(0.35, 0.7) + lead(0.8), { name: "Lead again" });
clip(380, 412, (room(0.5, 0.85) + lead(1.3)) * pump() + flash(0.6), { name: "Drop two" });
clip(412, END, (room(0.55, 1) + lead(1.3) + heart(1)) * pump() + flash(0.5), { fade: [0, 8], name: "We found love" });
