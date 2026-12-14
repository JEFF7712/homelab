import { installLibrary, audioBlocks, decodeBlock } from "/library.js";
import { room, mode } from "/stage.js";
const $ = (s) => document.querySelector(s);
const { illuminate, draw: drawRoom, setBars, rails } = await room;
let areas = new Uint8Array(17);
// Four couch bars of 60 pixels after the 401 window, dining and counter LEDs.
const basePixels = 401,
  barPixels = 60,
  barCount = 4,
  frameBytes = (basePixels + barPixels * rails.length) * 3;
const outputs = ["windows", "dining", "counter", "bars"];
const live = () => mode() === "live";
const playlist = $("#playlist"),
  seek = $("#seek"),
  play = $("#play"),
  files = [];
const label = (name) =>
  name
    .replaceAll("_", " ")
    .replace(/\b\w/g, (s) => s.toUpperCase())
    .replace(" Plus", "+");
let socket,
  ready = false,
  ctx,
  source,
  buffer,
  samples,
  loading = false,
  revision = 0;
let running = live(),
  position = 0,
  origin = performance.now() / 1000,
  duration = 32,
  trackKey = "demo";
let queue = [],
  frame = new Uint8Array(frameBytes),
  dirty = true,
  info,
  activeCue,
  currentSection = "normal";
let lastSignal = 0,
  lastConfig = "",
  samplePower = 0,
  bpm = 120;
const tell = (text) => ($("#status").textContent = text);
const clock = () => (buffer ? ctx.currentTime : performance.now() / 1000);
const time = () => (running ? Math.max(0, clock() - origin) : position);
const stamp = (t) =>
  Math.floor(t / 60) + ":" + String(Math.floor(t % 60)).padStart(2, "0");
setBars(barCount);
// Keep the original file and embedded artwork in this tab. Look for a JPEG
// cover in the tag area, sending only 12 x 12 RGB samples for palette selection.
async function artwork(file) {
  const data = new Uint8Array(await file.slice(0, 4194304).arrayBuffer());
  for (let i = 0; i < data.length - 3; i++) {
    if (data[i] !== 255 || data[i + 1] !== 216 || data[i + 2] !== 255) continue;
    for (let j = i + 3; j < data.length - 1; j++) {
      if (data[j] !== 255 || data[j + 1] !== 217) continue;
      try {
        const image = await createImageBitmap(
          file.slice(i, j + 2, "image/jpeg"),
          { resizeWidth: 12, resizeHeight: 12 },
        );
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = 12;
        const c = canvas.getContext("2d");
        c.drawImage(image, 0, 0, 12, 12);
        image.close();
        return [...c.getImageData(0, 0, 12, 12).data]
          .filter((_, k) => k % 4 !== 3)
          .map((v) => v.toString(16).padStart(2, "0"))
          .join("");
      } catch {
        return "";
      }
    }
    break;
  }
  return "";
}
let art = "";
function artStatus() {
  $("#artStatus").textContent = art ? "Cover palette" : "Genre palette";
}

function controls() {
  return {
    genre: $("#genre").value,
    bpm,
    mood: +$("#mood").value,
    energy: +$("#energy").value,
    key: trackKey,
    art,
    power: +$("#power").value,
    flash: $("#flash").checked,
    color: $("#override").checked ? $("#color").value : "",
    section: buffer
      ? ""
      : activeCue?.name === "build"
        ? "intro"
        : activeCue?.name === "drop"
          ? "chorus"
          : activeCue?.name || "",
    bars: Array(barCount).fill("group"),
    effects: Object.fromEntries(outputs.map((key) => [key, $("#effect").value])),
  };
}
function syncClock(reset = false, preview = false) {
  if (ready)
    socket.postMessage({
      position: running ? clock() - origin : position,
      duration,
      playing: running && !loading,
      reset,
      preview,
    });
}
function configure(testDrop = false) {
  if (!ready) return;
  const cfg = controls(),
    config = JSON.stringify(cfg);
  if (config !== lastConfig || testDrop) {
    socket.postMessage({ config: { ...cfg, testDrop } });
    lastConfig = config;
    if (!running && !loading) syncClock(true, true);
  }
}
function connect() {
  if (socket) socket.terminate();
  ready = false;
  lastConfig = "";
  queue = [];
  tell("Connecting to LedFx…");
  const ws = (socket = new Worker("/stream.js"));
  function disconnected() {
    if (ws !== socket) return;
    ready = false;
    ws.terminate();
    socket = null;
    pause();
    tell("LedFx disconnected · press Play to retry");
  }
  ws.onerror = disconnected;
  ws.onmessage = ({ data }) => {
    if (ws !== socket) return;
    if (data.disconnected) {
      disconnected();
      return;
    }
    if (data.effects) {
      const effect = $("#effect");
      if (effect.length <= 2)
        for (const name of data.effects)
          effect.add(new Option(label(name), name));
      ready = true;
      configure();
      lastSignal = performance.now();
      if (!remote) ws.postMessage({ samples });
      syncClock(true);
      return;
    }
    if (data.frame.byteLength !== 14 + frameBytes + 17) return;
    const bytes = new Uint8Array(data.frame);
    const at = new DataView(data.frame).getUint32(0, true);
    if (at > time() * 60 + 30 || loading) return;
    samplePower = data.meter;
    lastSignal = performance.now();
    queue.push({ at, bytes });
    if (queue.length > 50) queue.shift();
  };
}
setInterval(() => syncClock(), 1000);
setInterval(() => {
  if (!running || loading) return;
  const t = time();
  if (t >= duration && (!remote || remoteEnded)) {
    if (buffer && playlist.selectedIndex < files.length) {
      playlist.selectedIndex++;
      load();
      return;
    }
    if (buffer) {
      pause();
      seekTo(0);
      return;
    }
    seekTo(0);
    return;
  }
  if (!buffer && info) {
    const cue = info.cues.findLast((c) => c.time <= t);
    if (cue && cue !== activeCue) {
      activeCue = cue;
      configure(cue.name === "drop");
    }
  }
}, 35);

let remote = null,
  transfer = null,
  remoteEnded = false;
const activeNodes = new Set();
const remoteStatus = $("#remoteStatus");
installLibrary((items, now) => {
  const first = files.length + 1;
  for (const item of items) {
    files.push(item);
    playlist.add(
      new Option([item.artist, item.name].filter(Boolean).join(" — ")),
    );
  }
  if (now) {
    playlist.selectedIndex = first;
    load();
  }
});

function cancelStream() {
  transfer?.abort();
  transfer = null;
  for (const node of activeNodes) node.stop();
  activeNodes.clear();
}
async function playRemote() {
  cancelStream();
  transfer = new AbortController();
  const signal = transfer.signal;
  const item = remote;
  remoteEnded = false;
  running = false;
  loading = true;
  play.textContent = "Pause";
  remoteStatus.textContent = "Buffering " + item.name + "…";
  const from = position;
  let second = Math.floor(from),
    begin = second,
    available = second;
  const initial = [];
  let started = false;
  function schedule({ audio, mono }, at) {
    const node = ctx.createBufferSource();
    node.buffer = audio;
    node.connect(ctx.destination);
    activeNodes.add(node);
    node.onended = () => {
      activeNodes.delete(node);
      node.disconnect();
    };
    const offset = Math.max(0, from - at);
    node.start(origin + at + offset, offset);
    socket?.postMessage({ block: mono, second: at });
  }
  function launch() {
    if (!initial.length || available <= from) throw new Error("Empty stream");
    if (!begin) {
      const intro = new Float32Array(initial.length * 30000);
      initial.forEach((part, i) => intro.set(part.mono, i * 30000));
      analyse(intro);
    }
    origin = ctx.currentTime + 0.35 - from;
    socket?.postMessage({ samples: "stream" });
    initial.forEach((part, i) => schedule(part, begin + i));
    initial.length = 0;
    started = running = true;
    loading = false;
    remoteStatus.textContent = "";
    configure();
    syncClock(true);
  }
  try {
    await ctx.resume();
    if (signal.aborted) return;
    for await (const pcm of audioBlocks(item.id, begin, signal)) {
      if (signal.aborted) return;
      const block = decodeBlock(ctx, pcm);
      available = second + block.audio.duration;
      duration = Math.max(duration, available + 1);
      seek.max = duration;
      if (!started) {
        initial.push(block);
        if (initial.length >= 3) launch();
      } else {
        if (ctx.currentTime >= origin + second) {
          origin = ctx.currentTime + 0.35 - second;
          queue = [];
          syncClock(true);
        }
        schedule(block, second);
      }
      second++;
      // Bound memory and backpressure the provider when it is faster than playback.
      while (started && available - time() > 12) {
        await new Promise((resolve) => setTimeout(resolve, 200));
        if (signal.aborted) return;
      }
    }
    if (signal.aborted) return;
    if (!started) launch();
    duration = available;
    seek.max = duration;
    remoteEnded = true;
  } catch {
    if (signal.aborted) return;
    pause();
    loading = false;
    remoteStatus.textContent =
      "Track unavailable or interrupted. Retry Play or choose another source.";
  }
}

function pause() {
  if (remote) {
    cancelStream();
    loading = false;
    remoteStatus.textContent = "";
  }
  if (running) position = Math.min(duration, time());
  running = false;
  if (source) {
    source.stop();
    source.disconnect();
    source = null;
  }
  play.textContent = "Play";
  syncClock();
}
function start() {
  if (loading) return;
  if (!socket) connect();
  if (position >= duration) position = 0;
  if (remote) return playRemote();
  origin = clock() - position;
  if (buffer) {
    ctx.resume();
    source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);
    origin += 0.24;
    source.start(ctx.currentTime + 0.24, position);
  }
  running = true;
  play.textContent = "Pause";
  syncClock(true);
}
function seekTo(t) {
  const resume = running || (remote && loading);
  pause();
  position = Math.min(duration, t);
  queue = [];
  activeCue = null;
  if (resume) start();
  else {
    if (!buffer && info) {
      activeCue = info.cues.findLast((c) => c.time <= position);
      configure();
    }
    syncClock(true, true);
  }
}
play.onclick = () => (running || (remote && loading) ? pause() : start());
seek.oninput = () => {
  if (!remote) seekTo(+seek.value);
};
seek.onchange = () => {
  if (remote) seekTo(+seek.value);
};

async function load() {
  const token = ++revision;
  pause();
  position = 0;
  queue = [];
  frame.fill(0);
  dirty = true;
  activeCue = null;
  buffer = null;
  samples = null;
  loading = true;
  const file = files[playlist.selectedIndex - 1];
  remoteStatus.textContent = "";
  remote = file?.kind === "track" ? file : null;
  try {
    if (remote) {
      ctx ??= new AudioContext();
      buffer = remote;
      art = "";
      samples = "stream";
      trackKey = remote.id;
      duration = remote.duration || 1;
    } else if (file) {
      tell("Decoding locally…");
      ctx ??= new AudioContext();
      await ctx.resume();
      const decoder = ctx;
      const [decoded, thumbnail] = await Promise.all([
        decoder.decodeAudioData(await file.arrayBuffer()),
        artwork(file),
      ]);
      if (token !== revision) return;
      // Send a separate downmix to the analyzer. Playback uses the full stereo buffer.
      const offline = new OfflineAudioContext(
        1,
        Math.ceil(decoded.duration * 30000),
        30000,
      );
      const mix = offline.createBufferSource();
      mix.buffer = decoded;
      mix.connect(offline.destination);
      mix.start();
      const mono = (await offline.startRendering()).getChannelData(0);
      if (token !== revision) return;
      art = thumbnail;
      buffer = decoded;
      samples = mono;
      duration = buffer.duration;
      // A stable local key avoids sending song names to the server.
      const hash = await crypto.subtle.digest(
        "SHA-256",
        new TextEncoder().encode(file.name + "|" + file.size),
      );
      if (token !== revision) return;
      trackKey = [...new Uint8Array(hash)]
        .map((v) => v.toString(16).padStart(2, "0"))
        .join("");
      analyse(mono);
    } else {
      art = "";
      trackKey = "demo";
      duration = info?.duration || 32;
    }
    artStatus();
    if (ready) socket.postMessage({ samples });
    seek.max = duration;
    configure();
    loading = false;
    start();
  } catch (error) {
    if (token === revision) {
      loading = false;
      tell("Could not decode · try MP3 or WAV");
    }
  }
}
function analyse(data) {
  // Estimate tempo by autocorrelation of positive changes in 10 ms RMS.
  const n = Math.min(12000, Math.floor(data.length / 300)),
    onsets = new Float32Array(n);
  let prev = 0,
    total = 0;
  for (let j = 0; j < n; j++) {
    let energy = 0;
    for (let i = 0; i < 300; i++) energy += data[j * 300 + i] ** 2;
    const rms = Math.sqrt(energy / 300);
    onsets[j] = Math.max(0, rms - prev);
    prev = rms;
    total += rms;
  }
  let best = 0;
  bpm = 120;
  if (n >= 800)
    for (let lag = 34; lag <= 90; lag++) {
      let score = 0;
      for (let i = lag; i < n; i++) score += onsets[i] * onsets[i - lag];
      if (score > best) {
        best = score;
        bpm = Math.round(6000 / lag);
      }
    }
  $("#energy").value = Math.min(
    100,
    Math.round((420 * total) / Math.max(1, n)),
  );
}
$("#file").onchange = (e) => {
  const first = files.length + 1;
  for (const f of e.target.files) {
    files.push(f);
    playlist.add(new Option(f.name));
  }
  e.target.value = "";
  if (files.length >= first) {
    playlist.selectedIndex = first;
    load();
  }
};
playlist.onchange = load;
async function demo() {
  const params = new URLSearchParams([
    ["bpm", 120],
    ...["genre", "energy", "mood"].map((id) => [id, $("#" + id).value]),
  ]);
  const next = await fetch("/director?" + params).then((r) => r.json());
  if (buffer || loading) return;
  info = next;
  duration = info.duration;
  seek.max = duration;
}
for (const id of [
  "genre",
  "energy",
  "mood",
  "power",
  "flash",
  "override",
  "color",
  "effect",
]) {
  $("#" + id).onchange = () => {
    if (id === "color") $("#override").checked = true;
    configure();
    if (!buffer && ["genre", "energy", "mood"].includes(id)) demo();
  };
}
$("#power").oninput = () => ($("#pct").value = $("#power").value + "%");
function display() {
  const rgb = frame.slice();
  // Shift only the rendered geometry: the four bars sit in the middle slots.
  const start = 3 * basePixels,
    shift = 3 * 2 * barPixels,
    bars = 3 * barCount * barPixels;
  rgb.copyWithin(start + shift, start, start + bars);
  rgb.fill(0, start, start + shift);
  rgb.fill(0, start + shift + bars);
  illuminate(rgb, 1);
}
let lastDraw = performance.now();
const clockText = $("#time"),
  meter = $("#meter div"),
  swatches = $("#swatches");
function draw() {
  requestAnimationFrame(draw);
  const now = performance.now();
  // Rehearsal drives the shared room while it is active.
  if (!live()) {
    lastDraw = now;
    return;
  }
  const t = time();
  let latest;
  while (queue.length && queue[0].at <= Math.round(t * 60))
    latest = queue.shift().bytes;
  if (latest) {
    frame = latest.slice(14, 14 + frameBytes);
    areas = latest.slice(14 + frameBytes);
    currentSection = ["normal", "quiet", "loud", "blackout"][latest[4]];
    const colors = [5, 8, 11].map(
      (i) => "rgb(" + latest.slice(i, i + 3).join(",") + ")",
    );
    swatches.style.background =
      "linear-gradient(90deg," + colors.join(",") + ")";
    if (ready)
      tell(
        "LedFx 2.2.1 · " +
          currentSection +
          " · " +
          (basePixels + barCount * barPixels) +
          " LEDs",
      );
    dirty = true;
  }
  if (ready && running && !loading && performance.now() - lastSignal > 3500)
    tell("Waiting for LedFx frames…");
  if (dirty) {
    display();
    dirty = false;
  }
  if (!remote || !seek.matches(":active")) seek.value = Math.min(t, duration);
  clockText.textContent = stamp(t) + " / " + stamp(duration);
  meter.style.width = samplePower * 100 + "%";
  drawRoom((now - lastDraw) / 1000, areas, 13);
  lastDraw = now;
}
// Leaving live pauses playback; coming back resumes it if it was playing.
let resume = true;
addEventListener("studio:mode", () => {
  if (live()) {
    setBars(barCount);
    dirty = true;
    if (resume) start();
  } else {
    resume = running || (remote && loading);
    pause();
  }
});
artStatus();
demo();
if (running) connect();
else tell("LedFx connects when the live room plays");
requestAnimationFrame(draw);
