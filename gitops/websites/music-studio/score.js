// Schematic coordinates. Only visible pixels participate.
function layout(bars) {
  requireValue(bars === 4 || bars === 8, "Choose four or eight bars");
  const fixtures = [
    ["Window L", 51, -1, 0],
    ["Window R", 52, -0.75, 0],
    ...Array.from({ length: bars }, (_, i) => [
      "Bar " + (i + 1),
      60,
      (i - (bars - 1) / 2) / 7,
      1,
    ]),
    ["Dining", 119, 0.72, 0],
    ["Counter", 179, 1, 0],
  ];
  const pixels = fixtures.flatMap(([, n, x, vertical]) =>
    Array.from({ length: n }, (_, i) => {
      const u = i / (n - 1);
      return {
        x: x + (vertical ? 0 : 0.23 * (u - 0.5)),
        y: vertical ? u : 0.5,
        vertical,
      };
    }),
  );

  return { fixtures, pixels };
}

// Beat zero is the first detected beat, 14.5 seconds into this recording.
export const stateside = {
  title: "Stateside · PinkPantheress",
  palette: ["#6261ff", "#ff819c", "#65ffe2"],
  cues: [
    { name: "First breath", beat: null, motif: "voice", level: 0.45 },
    { name: "Answer", beat: 0, motif: "tide", level: 0.54 },
    { name: "Pull inward", beat: 32, motif: "gather", level: 0.63 },
    { name: "First bloom", beat: 36, motif: "bloom", level: 0.74 },
    { name: "Afterimage", beat: 68, motif: "voice", level: 0.55 },
    { name: "Return", beat: 100, motif: "bloom", level: 0.81 },
    { name: "Crosscurrent", beat: 128, motif: "tide", level: 0.83 },
    { name: "Suspended", beat: 164, motif: "drift", level: 0.46 },
    { name: "Hold", beat: 212, motif: "gather", level: 0.55 },
    { name: "Full bloom", beat: 216, motif: "bloom", level: 1 },
    { name: "Echo", beat: 248, motif: "bloom", level: 0.86 },
    { name: "Last word", beat: 280, motif: "voice", level: 0.41 },
  ],
};

const clamp = (x) => Math.max(0, Math.min(1, x));
const bell = (x) => Math.exp(-x * x);
function requireValue(ok, message) {
  if (!ok) throw new Error(message);
}
export function compile(timeline, score, bars = 4) {
  const { fixtures, pixels } = layout(bars);
  const { duration, beats, stems } = timeline;
  requireValue(
    timeline.version === 2 &&
      Number.isFinite(duration) &&
      duration > 0 &&
      duration <= 3600 &&
      Array.isArray(beats) &&
      beats.length >= 2 &&
      beats.every(
        (v, i) =>
          Number.isFinite(v) &&
          v >= 0 &&
          v <= duration &&
          (!i || v > beats[i - 1]),
      ),
    "Expected a v2 timeline with an increasing beat grid",
  );
  requireValue(stems?.fps === 10, "Expected 10 Hz stems");
  const signals = ["vocals", "bass", "drums", "other"].map((k) => {
    const bytes = Uint8Array.from(atob(stems[k]), (c) => c.charCodeAt(0));
    requireValue(
      Math.abs(bytes.length - duration * 10) < 3,
      "Check stem duration",
    );
    return bytes;
  });
  const { palette, cues, title } = score;
  requireValue(
    typeof title === "string" &&
      title.length > 0 &&
      Array.isArray(palette) &&
      palette.length === 3 &&
      palette.every((c) => typeof c === "string" && /^#[0-9a-f]{6}$/i.test(c)),
    "Supply a title and three #rrggbb colours",
  );
  const colors = palette.map((c) =>
    c
      .slice(1)
      .match(/../g)
      .map((v) => parseInt(v, 16)),
  );
  requireValue(
    Array.isArray(cues) && cues.length && cues[0].beat === null,
    "First cue must start at song time zero (beat null)",
  );
  let previous = -1;
  const scenes = cues.map((cue, i) => {
    const start =
      i === 0 ? 0 : Number.isInteger(cue.beat) ? beats[cue.beat] : undefined;
    requireValue(
      start > previous &&
        start < duration &&
        typeof cue.name === "string" &&
        cue.name.length &&
        ["voice", "tide", "bloom", "gather", "drift"].includes(cue.motif) &&
        Number.isFinite(cue.level) &&
        cue.level >= 0 &&
        cue.level <= 1,
      "Check order, beat, motif and level of cue " + (i + 1),
    );
    previous = start;
    return { ...cue, start };
  });
  function frame(t) {
    requireValue(Number.isFinite(t), "Invalid song time");
    t = Math.max(0, Math.min(t, duration));
    const index = scenes.findLastIndex((s) => s.start <= t);
    const i = Math.max(
      0,
      Math.min(
        beats.length - 2,
        beats.findLastIndex((b) => b <= t),
      ),
    );
    const beat = i + (t - beats[i]) / (beats[i + 1] - beats[i]);
    const [voice, bass, drums, pad] = signals.map((a) => {
      const f = Math.min(a.length - 1, t * 10),
        j = Math.floor(f);
      return (a[j] + ((a[j + 1] ?? a[j]) - a[j]) * (f - j)) / 255;
    });
    const rgb = new Uint8ClampedArray(pixels.length * 3);
    const fade = clamp(t * 2) * clamp((duration - t) / 2);
    function layer(n, weight) {
      const s = scenes[n],
        progress = clamp(
          (t - s.start) / ((scenes[n + 1]?.start ?? duration) - s.start),
        );
      const phase = beat - (s.beat ?? 0);
      const pulse = drums * Math.exp(-4 * (beat - Math.floor(beat)));
      for (let j = 0; j < pixels.length; j++) {
        const { x, y, vertical } = pixels[j],
          r = Math.hypot(x, 0.52 * (y - 0.5));
        let blue = 0.12 + 0.26 * pad,
          pink = 0,
          mint = 0;
        switch (s.motif) {
          case "voice":
            pink =
              (0.22 + voice) *
              bell(x * 3) *
              bell((y - 0.22 - 0.55 * voice) * 3);
            blue *= 0.4 + vertical;
            break;
          case "tide":
            mint =
              (0.48 + bass) * bell(4 * (x - Math.sin((phase * Math.PI) / 8)));
            pink = voice * bell((y - 0.5) * 4) * vertical;
            break;
          case "gather":
            blue *= 1 - progress;
            pink = bell((r - (1 - progress)) * 8) * (0.98 - 0.6 * progress);
            break;
          case "bloom": {
            const wave = (((phase % 4) + 4) % 4) / 4;
            mint = (0.45 + bass + 0.22 * pulse) * bell((r - 1.4 * wave) * 4);
            pink = (voice + 0.26) * bell((y - wave) * 3) * vertical;
            blue += bass * 0.25;
            break;
          }
          case "drift":
            blue += 0.22 * (1 + Math.cos(phase * 0.19 + x * 4 + y * 2));
            pink = voice * 0.38 * bell(x * 2);
            break;
        }
        for (let k = 0; k < 3; k++)
          rgb[j * 3 + k] +=
            fade *
            weight *
            s.level *
            (blue * colors[0][k] + pink * colors[1][k] + mint * colors[2][k]);
      }
    }
    const mix = index
      ? clamp(
          (t - scenes[index].start) /
            (scenes[index].motif === "bloom" ? 0.08 : 0.5),
        )
      : 1;
    if (mix < 1) layer(index - 1, 1 - mix);
    layer(index, mix);
    return { rgb, index, beat, levels: [voice, bass, drums, pad] };
  }
  return { duration, scenes, frame, fixtures };
}
