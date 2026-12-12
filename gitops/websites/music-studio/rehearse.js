import { compile, stateside } from "./score.js";
const $ = (s) => document.querySelector(s);
const ctx = $("canvas").getContext("2d");
const seek = $("#seek"),
  editor = $("#editor"),
  status = $("#status");
let track,
  show,
  score,
  audio,
  playing = false,
  position = 0,
  origin = 0,
  last = -1;
const time = () =>
  audio
    ? audio.currentTime
    : playing
      ? (performance.now() - origin) / 1000
      : position;
const stamp = (t) =>
  Math.floor(t / 60) + ":" + String(Math.floor(t % 60)).padStart(2, "0");

function paint(t) {
  const { rgb, index } = show.frame(t);
  if (last !== index) {
    last = index;
    $("#now").textContent =
      show.scenes[index].name +
      " · Cue " +
      (index + 1) +
      " of " +
      show.scenes.length;
    [...$("#cues").children].forEach((b, i) =>
      b.classList.toggle("active", i === index),
    );
  }
  ctx.clearRect(0, 0, 1200, 420);
  ctx.textAlign = "center";
  ctx.font = "20px system-ui";
  let p = 0;
  show.fixtures.forEach(([name, count, offset, bar], i) => {
    const x = bar ? 600 + offset * 588 : i < 2 ? 55 : 938;
    const y = bar ? 360 : i % 2 ? 285 : 142;
    ctx.fillStyle = "#b8b6cb";
    ctx.fillText(name, bar ? x : x + 105, bar ? 64 : y - 38);
    const step = bar ? 260 / (count - 1) : 210 / count;
    for (let j = 0; j < count; j++) {
      ctx.fillStyle = ctx.shadowColor =
        "rgb(" + rgb[p++] + "," + rgb[p++] + "," + rgb[p++] + ")";
      ctx.shadowBlur = bar ? 16 : 6;
      ctx.fillRect(
        bar ? x - 10 : x + step * j,
        bar ? y - j * step : y,
        bar ? 20 : step + 0.3,
        bar ? step - 0.8 : 12,
      );
    }
    ctx.shadowBlur = 0;
  });
  seek.value = t;
  $("#clock").textContent = stamp(t) + " / " + stamp(show.duration);
}
function stop() {
  position = Math.min(time(), show.duration);
  playing = false;
  audio?.pause();
  $("#play").textContent = "Play";
  paint(position);
}
function jump(t) {
  position = t;
  origin = performance.now() - t * 1000;
  if (audio) audio.currentTime = t;
  paint(t);
}
let pairing = 0;
function silent() {
  pairing++;
  stop();
  if (audio) URL.revokeObjectURL(audio.src);
  audio = null;
  status.textContent = "Silent preview · Audio stays in this tab.";
}
function install(data, plan) {
  const candidate = compile(data, plan, +$("#bars").value);
  if (show) stop();
  if (track !== data) {
    if (show) silent();
    position = 0;
  }
  track = data;
  score = plan;
  show = candidate;
  last = -1;
  seek.max = show.duration;
  $("#title").textContent = plan.title;
  editor.value = JSON.stringify(plan, null, 2);
  $("#cues").replaceChildren(
    ...show.scenes.map((s) => {
      const b = document.createElement("button");
      b.textContent = stamp(s.start) + " · " + s.name;
      b.onclick = () => jump(s.start);
      return b;
    }),
  );
  paint(position);
}
$("#bars").onchange = () => {
  if (!show) return;
  show = compile(track, score, +$("#bars").value);
  paint(time());
};
function tick() {
  if (playing) {
    const t = time();
    if (t >= show.duration || audio?.ended) stop();
    else paint(t);
  }
  requestAnimationFrame(tick);
}
$("#play").onclick = async () => {
  if (!show) return;
  if (playing) return stop();
  if (position >= show.duration || audio?.ended) jump(0);
  origin = performance.now() - position * 1000;
  playing = true;
  $("#play").textContent = "Pause";
  try {
    await audio?.play();
  } catch (error) {
    stop();
    status.textContent = error.message;
  }
};
seek.oninput = () => jump(+seek.value);
$("#silent").onclick = silent;
$("#audio").onchange = (e) => {
  const file = e.target.files[0];
  if (!file) return;
  silent();
  e.target.value = "";
  const request = pairing;
  const player = new Audio(URL.createObjectURL(file));
  player.onloadedmetadata = () => {
    if (request !== pairing) return URL.revokeObjectURL(player.src);
    if (
      !Number.isFinite(player.duration) ||
      Math.abs(player.duration - show.duration) > 0.75
    ) {
      URL.revokeObjectURL(player.src);
      status.textContent =
        "Duration mismatch. Choose a recording of " +
        show.duration +
        " seconds.";
      return;
    }
    stop();
    audio = player;
    player.currentTime = position;
    status.textContent = file.name + " · Local audio";
  };
  player.onerror = () => {
    URL.revokeObjectURL(player.src);
    if (request === pairing) status.textContent = "Cannot decode recording.";
  };
};
async function edit(action) {
  try {
    await action();
    $("#error").textContent = "";
  } catch (error) {
    $("#error").textContent = error.message;
  }
}
$("#apply").onclick = () =>
  edit(() => install(track, JSON.parse(editor.value)));
$("#save").onclick = () =>
  edit(() => {
    const plan = JSON.parse(editor.value);
    compile(track, plan);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(
      new Blob([editor.value], { type: "application/json" }),
    );
    link.download = "score.json";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  });
for (const id of ["open", "timeline"])
  $("#" + id).onchange = (e) =>
    edit(async () => {
      const file = e.target.files[0];
      e.target.value = "";
      if (!file) return;
      if (file.size > 2000000) throw new Error("File too large");
      const data = JSON.parse(await file.text());
      if (id === "open") install(track, data);
      else {
        const cues = [
          { name: "Opening", beat: null, motif: "drift", level: 0.4 },
        ];
        for (const s of data.sections) {
          const beat = data.beats.findIndex(
            (t) => t > 0 && t >= s.start - 0.05,
          );
          if (
            beat < 0 ||
            beat <= (cues.at(-1).beat ?? -1) ||
            s.label === "start"
          )
            continue;
          const chorus = s.label === "chorus";
          cues.push({
            name: s.label,
            beat,
            motif: chorus ? "bloom" : s.label === "verse" ? "voice" : "tide",
            level: chorus ? 0.8 : 0.5,
          });
        }
        install(data, { title: file.name, palette: stateside.palette, cues });
      }
    });
try {
  install(await (await fetch("/stateside.json")).json(), stateside);
  tick();
} catch (error) {
  status.textContent = error.message;
}
