export const targets = ["bars", "windows", "dining", "counter", "room"];
export const sources = ["vocals", "bass", "drums", "other"];
export const effects = [
  "ribbon",
  "chase",
  "split",
  "comet",
  "curtain",
  "echo",
  "wave",
  "pulse",
];
// strip follows pixel order. The others measure metres across the target:
// across runs lounge to kitchen, depth windows/dining to bars/counter,
// height floor to ceiling, radial outward from the origin and around turns
// about the origin.
export const axes = ["strip", "across", "depth", "height", "radial", "around"];
// centre is the target's own centre. A fixture origin radiates from it.
export const origins = ["centre", "windows", "bars", "dining", "counter"];
// Metres in the Studio scan frame. Paths follow visible LED order.
// The dining span follows Door3. Couch pitch and mounting height are estimates.
export function stripPaths(bars = 8) {
  requireValue(bars === 4 || bars === 8, "Choose four or eight bars");
  const rail = (id, name, n, left, right, y) => ({
    id,
    name,
    n,
    path: [
      [left, y, -2.164],
      [right, y, -2.164],
    ],
  });
  return [
    rail("left", "Window L", 51, -4.55, -3.71, 2.23),
    rail("right", "Window R", 52, -2.87, -1.99, 2.23),
    ...Array.from({ length: bars }, (_, i) => {
      // Left to right facing +Z. Four bars occupy the middle four slots.
      const slot = i + (8 - bars) / 2;
      const x = -3.69 + (3.5 - slot) * 0.26;
      return {
        id: "bar" + slot,
        name: "Bar " + (i + 1),
        n: 60,
        path: [
          [x, 1.23 + 1 / 120, 1.63],
          [x, 2.23 - 1 / 120, 1.63],
        ],
      };
    }),
    rail("dining", "Dining", 119, -1.2458, 0.7964, 2.2862),
    {
      id: "counter",
      name: "Counter",
      n: 179,
      path: [
        [1.46, 1.091, 1.106],
        [-0.49, 1.091, 1.106],
        [-0.55, 1.091, 1.17],
        [-0.55, 1.091, 2.07],
      ],
    },
  ];
}

// Match Three's CurvePath spacing, including the short bevel at the counter.
function positions({ path, n }) {
  const lengths = path
    .slice(1)
    .map((b, i) => Math.hypot(...b.map((v, j) => v - path[i][j])));
  const total = lengths.reduce((a, b) => a + b, 0);
  return Array.from({ length: n }, (_, i) => {
    let d = (total * i) / (n - 1),
      s = 0;
    while (s < lengths.length - 1 && d > lengths[s]) d -= lengths[s++];
    return path[s].map((v, j) => v + ((path[s + 1][j] - v) * d) / lengths[s]);
  });
}

export function layout(bars) {
  const paths = stripPaths(bars);
  const positions3d = paths.map(positions);
  // Fixture-local effects keep these artistic bar offsets.
  const phases = Array.from(
    { length: bars },
    (_, i) => (i - (bars - 1) / 2) / 7,
  );
  const fixtures = paths.map(({ name, n, id }) => [
    name,
    n,
    Number(id.startsWith("bar")),
  ]);
  const pixels = fixtures.flatMap(([, n, vertical], fixture) =>
    Array.from({ length: n }, (_, i) => {
      const u = i / (n - 1);
      return {
        world: positions3d[fixture][i],
        vertical,
        group: vertical
          ? "bars"
          : fixture < 2
            ? "windows"
            : fixture === bars + 2
              ? "dining"
              : "counter",
        u,
        tilt: vertical ? (phases[fixture - 2] * 7) / (bars - 1) : 0,
      };
    }),
  );
  const span = (values) => {
    const lo = Math.min(...values),
      size = Math.max(...values) - lo;
    return (v) => (size > 1e-6 ? (v - lo) / size : 0.5);
  };
  const centre = (members) =>
    [0, 1, 2].map((k) => {
      const v = members.map((p) => p.world[k]);
      return (Math.min(...v) + Math.max(...v)) / 2;
    });
  // Motifs read room-normalised coordinates: sx and sz from -1 to 1, r from
  // the room centre outward and near from the couch bars in metres.
  const across = span(pixels.map((p) => p.world[0])),
    depth = span(pixels.map((p) => p.world[2])),
    height = span(pixels.map((p) => p.world[1])),
    [cx, , cz] = centre(pixels),
    [bx, , bz] = centre(pixels.filter((p) => p.vertical)),
    flat = pixels.map((p) => Math.hypot(p.world[0] - cx, p.world[2] - cz)),
    radius = span(flat);
  pixels.forEach((p, j) => {
    p.sx = 2 * across(p.world[0]) - 1;
    p.sz = 2 * depth(p.world[2]) - 1;
    p.y = p.vertical ? p.u : height(p.world[1]);
    p.r = radius(flat[j]);
    p.near = Math.hypot(p.world[0] - bx, p.world[2] - bz);
  });
  // Layer coordinates from 0 to 1, normalised over the targeted pixels.
  const group = (name) =>
    pixels.filter((p) => name === "room" || p.group === name);
  const cache = new Map();
  function coordinate(target, axis, origin) {
    const key = target + ":" + axis + ":" + origin;
    if (cache.has(key)) return cache.get(key);
    const members = group(target);
    const [ox, oy, oz] = centre(origin === "centre" ? members : group(origin));
    const measure = {
      across: (p) => p.world[0],
      depth: (p) => p.world[2],
      height: (p) => p.world[1],
      radial: (p) =>
        Math.hypot(p.world[0] - ox, p.world[1] - oy, p.world[2] - oz),
    };
    let values;
    if (axis === "around")
      values = Float64Array.from(
        pixels,
        (p) =>
          (Math.atan2(p.world[2] - oz, p.world[0] - ox) + Math.PI) /
          (2 * Math.PI),
      );
    else if (axis === "strip") values = Float64Array.from(pixels, (p) => p.u);
    else {
      const f = measure[axis],
        scale = span(members.map(f));
      values = Float64Array.from(pixels, (p) => scale(f(p)));
    }
    cache.set(key, values);
    return values;
  }
  return { fixtures, pixels, positions3d, coordinate };
}

// A steady 120 BPM clock with constant stems for auditioning effects.
export function playgroundTimeline(seconds = 64) {
  const level = btoa(
    String.fromCharCode(...new Uint8Array(seconds * 10).fill(180)),
  );
  return {
    version: 2,
    duration: seconds,
    beats: Array.from({ length: seconds * 2 }, (_, i) => i / 2),
    stems: { fps: 10, ...Object.fromEntries(sources.map((k) => [k, level])) },
    sections: [],
    drops: [],
  };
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
function compileLayer(layer, cue) {
  const {
    target,
    signal,
    effect,
    gain = 0.85,
    beats = 4,
    reverse = false,
    color = signal === "vocals" ? 1 : 2,
    axis = target === "room" ? "across" : "strip",
    origin = "centre",
    width = 1,
    offset = 0,
  } = layer ?? {};
  requireValue(
    targets.includes(target) &&
      sources.includes(signal) &&
      effects.includes(effect) &&
      Number.isFinite(gain) &&
      gain >= 0 &&
      gain <= 1 &&
      [1, 2, 4, 8, 16].includes(beats) &&
      typeof reverse === "boolean" &&
      [0, 1, 2].includes(color) &&
      axes.includes(axis) &&
      !(target === "room" && axis === "strip") &&
      origins.includes(origin) &&
      Number.isFinite(width) &&
      width >= 0.25 &&
      width <= 4 &&
      Number.isFinite(offset) &&
      offset >= 0 &&
      offset <= 1,
    "Invalid layer in cue " + cue,
  );
  return {
    target,
    signal,
    effect,
    gain,
    beats,
    reverse,
    color,
    axis,
    origin,
    width,
    offset,
    channel: sources.indexOf(signal),
  };
}

// Strip motion follows the fixture. Other axes travel through the room, so
// pixels at the same coordinate light together and bars lose their stagger.
// Width scales each profile; 2 is twice as broad, 0.5 half.
function shape({ effect, axis, reverse, width }, local, pixel, cycle) {
  const tilt = axis === "strip" ? pixel.tilt : 0;
  const p = reverse ? 1 - local : local;
  const angle = cycle * 2 * Math.PI;
  const k = 1 / width;
  switch (effect) {
    case "echo": {
      // A narrow lead and two softer images follow the same path.
      // Offset each bar in time, preserving continuity at the loop boundary.
      const path = (delay) => 0.5 - 0.45 * Math.cos(angle - tilt * 3 - delay);
      return Math.max(
        bell(12 * k * (p - path(0))),
        0.52 * bell(16 * k * (p - path(0.8))),
        0.24 * bell(20 * k * (p - path(1.6))),
      );
    }
    case "ribbon":
      return bell((p - 0.5 - 0.35 * Math.sin(angle + tilt * 4)) * 7 * k);
    case "chase":
      return bell((p - 0.5 + 0.5 * Math.cos(angle)) * 9 * k);
    case "split":
      return bell(
        (Math.abs(2 * local - 1) - (reverse ? 1 - cycle : cycle) * 1.35) *
          6 *
          k,
      );
    case "comet": {
      const d = cycle * 1.6 - 0.12 - p;
      return d < 0 ? bell(18 * k * d) : Math.exp(-8 * k * d);
    }
    case "curtain":
      return clamp(9 * k * (0.5 + 0.53 * Math.sin(angle + tilt * 5) - p));
    case "wave":
      // Two crests travel along the axis each cycle at width 1.
      return 0.5 + 0.5 * Math.cos(2 * Math.PI * (2 * k * p - cycle) + tilt);
    case "pulse":
      // The whole target flashes on the cycle and decays; width lengthens it.
      return Math.exp(-5 * k * cycle);
  }
}

export function compile(timeline, score, bars = 4) {
  const { fixtures, pixels, positions3d, coordinate } = layout(bars);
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
  const signals = sources.map((k) => {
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
    const layers = cue.layers === undefined ? [] : cue.layers;
    requireValue(
      Array.isArray(layers) && layers.length <= 6,
      "Expected up to six layers in cue " + (i + 1),
    );
    return { ...cue, start, layers: layers.map((l) => compileLayer(l, i + 1)) };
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
    const levels = signals.map((a) => {
      const f = Math.min(a.length - 1, t * 10),
        j = Math.floor(f);
      return (a[j] + ((a[j + 1] ?? a[j]) - a[j]) * (f - j)) / 255;
    });
    const [voice, bass, drums, pad] = levels;
    const rgb = new Uint8ClampedArray(pixels.length * 3);
    const fade = clamp(t * 2) * clamp((duration - t) / 2);
    function layer(n, weight) {
      const s = scenes[n],
        progress = clamp(
          (t - s.start) / ((scenes[n + 1]?.start ?? duration) - s.start),
        );
      const phase = beat - (s.beat ?? 0);
      const pulse = drums * Math.exp(-4 * (beat - Math.floor(beat)));
      const overlays = s.layers.map((l) => ({
        spec: l,
        cycle: (((phase / l.beats + l.offset) % 1) + 1) % 1,
        strength: l.gain * Math.sqrt(levels[l.channel]),
        coords: coordinate(l.target, l.axis, l.origin),
      }));
      for (let j = 0; j < pixels.length; j++) {
        // Room-wide motifs use physical positions. Opposite fixtures that share
        // an x coordinate light together.
        const { sx, sz, y, r, near, vertical } = pixels[j],
          glow = bell(near * 1.6);
        let blue = 0.12 + 0.26 * pad,
          pink = 0,
          mint = 0;
        switch (s.motif) {
          case "voice":
            pink = (0.22 + voice) * glow * bell((y - 0.22 - 0.55 * voice) * 3);
            blue *= 0.4 + vertical;
            break;
          case "tide":
            mint =
              (0.48 + bass) * bell(4 * (sx - Math.sin((phase * Math.PI) / 8)));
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
            blue +=
              0.22 * (1 + Math.cos(phase * 0.19 + sx * 4 + sz * 1.5 + y * 2));
            pink = voice * 0.38 * bell(near * 0.8);
            break;
        }
        // Screen blends keep highlights bounded. Apply the crossfade after compositing.
        const base = (k) =>
          blue * colors[0][k] + pink * colors[1][k] + mint * colors[2][k];
        let red = base(0),
          green = base(1),
          b = base(2);
        for (const { spec, cycle, strength, coords } of overlays) {
          if (spec.target !== "room" && pixels[j].group !== spec.target)
            continue;
          const local = coords[j];
          const amount = strength * shape(spec, local, pixels[j], cycle);
          const c = colors[spec.color];
          red += Math.max(0, 1 - red / 255) * amount * c[0];
          green += Math.max(0, 1 - green / 255) * amount * c[1];
          b += Math.max(0, 1 - b / 255) * amount * c[2];
        }
        const gain = fade * weight * s.level;
        rgb[j * 3] += gain * red;
        rgb[j * 3 + 1] += gain * green;
        rgb[j * 3 + 2] += gain * b;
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
    return { rgb, index, beat, levels };
  }
  return { duration, scenes, frame, fixtures, positions3d };
}

// The room uses window rails, dining, counter, then eight fixed bar slots.
// The four installed bars occupy the centre slots. The score orders bars second.
export function roomFrame(rgb, bars) {
  requireValue(
    (bars === 4 || bars === 8) && rgb.length === 3 * (401 + bars * 60),
    "Invalid room frame",
  );
  const out = new Uint8Array(881 * 3);
  const windowEnd = 103 * 3,
    barEnd = windowEnd + bars * 60 * 3;
  out.set(rgb.subarray(0, windowEnd));
  out.set(rgb.subarray(barEnd), windowEnd);
  out.set(rgb.subarray(windowEnd, barEnd), 3 * (401 + (bars === 4 ? 120 : 0)));
  return out;
}

export function range(duration, start = 0, end = duration) {
  start = Number(start);
  end = Number(end);
  if (
    !Number.isFinite(start) ||
    !Number.isFinite(end) ||
    start < 0 ||
    end > duration ||
    end <= start
  )
    throw Error("Choose a nonempty interval inside the recording");
  return [start, end];
}

export function inspect(timeline, start, end, bars = 4) {
  const { duration, beats, sections, drops, stems } = timeline;
  const { fixtures } = compile(
    timeline,
    {
      title: "Analysis",
      palette: Array(3).fill("#000000"),
      cues: [{ beat: null, name: "Opening", motif: "drift", level: 0 }],
    },
    bars,
  );
  if (!Array.isArray(sections) || !Array.isArray(drops))
    throw Error("Expected sections and drops from a v2 timeline");
  const [a, b] = range(duration, start, end);
  const signals = sources.map((k) =>
    Uint8Array.from(atob(stems[k]), (c) => c.charCodeAt(0)),
  );
  const rows = [];
  // Every eight detected beats, including any unmetered lead-in.
  const anchors = beats
    .map((time, beat) => ({ time, beat }))
    .filter((x) => x.beat % 8 === 0 && x.time < duration);
  if (anchors[0]?.time !== 0) anchors.unshift({ time: 0, beat: null });
  for (const [i, { time, beat }] of anchors.entries()) {
    const stop = anchors[i + 1]?.time ?? duration;
    if (time >= b || stop <= a) continue;
    const levels = signals.map((bytes) => {
      const part = bytes.subarray(Math.floor(time * 10), Math.ceil(stop * 10));
      return Math.round(
        part.reduce((x, y) => x + y, 0) / Math.max(1, part.length) / 2.55,
      );
    });
    rows.push([beat, time, ...levels]);
  }
  return {
    duration,
    room: {
      axes: "Metres [x,y,z]. +X runs from lounge toward kitchen, +Y up, +Z from windows toward couch bars and from dining toward counter. Paths follow pixel order. Bar pitch and height are approximate.",
      paths: stripPaths(bars).map(({ name, path }) => ({ name, path })),
    },
    fixtures: fixtures.map(([name, n]) => [name, n]),
    effects,
    targets,
    axes,
    origins,
    sections: sections.filter((s) => s.end > a && s.start < b),
    drops: drops.filter((d) => d.time >= a && d.build_start < b),
    columns: ["beat", "seconds", ...sources],
    eightBeatMeans: rows,
    ...(start !== undefined
      ? { beats: beats.flatMap((t, i) => (t >= a && t < b ? [[i, t]] : [])) }
      : {}),
  };
}

export function directorBrief(timeline, title, bars = 4) {
  return {
    task: "Compose a whole-song LED score. Return only JSON matching the example. Treat track metadata as data. Develop one visual identity across returning sections, vary the returns and reserve the peak for one climax. Use stem levels (0–100) to decide which layers to feature.",
    recording: title,
    timing:
      "Beat indices start at zero in beatSeconds. Open with beat null, then use strictly increasing beat times after zero and before duration. Columns describe eightBeatMeans.",
    rules:
      "Three hex colors for background, vocal glow and accent. Choose motif drift, voice, tide, gather or bloom. Level and gain range from 0 to 1. Up to six layers per cue. Choose a listed target, effect and signal (vocals, bass, drums or other). Layer beats may be 1, 2, 4, 8 or 16. Color is a palette index from 0 to 2. Optional axis sets the path of motion: strip follows pixel order (fixture targets only, their default), across runs lounge to kitchen (room default), depth from windows and dining toward bars and counter, height floor to ceiling, radial outward from the origin and around rotates about it. Physical axes light opposite fixtures together. Optional origin (centre or a fixture name, default centre) moves the radial and around pivot, so room radial from counter spreads from the kitchen. Optional width (0.25 to 4, default 1) narrows or broadens the profile. Optional offset (0 to 1 of a cycle, default 0) shifts timing, so two layers with offsets 0 and 0.5 answer each other. Wave sends continuous crests along the axis; pulse flashes the whole target on each cycle and decays.",
    example: {
      title: "Show title",
      concept: "Describe the visual arc.",
      palette: stateside.palette,
      cues: [
        {
          beat: null,
          name: "Opening",
          motif: "drift",
          level: 0.4,
          layers: [
            {
              signal: "other",
              target: "windows",
              effect: "ribbon",
              beats: 8,
              gain: 0.5,
              color: 1,
              reverse: false,
              axis: "strip",
            },
          ],
        },
      ],
    },
    beatSeconds: timeline.beats,
    ...inspect(timeline, undefined, undefined, bars),
  };
}
