import {
  rehearsalAudio,
  recordingAudio,
  findTracks,
  trackTimeline,
} from "./library.js";
import {
  compile,
  stateside,
  roomFrame,
  directorBrief,
  playgroundTimeline,
} from "./score.js";
import { compileShow, bakedShow, withSongData } from "./fx-show.js";
import { room as shared, mode } from "/stage.js";
const $ = (s) => document.querySelector(s);
const ctx = $("#map").getContext("2d");
// The room has eight couch bars; the plan and the 3D room both use them.
const bars = 8;
const active = () => mode() === "rehearse";
const seek = $("#r-seek"),
  editor = $("#editor"),
  status = $("#r-status");
let track,
  show,
  score,
  audio,
  playing = false,
  position = 0,
  origin = 0,
  last = -1;
// Program scores bake in a worker; the page's policy forbids eval. Keep the
// baked show with its score so switching versions does not bake again.
const isProgram = (plan) => typeof plan?.program === "string";
let baker,
  bakeCount = 0;
const bakes = new Map(),
  baked = new WeakMap();
function bake(timeline, plan) {
  const hit = baked.get(plan);
  if (hit?.timeline === timeline) return Promise.resolve(hit.show);
  if (!baker) {
    baker = new Worker("/fx-worker.js", { type: "module" });
    baker.onmessage = ({ data }) => {
      const job = bakes.get(data.id);
      bakes.delete(data.id);
      if (data.error) job?.reject(new Error(data.error));
      else job?.resolve(bakedShow(data.meta, data.frames, job.timeline));
    };
    baker.onerror = (event) => {
      for (const job of bakes.values())
        job.reject(new Error(event.message || "The show renderer failed"));
      bakes.clear();
      baker = null;
    };
  }
  const id = ++bakeCount;
  return new Promise((resolve, reject) => {
    bakes.set(id, { resolve, reject, timeline });
    baker.postMessage({
      id,
      program: plan.program,
      timeline: withSongData(timeline, plan),
      bars,
    });
  }).then((result) => {
    baked.set(plan, { timeline, show: result });
    return result;
  });
}
// Check a score without rendering it.
function validate(timeline, plan) {
  if (isProgram(plan))
    compileShow(plan.program, withSongData(timeline, plan), { bars });
  else compile(timeline, plan, bars);
}
const time = () =>
  audio
    ? audio.currentTime
    : playing
      ? (performance.now() - origin) / 1000
      : position;
const stamp = (t) =>
  Math.floor(t / 60) + ":" + String(Math.floor(t % 60)).padStart(2, "0");

let room,
  visible = true;
shared.then(
  (ready) => {
    room = ready;
    if (show && active()) paint(time());
  },
  () => {
    visible = false;
    view.hidden = true;
    sync();
  },
);
const view = $("#view");
function sync() {
  $("#map").hidden = visible || !active();
  document.body.classList.toggle("plan", !visible);
  view.textContent = visible ? "Schematic" : "3D room";
  view.setAttribute("aria-pressed", String(!visible));
}
view.onclick = () => {
  visible = !visible;
  sync();
  if (show) paint(time());
};
sync();
const meters = document.querySelectorAll("#levels progress");
// Saturation outweighs brightness, so white flashes never set the accents.
function palette(rgb) {
  const third = Math.ceil(rgb.length / 9) * 3,
    found = [];
  for (let start = 0; start < rgb.length; start += third) {
    let best = 30,
      pick = null;
    for (let i = start; i < Math.min(rgb.length, start + third); i += 3) {
      const hi = Math.max(rgb[i], rgb[i + 1], rgb[i + 2]),
        v = hi - Math.min(rgb[i], rgb[i + 1], rgb[i + 2]) + hi / 4;
      if (v > best) [best, pick] = [v, i];
    }
    if (pick !== null)
      found.push("rgb(" + [...rgb.slice(pick, pick + 3)].join(",") + ")");
  }
  if (found.length)
    dispatchEvent(
      new CustomEvent("studio:palette", {
        detail: [0, 1, 2].map((i) => found[i % found.length]),
      }),
    );
}
function paint(t) {
  const { rgb, index, levels } = show.frame(t);
  meters.forEach((meter, i) => (meter.value = levels[i]));
  palette(rgb);
  if (last !== index) {
    last = index;
    const scene = show.scenes[index];
    $("#now").textContent =
      scene.name.replaceAll("_", " ") +
      " · " +
      (scene.motif
        ? scene.motif + " " + Math.round(scene.level * 100) + "% · Cue "
        : scene.on.join(" + ") + " " + scene.blend + " · Clip ") +
      (index + 1) +
      " of " +
      show.scenes.length;
    $("#layers").textContent = (scene.layers ?? [])
      .map((l) => l.target + " · " + l.signal + " " + l.effect)
      .join("   /   ");
    [...$("#r-cues").children].forEach((b, i) =>
      b.classList.toggle("active", i === index),
    );
  }
  seek.value = t;
  // The frame rate tells rendering lag apart from audio sync.
  $("#clock").textContent =
    stamp(t) +
    " / " +
    stamp(show.duration) +
    (playing ? " · " + Math.round(fps) + " fps" : "");
  if (room && visible) {
    room.setBars(bars);
    room.illuminate(roomFrame(rgb, bars), 1);
    return;
  }
  // Oblique room view. The two walls run across the screen, height lifts
  // the vertical bars off the couch wall. Keep every LED in score order.
  ctx.clearRect(0, 0, 1200, 600);
  ctx.textAlign = "center";
  ctx.font = "500 22px ui-monospace, Menlo, Consolas, monospace";
  ctx.letterSpacing = "5px";
  ctx.fillStyle = "#8b8f9c";
  const X = (x) => 855 + x * 154;
  const Y = (y, z) => 395 + z * 63 - y * 70;
  const rows = show.positions3d;
  const center = (a, b = a) => (rows.at(a)[0][0] + rows.at(b).at(-1)[0]) / 2;
  const pairs = [
    ["Windows", center(0, 1), bars + " couch bars", center(2, -3)],
    ["Dining", center(-2), "Counter", center(-1)],
  ];
  ctx.setLineDash([2, 8]);
  ctx.lineWidth = 2;
  ctx.strokeStyle = "#3a3d48";
  for (const [far, a, near, b] of pairs) {
    ctx.fillText(far.toUpperCase(), X(a), 57);
    ctx.fillText(near.toUpperCase(), X(b), 520);
    ctx.beginPath();
    ctx.moveTo(X(a), 145);
    ctx.lineTo(X(b), 305);
    ctx.stroke();
  }
  ctx.setLineDash([]);
  let p = 0;
  for (const points of show.positions3d) {
    ctx.beginPath();
    for (const [x, y, z] of points) ctx.lineTo(X(x), Y(y, z));
    ctx.lineWidth = 18;
    ctx.lineCap = "square";
    ctx.strokeStyle = "#1b1d24";
    ctx.stroke();
    for (const [x, y, z] of points) {
      ctx.fillStyle = ctx.shadowColor =
        "rgb(" + rgb[p++] + "," + rgb[p++] + "," + rgb[p++] + ")";
      ctx.shadowBlur = 10;
      ctx.fillRect(X(x) - 5.5, Y(y, z) - 5.5, 11, 11);
    }
    ctx.shadowBlur = 0;
  }
}
function stop() {
  position = Math.min(time(), show.duration);
  playing = false;
  audio?.pause();
  $("#r-play").textContent = "Play";
  paint(position);
}
function jump(t) {
  position = t;
  origin = performance.now() - t * 1000;
  if (audio) audio.currentTime = t;
  paint(t);
}
const recordings = new Map([
  ["stateside", ["Stateside", "PinkPantheress"]],
  ["reminder", ["Reminder", "The Weeknd"]],
]);
const listen = $("#listen");
let pairing = 0,
  loading;
function ready() {
  loading = null;
  $("#r-play").disabled = listen.disabled = false;
  listen.hidden = !recordings.has(song.value);
}
function silent() {
  pairing++;
  loading?.abort();
  ready();
  stop();
  audio?.close();
  audio = null;
  $("#silent").hidden = true;
  status.textContent = "Silent preview · Audio stays in this tab.";
}
let installing = 0;
async function install(data, plan, compare = false) {
  const request = ++installing;
  let candidate;
  if (isProgram(plan)) {
    const before = status.textContent;
    $("#r-play").disabled = true;
    status.textContent = "Rendering " + (plan.title ?? "show") + "…";
    try {
      candidate = await bake(data, plan);
    } finally {
      if (request === installing) {
        $("#r-play").disabled = !!loading;
        status.textContent = before;
      }
    }
    if (request !== installing) return;
  } else candidate = compile(data, plan, bars);
  if (show && !compare) stop();
  if (track !== data) {
    if (show) silent();
    position = 0;
  }
  track = data;
  score = plan;
  show = candidate;
  last = -1;
  seek.max = show.duration;
  $("#title").textContent = plan.title ?? show.title;
  $("#concept").textContent = plan.concept || "";
  $("#concept").hidden = !!trial || !plan.concept;
  editor.value = isProgram(plan)
    ? plan.program
    : JSON.stringify(plan, null, 2);
  $("#r-cues").replaceChildren(
    ...show.scenes.map((s) => {
      const b = document.createElement("button");
      b.textContent = stamp(s.start) + " · " + s.name.replaceAll("_", " ");
      b.onclick = () => jump(s.start);
      return b;
    }),
  );
  paint(time());
}
const dark = new Uint8Array(17);
let lastTick = performance.now(),
  fps = 60;
function tick(now) {
  requestAnimationFrame(tick);
  const dt = (now - lastTick) / 1000;
  lastTick = now;
  if (dt > 0) fps += (1 / dt - fps) * 0.05;
  if (!active()) return;
  if (playing) {
    const t = time();
    if (t >= show.duration || audio?.ended) stop();
    else paint(t);
  }
  if (visible && room) room.draw(dt, dark, 1);
}
// The live room pauses while rehearsing and the other way round.
addEventListener("studio:mode", () => {
  sync();
  if (!show) return;
  if (active()) paint(time());
  else if (playing) stop();
});
$("#r-play").onclick = async () => {
  if (!show) return;
  if (playing) return stop();
  if (position >= show.duration || audio?.ended) jump(0);
  origin = performance.now() - position * 1000;
  playing = true;
  $("#r-play").textContent = "Pause";
  const request = pairing;
  try {
    await audio?.play();
  } catch (error) {
    if (request !== pairing || !playing) return;
    stop();
    status.textContent = error.message;
    if (error.name === "NotAllowedError")
      status.textContent = "Audio ready · Press Play.";
  }
};
seek.oninput = () => jump(+seek.value);
$("#silent").onclick = silent;
$("#audio").onchange = (e) => {
  const file = e.target.files[0];
  if (!file) return;
  silent();
  e.target.value = "";
  pair(file, file.name + " · Local audio", false);
};
listen.onclick = async () => {
  const recording = recordings.get(song.value);
  if (!recording || !show) return;
  silent();
  const request = pairing;
  loading = new AbortController();
  $("#r-play").disabled = listen.disabled = true;
  status.textContent = "Loading " + recording[0] + " from Music Assistant…";
  try {
    const file =
      song.value === "library"
        ? await recordingAudio(
            library.get("library").audioId,
            show.duration,
            loading.signal,
          )
        : await rehearsalAudio(...recording, show.duration, loading.signal);
    if (request === pairing)
      pair(file, recording.join(" · ") + " · Music Assistant", true);
  } catch (error) {
    if (request !== pairing) return;
    ready();
    status.textContent = error.message + ". Retry or pair local audio.";
  }
};
// Plays a decoded recording on the Web Audio clock. currentTime is the
// position being heard now, output latency included, so the lights follow
// the speakers smoothly instead of the media element's coarse clock.
async function decodedPlayer(file) {
  const ctx = new AudioContext();
  let buffer;
  try {
    buffer = await ctx.decodeAudioData(await file.arrayBuffer());
  } catch (error) {
    ctx.close();
    throw error;
  }
  let source = null,
    offset = 0,
    startedAt = 0,
    running = false;
  // The context time leaving the speakers now.
  const heard = () => {
    const stamp = ctx.getOutputTimestamp?.();
    if (stamp?.contextTime > 0)
      return stamp.contextTime + (performance.now() - stamp.performanceTime) / 1000;
    return ctx.currentTime - (ctx.outputLatency || ctx.baseLatency || 0);
  };
  const position = () =>
    running
      ? Math.min(buffer.duration, offset + Math.max(0, heard() - startedAt))
      : offset;
  return {
    duration: buffer.duration,
    get currentTime() {
      return position();
    },
    set currentTime(t) {
      const was = running;
      if (was) this.pause();
      offset = Math.max(0, Math.min(t, buffer.duration));
      if (was) this.play();
    },
    get ended() {
      return position() >= buffer.duration;
    },
    async play() {
      await ctx.resume();
      if (running) return;
      source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(ctx.destination);
      startedAt = ctx.currentTime;
      source.start(startedAt, offset);
      running = true;
    },
    pause() {
      if (!running) return;
      offset = position();
      source.stop();
      source.disconnect();
      source = null;
      running = false;
    },
    close() {
      this.pause();
      ctx.close();
    },
  };
}
async function pair(file, label, autoplay) {
  const request = pairing;
  let player;
  try {
    player = await decodedPlayer(file);
  } catch {
    if (request !== pairing) return;
    silent();
    status.textContent = "Cannot decode recording.";
    return;
  }
  if (request !== pairing) return player.close();
  ready();
  if (Math.abs(player.duration - show.duration) > 0.75) {
    player.close();
    status.textContent =
      "Duration mismatch. Choose a recording of " + show.duration + " seconds.";
    return;
  }
  stop();
  audio = player;
  $("#silent").hidden = false;
  player.currentTime = position;
  status.textContent = label;
  if (autoplay) {
    listen.hidden = true;
    $("#r-play").click();
  }
}
async function edit(action) {
  try {
    await action();
    $("#error").textContent = "";
  } catch (error) {
    $("#error").textContent = error.message;
  }
}
// The editor holds a cue score as JSON or a program as its source.
const edited = () =>
  editor.value.trimStart().startsWith("{")
    ? JSON.parse(editor.value)
    : { program: editor.value };
$("#apply").onclick = () => edit(() => custom(edited()));
$("#save").onclick = () => save(false);
$("#bundle").onclick = () => save(true);
function save(includeTimeline) {
  edit(() => {
    const plan = edited();
    validate(track, plan);
    const { version, duration, beats, stems, sections, drops } = track;
    // Served event streams travel with the timeline so agents can use them.
    const { events, signals } = track;
    const data = includeTimeline
      ? JSON.stringify(
          {
            timeline: {
              version,
              duration,
              beats,
              stems,
              sections,
              drops,
              ...(events ? { events } : {}),
              ...(signals ? { signals } : {}),
            },
            score: plan,
            audioSha256: library.get(song.value).audioSha256,
          },
          null,
          2,
        )
      : JSON.stringify(plan, null, 2);
    download(data, includeTimeline ? "show.json" : "score.json");
  });
}
$("#brief").onclick = () =>
  edit(() => {
    const title = song.selectedOptions[0].text;
    download(
      JSON.stringify(directorBrief(track, title, bars)),
      "director-brief.json",
    );
  });
function download(data, name) {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(
    new Blob([data], { type: "application/json" }),
  );
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
const song = $("#song"),
  version = $("#version");
const library = new Map();
let libraryScores = {};
// Library scores are keyed by the canonical timeline, as in room-show.mjs.
async function timelineKey(data) {
  const { version, duration, beats, stems, sections, drops } = data;
  const bytes = new TextEncoder().encode(
    JSON.stringify({ version, duration, beats, stems, sections, drops }),
  );
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(hash), (x) =>
    x.toString(16).padStart(2, "0"),
  ).join("");
}
function rules(data, title) {
  const cues = [{ name: "Opening", beat: null, motif: "drift", level: 0.4 }];
  for (const s of data.sections) {
    const beat = data.beats.findIndex(
      (t) => t > 0 && t >= s.start - 0.05 && t < data.duration,
    );
    if (beat < 0 || beat <= (cues.at(-1).beat ?? -1) || s.label === "start")
      continue;
    const chorus = s.label === "chorus";
    cues.push({
      name: s.label,
      beat,
      motif: chorus ? "bloom" : s.label === "verse" ? "voice" : "tide",
      level: chorus ? 0.8 : 0.5,
    });
  }
  return { title, palette: stateside.palette, cues };
}

function register(id, timeline, plan, label, alternatives = {}, audioSha256) {
  const versions = new Map([[label, plan], ...Object.entries(alternatives)]);
  if (label !== "Section rules")
    versions.set("Section rules", rules(timeline, plan.title));
  for (const variant of versions.values()) validate(timeline, variant);
  library.set(id, { timeline, versions, audioSha256 });
  const option = new Option(plan.title, id);
  song.querySelector('[value="' + id + '"]')?.remove();
  song.add(option);
}
// Both variants share a timeline. Keep the audio element and playhead alive.
let trial;
const names = { grid: "Timeline AI", context: "Context AI" };
function audition(side) {
  const { versions } = library.get(song.value);
  install(track, versions.get(trial[side]), true).catch(report);
  for (const label of ["A", "B"])
    $("#" + label.toLowerCase()).setAttribute(
      "aria-pressed",
      String(label === side),
    );
  if (side === "B") {
    $("#pick").disabled = false;
    $("#pick").options[0].text = "Choose a preference";
  }
  trial.current = side;
}
function setBlind(active) {
  $("#trial").hidden = !active;
  song.disabled = active;
  $("#compare-agent").hidden =
    active || !library.get(song.value).versions.has("Codex");
  for (const selector of [
    "#version",
    "#blind",
    "#now",
    "#layers",
    "#r-cues",
    "#tools-open",
    "#catalog",
  ])
    $(selector).hidden = active;
}
$("#blind").onclick = () => compare(names.grid);
$("#compare-agent").onclick = () => compare("Codex");
function compare(challenger) {
  cancelLookup();
  const [A, B] =
    Math.random() < 0.5
      ? [challenger, names.context]
      : [names.context, challenger];
  trial = { A, B, challenger };
  $("#result").hidden = true;
  $("#pick").value = "";
  $("#pick").options[0].text = "Try both shows";
  $("#pick").disabled = $("#reveal").disabled = true;
  setBlind(true);
  audition("A");
}
$("#a").onclick = () => audition("A");
$("#b").onclick = () => audition("B");
$("#pick").onchange = () => ($("#reveal").disabled = !$("#pick").value);
function finish(reveal) {
  if (reveal) {
    const choice = $("#pick").value;
    version.value = trial[choice] ?? trial[trial.current];
    $("#result").textContent =
      "A · " +
      trial.A +
      "   /   B · " +
      trial.B +
      (choice === "tie" ? "   —   Tie" : "   —   You chose " + choice) +
      (trial.challenger === "Codex"
        ? ". Both used the same interpretations. Codex also designed an effect and revised the score from previews."
        : ". Context AI also received music critics’ interpretations.");
    $("#result").hidden = false;
  }
  trial = null;
  setBlind(false);
  version.onchange();
}
$("#cancel").onclick = () => finish(false);
$("#reveal").onclick = () => finish(true);
function select(id) {
  cancelLookup();
  $("#result").hidden = true;
  $("#blind").hidden = !library.get(id).versions.has(names.grid);
  $("#compare-agent").hidden = !library.get(id).versions.has("Codex");
  const { timeline, versions } = library.get(id);
  song.value = id;
  listen.hidden = !recordings.has(id);
  version.replaceChildren(
    ...[...versions.keys()].map((label) => new Option(label, label)),
  );
  install(timeline, versions.get(version.value)).catch(report);
}
function report(error) {
  status.textContent = error.message;
}
async function custom(plan) {
  await install(track, plan);
  const { versions } = library.get(song.value);
  if (!versions.has("Edited")) version.add(new Option("Edited", "Edited"));
  versions.set("Edited", plan);
  version.value = "Edited";
}
// The playground keeps one synthetic clock so edits keep the playhead.
const playground = playgroundTimeline();
$("#effect-form").onsubmit = (event) => {
  event.preventDefault();
  const value = (k) => $("#pg-" + k).value;
  const layer = {
    target: value("target"),
    signal: "other",
    effect: value("effect"),
    axis: value("axis"),
    origin: value("origin"),
    width: +value("width"),
    offset: +value("offset"),
    beats: +value("beats"),
    reverse: $("#pg-reverse").checked,
    color: 2,
    gain: 1,
  };
  const layers = [layer];
  if ($("#pg-answer").checked)
    layers.push({
      ...layer,
      offset: (layer.offset + 0.5) % 1,
      reverse: !layer.reverse,
      color: 1,
    });
  const plan = {
    title: "Spatial playground",
    palette: stateside.palette,
    cues: [
      {
        beat: null,
        name: value("target") + " " + value("effect") + " " + value("axis"),
        motif: value("motif"),
        level: 0.9,
        layers,
      },
    ],
  };
  try {
    compile(playground, plan);
    $("#pg-error").textContent = "";
  } catch (error) {
    $("#pg-error").textContent = error.message;
    return;
  }
  library.set("playground", {
    timeline: playground,
    versions: new Map([["Playground", plan]]),
  });
  if (!song.querySelector('[value="playground"]'))
    song.add(new Option("Spatial playground", "playground"));
  select("playground");
  tools.close();
  if (!playing) $("#r-play").click();
};
const progress = $("#progress"),
  tracks = $("#tracks"),
  more = $("#r-more"),
  abort = $("#abort");
let lookup, timer, query;
function cancelLookup() {
  lookup?.abort();
  clearTimeout(timer);
  lookup = null;
  abort.hidden = true;
  progress.textContent = "";
}
abort.onclick = cancelLookup;
async function browse(offset) {
  cancelLookup();
  if (!offset) {
    tracks.replaceChildren();
    query = $("#r-query").value.trim();
    if (!query) return;
  }
  lookup = new AbortController();
  const { signal } = lookup;
  more.hidden = true;
  progress.textContent = "Searching…";
  try {
    const data = await findTracks(query, offset, signal);
    if (signal.aborted) return;
    for (const item of data.items) {
      const b = document.createElement("button");
      b.textContent = [item.name, item.artist, stamp(item.duration)].join(
        " · ",
      );
      b.onclick = () => prepareTrack(item);
      tracks.append(b);
    }
    more.hidden = !data.more;
    more.onclick = () => browse(offset + 50);
    progress.textContent = tracks.childElementCount
      ? "Select a track"
      : "No local matches";
  } catch {
    if (!signal.aborted) progress.textContent = "Search failed. Try again.";
  }
}
$("#r-search").onsubmit = (e) => {
  e.preventDefault();
  browse(0);
};
async function prepareTrack(item) {
  cancelLookup();
  lookup = new AbortController();
  const { signal } = lookup;
  abort.hidden = false;
  progress.textContent = "Checking analysis…";
  const title = [item.name, item.artist].filter(Boolean).join(" · ");
  const deadline = Date.now() + 10 * 60 * 1000;
  async function check() {
    try {
      const result = await trackTimeline(item.id, signal);
      if (signal.aborted) return;
      if (result.status === "queued") {
        if (Date.now() >= deadline)
          throw Error("Analysis is still pending. Check again later.");
        progress.textContent = "Waiting for analysis of " + title + "…";
        timer = setTimeout(check, 15000);
        return;
      }
      if (result.status !== "ready")
        throw Error("Local recording unavailable.");
      const data = result.timeline;
      const id = await timelineKey(data);
      if (signal.aborted) return;
      let authored = libraryScores[id];
      // Another copy of a published recording plays the show on its own analysis.
      if (authored?.alias) authored = libraryScores[authored.alias];
      const base = authored?.timeline ?? data;
      register(
        "library",
        base,
        rules(base, title),
        "Section rules",
        authored ? { "Agent production": authored } : {},
      );

      library.get("library").audioId = result.audio;
      recordings.set("library", [item.name, item.artist]);
      select("library");
      if (authored) {
        $("#version").value = "Agent production";
        $("#version").onchange();
      }
      $("#catalog").open = false;
      status.textContent =
        (authored ? "Agent production ready" : "Section draft ready") +
        " · Play with Music Assistant or save a director brief from Score tools.";
    } catch (error) {
      if (signal.aborted) return;
      cancelLookup();
      progress.textContent =
        error.message + " Try another track or search again.";
    }
  }
  await check();
}
song.onchange = () => select(song.value);
version.onchange = () =>
  install(
    track,
    library.get(song.value).versions.get(version.value),
    true,
  ).catch(report);
for (const id of ["open", "timeline"])
  $("#" + id).onchange = (e) =>
    edit(async () => {
      const file = e.target.files[0];
      e.target.value = "";
      if (!file) return;
      if (file.size > 2000000) throw new Error("File too large");
      const data = JSON.parse(await file.text());
      if (id === "timeline")
        register("import", data, rules(data, file.name), "Section rules");
      else if (data.timeline && data.score)
        register(
          "import",
          data.timeline,
          data.score,
          "Imported show",
          {},
          data.audioSha256,
        );
      else return custom(data);
      select("import");
    });
const tools = $("#tools");
$("#tools-open").onclick = () => tools.showModal();
$("#tools-close").onclick = () => tools.close();
tools.onclick = (e) => e.target === tools && tools.close();
for (const tab of tools.querySelectorAll("[role=tab]"))
  tab.onclick = () => {
    for (const other of tools.querySelectorAll("[role=tab]"))
      other.setAttribute("aria-selected", String(other === tab));
    for (const panel of tools.querySelectorAll("section[data-tab]"))
      panel.hidden = panel.dataset.tab !== tab.dataset.tab;
  };
try {
  const [data, examples, programs] = await Promise.all([
    ...["stateside", "shows"].map(async (name) =>
      (await fetch("/" + name + ".json")).json(),
    ),
    fetch("/programs.json").then((r) => r.json()),
  ]);
  // Published programs replace cue scores for the same recording.
  libraryScores = { ...examples.libraryScores, ...programs };
  function pair(id) {
    const { grid, context } = examples.pairs[id];
    return { [names.grid]: grid, [names.context]: context };
  }
  // Arrivals is the library score for this exact analysis, so the room
  // player finds the same show when Stateside plays.
  const key = await timelineKey(data);
  const spatial = examples.libraryScores[key];
  // The default is the published effect-language production.
  register("stateside", data, programs[key] ?? spatial, "Effect language", {
    "Spatial AI": spatial,
    "Layered AI": examples.layered.stateside,
    ...pair("stateside"),
    Original: stateside,
    "Local AI": examples.stateside,
  });
  register(
    "reminder",
    examples.reminder.timeline,
    examples.layered.reminder,
    "Layered AI",
    {
      ...pair("reminder"),
      Codex: examples.agent.reminder,
      "Local AI": examples.reminder.score,
    },
  );
  select("stateside");
  song.disabled = version.disabled = false;
  requestAnimationFrame(tick);
} catch (error) {
  status.textContent = error.message;
}

