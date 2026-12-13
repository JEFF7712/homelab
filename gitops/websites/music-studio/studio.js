import { installLibrary, audioBlocks, decodeBlock } from "/library.js";
import { installWalk } from "/walk.js";
import { installLighting } from "/light.js";
import * as T from "/three.js";
const { OrbitControls, RoundedBoxGeometry } = T;
const scan = await fetch("/room.json").then((r) => r.json());
const $ = (s) => document.querySelector(s),
  main = $("main"),
  scene = new T.Scene(),
  cam = new T.PerspectiveCamera(71, 1, 0.02, 80),
  r = new T.WebGLRenderer({ antialias: true, preserveDrawingBuffer: false });
main.append(r.domElement);
r.setClearColor(0x12141e);
let orbit = new OrbitControls(cam, r.domElement);
function resize() {
  let w = main.clientWidth,
    h = main.clientHeight;
  const scale = $("#scale").value;
  r.setPixelRatio(
    scale === "auto"
      ? Math.min(devicePixelRatio, Math.sqrt(2600000 / (w * h)))
      : scale === "native"
        ? devicePixelRatio
        : +scale,
  );
  r.setSize(w, h);
  cam.aspect = w / h;
  cam.fov = (2 * Math.atan(0.714 / Math.min(1, cam.aspect)) * 180) / Math.PI;
  cam.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(main);
$("#scale").onchange = resize;
let mat = (c) => new T.MeshLambertMaterial({ color: c, side: T.DoubleSide });
function add(g, c, x = 0, y = 0, z = 0) {
  let m = new T.Mesh(g, c.isMaterial ? c : mat(c));
  m.position.set(x, y, z);
  m.receiveShadow = true;
  m.castShadow = true;
  scene.add(m);
  return m;
}
function box(x, y, z, w, h, d, c, b = 0) {
  return add(
    b ? new RoundedBoxGeometry(w, h, d, 2, b) : new T.BoxGeometry(w, h, d),
    c,
    x,
    y,
    z,
  );
}
function disk(x, y, z, a, h, c) {
  return add(new T.CylinderGeometry(a, a, h, 48), c, x, y, z);
}
const wood = 0x946445,
  ink = 0x20212a,
  cream = 0xeee6df;
let door;
for (let [k, [v, i]] of Object.entries(scan)) {
  let g = new T.BufferGeometry();
  g.setAttribute("position", new T.Float32BufferAttribute(v.flat(), 3));
  g.setIndex(i);
  g.computeVertexNormals();
  g.computeBoundingBox();
  if (k === "Door3") door = g.boundingBox;
  let { x, y, z } = g.boundingBox.getCenter(new T.Vector3()),
    { x: w, y: h, z: d } = g.boundingBox.getSize(new T.Vector3());
  if (
    /^(Wall|Floor|Storage|Refrigerator|Oven|Stove|Door[01245])/.test(k) &&
    k != "Storage4"
  )
    add(
      g,
      k.startsWith("Wall")
        ? cream
        : k == "Floor0"
          ? wood
          : k.startsWith("Door") || (k.startsWith("Storage") && k != "Storage9")
            ? wood
            : 0xdad5ce,
    );
  if (k.startsWith("Storage") && z > 3) {
    box(x, y, z - d / 2 - 0.01, w - 0.04, h - 0.04, 0.025, 0xb58761, 0.01);
    box(x + 0.1, y, z - d / 2 - 0.04, 0.14, 0.02, 0.03, ink);
  }
  if (k.startsWith("Window") || k == "Door3") {
    let side = d > w,
      L = side ? d : w;
    function frame(u, j, l, t, c, a = 0.09) {
      box(
        x + (side ? 0 : u),
        j,
        z + (side ? u : 0),
        side ? a : l,
        t,
        side ? l : a,
        c,
      );
    }
    frame(0, y, L, h, 0x101732, 0.025);
    for (let s of [-1, 1]) {
      frame((s * L) / 2, y, 0.04, h, wood);
      frame(0, y + (s * h) / 2, L + 0.08, 0.045, cream, 0.16);
    }
    if (k == "Door3") frame(0, y, 0.045, h, wood);
    else frame(0, y, L, 0.04, wood);
    for (let n = 0; n < 5; n++)
      frame(0, y + h / 2 - 0.04 * n, L, 0.028, cream, 0.12);
  }
}
const ceiling = box(-0.8, 2.54, 1.3, 9.5, 0.06, 7.8, cream);
box(-3.38, 0.009, -0.28, 2.87, 0.018, 2.43, 0x878293);
for (let i = 0; i < 20; i++)
  box(-3.38, 0.02, -1.45 + 0.12 * i, 2.8, 0.002, 0.013, 0xaaa7ae);
function couch(x, z, n, dir, c) {
  box(x, 0.23, z, n * 0.7 + 0.2, 0.32, 0.88, c, 0.07);
  box(x, 0.6, z + dir * 0.36, n * 0.7 + 0.2, 0.66, 0.2, c, 0.08);
  for (let i = 0; i < n; i++) {
    let u = x + 0.7 * (i - (n - 1) / 2);
    box(u, 0.445, z - dir * 0.08, 0.69, 0.16, 0.71, c, 0.065);
    box(u, 0.715, z + dir * 0.235, 0.69, 0.49, 0.2, c, 0.08).rotation.x =
      0.14 * dir;
  }
  for (let s of [-1, 1])
    box(x + s * (n * 0.35 + 0.06), 0.42, z, 0.15, 0.51, 0.9, c, 0.06);
}
couch(-3.69, 1.16, 3, 1, 0x294456);
couch(-2.66, -1.8, 2, -1, 0x91919d);
box(-1.84, 0.28, -0.69, 0.89, 0.45, 1.52, 0x91919d, 0.08);
box(-1.49, 0.66, -0.71, 0.2, 0.59, 1.81, 0x91919d, 0.08);
for (let x of [-3, -2.42])
  box(x, 0.72, -1.78, 0.42, 0.4, 0.18, 0xcb592b, 0.07).rotation.z = x + 2.8;
couch(-4.13, -1.81, 1, -1, 0xc4b5ad);
disk(-3.1, 0.46, -0.54, 0.49, 0.06, ink);
disk(-3.1, 0.23, -0.54, 0.09, 0.46, ink);
box(-5.22, 0.79, -0.88, 0.1, 0.63, 1.12, ink);
box(-5.16, 0.79, -0.88, 0.012, 0.58, 1.07, 0x0b101a);
for (let n = 0; n < 5; n++)
  box(-1.21, 0.09 + n * 0.445, -1.87, 0.73, 0.055, 0.68, ink);
for (let x of [-1.54, -0.88])
  for (let z of [-2.16, -1.58]) box(x, 0.93, z, 0.038, 1.85, 0.038, ink);
disk(0.71, 0.8, -1.14, 0.69, 0.065, wood);
disk(0.71, 0.39, -1.14, 0.13, 0.78, wood);
for (let i = 0; i < 4; i++) {
  let a = (i * Math.PI) / 2,
    x = 0.71 + 0.74 * Math.sin(a),
    z = -1.14 + 0.74 * Math.cos(a);
  disk(x, 0.44, z, 0.23, 0.07, wood);
  disk(x, 0.22, z, 0.06, 0.44, wood);
  box(
    x + 0.2 * Math.sin(a),
    0.7,
    z + 0.2 * Math.cos(a),
    0.42,
    0.51,
    0.05,
    wood,
  ).rotation.y = a;
}
box(0.58, 1.115, 1.64, 2.24, 0.055, 1.05, cream, 0.025);
disk(-5, 0.02, -1.88, 0.16, 0.04, ink);
disk(-5, 0.8, -1.88, 0.018, 1.6, ink);
let shade = disk(-5, 1.61, -1.88, 0.164, 0.25, cream);
function light(x, y, z, c, p, d) {
  let l = new T.PointLight(c, p, d);
  scene.add(l);
  l.position.set(x, y, z);
  return l;
}
let lamp = light(-4.96, 1.6, -1.8, 0xffdaa4, 1, 3),
  sky = new T.HemisphereLight(0xfffaff, 0xd6c5bb, 1);
scene.add(sky);
r.shadowMap.enabled = true;
r.shadowMap.type = T.PCFShadowMap;
lamp.castShadow = true;
lamp.shadow.mapSize.set(512, 512);
lamp.shadow.bias = -0.004;
lamp.shadow.normalBias = 0.022;
shade.castShadow = false;
r.shadowMap.autoUpdate = false;
r.shadowMap.needsUpdate = true;
const walk = installWalk(scene, cam, orbit, ceiling, r.domElement);
let views = {
  Windows: [-3.27, 1.28, 1.03, -3.27, 1.37, -2.2],
  Dining: [-0.24, 1.46, 0.94, -0.24, 1.33, -2.2],
  Lounge: [-0.55, 1.64, 0.41, -3.52, 1.19, -0.67],
  Kitchen: [0.35, 1.48, -0.62, 0.68, 1.22, 1.8],
  Bars: [-3.69, 1.38, -1.26, -3.69, 1.43, 1.65],
  Plan: [-0.81, 9, 1.41, -0.81, 0, 1.35],
};
for (let [name, v] of Object.entries(views)) {
  let b = document.createElement("button");
  $("nav").insertBefore(b, $("#walk"));
  b.textContent = name;
  b.onclick = () => {
    walk.leave();
    let old = $("nav .active");
    if (old) old.className = "";
    b.className = "active";
    cam.position.set(...v);
    orbit.target.set(...v.slice(3));
    orbit.update();
  };
  if (name == "Windows") b.click();
}
orbit.addEventListener(
  "change",
  () => (ceiling.visible = cam.position.y < 2.51),
);
let strips = [];
function strip(id, n, path) {
  let curve = new T.CurvePath();
  for (let i = 1; i < path.length; i++)
    curve.add(
      new T.LineCurve3(
        new T.Vector3(...path[i - 1]),
        new T.Vector3(...path[i]),
      ),
    );
  strips.push({ id, n, curve });
}
// The two window rails are level despite the scan's different frame heights.
const windowRail = 2.23;
function wallStrip(id, pixels, left, right, height) {
  strip(id, pixels, [
    [left, height, -2.164],
    [right, height, -2.164],
  ]);
}
wallStrip("left", 51, -4.55, -3.71, windowRail);
wallStrip("right", 52, -2.87, -1.99, windowRail);
wallStrip("dining", 119, door.min.x, door.max.x, door.max.y + 0.05);
strip("counter", 179, [
  [1.46, 1.091, 1.106],
  [-0.49, 1.091, 1.106],
  [-0.55, 1.091, 1.17],
  [-0.55, 1.091, 2.07],
]);
// Facing the couch (+Z), screen left is +X. Both halves of every
// daisy chain start at the bottom. The four-bar layout uses the centre slots.
const rails = [];
for (let i = 0; i < 8; i++) {
  const x = -3.69 + (3.5 - i) * 0.26;
  const housing = box(x, 1.73, 1.65, 0.018, 1, 0.02, ink);
  strip("bar" + i, 60, [
    [x, 1.23 + 1 / 120, 1.63],
    [x, 2.23 - 1 / 120, 1.63],
  ]);
  rails.push({ housing, strip: strips.at(-1) });
}
// Area order matches music_director.areas. The sign is a switched neon glow.
const fixtures = [];
function fixture(id, area, bulb, mesh, intensity) {
  fixtures.push({ id, area, bulb, mesh, intensity });
  if (mesh) mesh.castShadow = false;
}
fixture("lamp", 2, lamp, shade, 1.15);
for (const x of [0.05, 1.25]) {
  disk(x, 2.34, 1.72, 0.009, 0.34, ink);
  fixture(
    "kitchen",
    0,
    light(x, 2.13, 1.72, 0xffffff, 0, 3.3),
    disk(x, 2.16, 1.72, 0.112, 0.14, cream),
    1.7,
  );
}
disk(0.71, 2.28, -1.14, 0.012, 0.46, ink);
const bowl = disk(0.71, 2.035, -1.14, 0.225, 0.11, cream);
for (const x of [0.6, 0.82])
  fixture("table", 1, light(x, 2.02, -1.14, 0xffffff, 0, 3), bowl, 1.2);
fixture(
  "tulip",
  3,
  light(-5.17, 0.84, 0.74, 0xffffff, 0, 1.6),
  disk(-5.24, 0.79, 0.74, 0.082, 0.18, cream),
  0.48,
);
fixture(
  "apollo",
  4,
  light(-3.6, 2.36, -0.25, 0xffffff, 0, 3.7),
  box(-3.6, 2.49, -0.25, 1.9, 0.02, 0.035, cream),
  1.4,
);
fixture("sign", 5, light(-3.28, 1.61, -2.05, 0xff2386, 0, 1.5), null, 0.36);
let areas = new Uint8Array(17);
const target = new T.Color();
function roomLights(dt) {
  const follow = $("#follow").checked;
  for (const { id, area, bulb, mesh, intensity } of fixtures) {
    const enabled = $("#" + id).checked && (area !== 5 || areas[16]);
    const power = enabled ? (follow ? areas[15] / 100 : 1) : 0;
    if (area === 5) target.set(0xff2288);
    else if (follow)
      target
        .setRGB(...areas.slice(area * 3, area * 3 + 3))
        .multiplyScalar(1 / 255);
    else target.set(0xffd9aa);
    if (follow && area !== 5) target.convertSRGBToLinear();
    bulb.color.lerp(target, dt);
    bulb.intensity += (power * intensity - bulb.intensity) * dt;
    if (mesh)
      mesh.material.emissive
        .copy(bulb.color)
        .multiplyScalar(bulb.intensity * 2.6);
  }
}

const illuminate = installLighting(scene, strips);
const basePixels = 401,
  barPixels = 60,
  frameBytes = (basePixels + barPixels * rails.length) * 3;
const barGroup = {
  key: "bars",
  name: "Bars",
  start: basePixels,
  count: 240,
};
const outputs = [
  { key: "windows", name: "Windows", start: 0, count: 103 },
  { key: "dining", name: "Dining", start: 103, count: 119 },
  { key: "counter", name: "Counter", start: 222, count: 179 },
  barGroup,
];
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
let running = true,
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
let testing = false,
  lastSignal = 0,
  lastConfig = "",
  samplePower = 0;
const tell = (text) => ($("#status").textContent = text);
const clock = () => (buffer ? ctx.currentTime : performance.now() / 1000);
const time = () => (running ? Math.max(0, clock() - origin) : position);
const stamp = (t) =>
  Math.floor(t / 60) + ":" + String(Math.floor(t % 60)).padStart(2, "0");
for (const device of outputs) {
  const row = document.createElement("label");
  const toggle = document.createElement("input");
  toggle.type = "checkbox";
  toggle.checked = true;
  const select = document.createElement("select");
  select.setAttribute("aria-label", device.name + " effect");
  select.add(new Option("Auto", "auto"));
  select.add(new Option("Track Auto", "track"));
  const caption = document.createElement("span");
  caption.textContent = device.name + " · " + device.count;
  row.append(toggle, caption, select);
  const canvas = document.createElement("canvas");
  canvas.width = device.count;
  canvas.height = 1;
  const context = canvas.getContext("2d");
  Object.assign(device, {
    caption,
    canvas,
    select,
    toggle,
    context,
    line: context.createImageData(device.count, 1),
  });
  canvas.title = "Raw RGB in controller order · pixel 0 at left";
  $("#outputs").append(row, canvas);
  toggle.onchange = () => (dirty = true);
  select.onchange = () => configure();
}
const barControls = rails.map((_, i) => {
  const row = document.createElement("label"),
    caption = document.createElement("span"),
    select = document.createElement("select");
  select.add(new Option("Follow group", "group"));
  select.add(new Option("Off", "off"));
  select.add(new Option("Track Auto", "track"));
  select.onchange = () => configure();
  row.append(caption, select);
  $("#individual").append(row);
  return { row, caption, select };
});
function layout() {
  const count = +$("#layout").value;
  barGroup.count = count * barPixels;
  barGroup.caption.textContent = "Bars · " + barGroup.count;
  barGroup.canvas.width = barGroup.count;
  barGroup.line = barGroup.context.createImageData(barGroup.count, 1);
  $("#pixelCount").textContent = basePixels + barGroup.count;
  barControls.forEach(({ row, caption }, i) => {
    row.hidden = i >= count;
    const output = count === 4 ? i + 1 : Math.floor(i / 2) + 1;
    caption.textContent = "Bar " + (i + 1) + " · Out " + output;
  });
  rails.forEach(({ housing, strip }, i) => {
    const visible = count === 8 || (i >= 2 && i < 6);
    housing.visible = strip.core.visible = strip.glow.visible = visible;
  });
  if ($("#device").value === "3") $("#device").onchange();
  dirty = true;
  configure();
}
$("#layout").onchange = layout;
layout();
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
const pins = new Map();
let art = "";
function pinStatus() {
  $("#pin").disabled = !buffer;
  $("#unpin").disabled = !buffer || !pins.has(trackKey);
  $("#artStatus").textContent =
    (art ? "Cover palette" : "Genre palette") +
    " · " +
    (pins.has(trackKey) ? "Look pinned in this tab" : "Pins stay in this tab");
}
$("#pin").onclick = () => {
  pins.set(trackKey, controls());
  pinStatus();
};
$("#unpin").onclick = () => {
  pins.delete(trackKey);
  pinStatus();
};
function restorePin() {
  const pin = pins.get(trackKey);
  if (pin) {
    $("#flash").checked = pin.flash;
    for (const key of ["genre", "bpm", "energy", "mood", "power"])
      $("#" + key).value = pin[key];
    $("#tempo").value = pin.bpm;
    $("#pct").value = pin.power + "%";
    $("#override").checked = !!pin.color;
    if (pin.color) $("#color").value = pin.color;
    for (const d of outputs) d.select.value = pin.effects[d.key];
    barControls.forEach(
      ({ select }, i) => (select.value = pin.bars[i] ?? "group"),
    );
  }
  pinStatus();
}

function controls() {
  return {
    genre: $("#genre").value,
    bpm: +$("#bpm").value,
    mood: +$("#mood").value,
    energy: +$("#energy").value,
    key: trackKey,
    art,
    power: +$("#power").value,
    flash: $("#flash").checked,
    color: $("#override").checked ? $("#color").value : "",
    section: buffer
      ? $("#section").value
      : activeCue?.name === "build"
        ? "intro"
        : activeCue?.name === "drop"
          ? "chorus"
          : activeCue?.name || "",
    bars: barControls
      .slice(0, +$("#layout").value)
      .map(({ select }) => select.value),
    effects: Object.fromEntries(outputs.map((d) => [d.key, d.select.value])),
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
      for (const { select } of [...outputs, ...barControls])
        if (select.length <= 3)
          for (const name of data.effects)
            select.add(new Option(label(name), name));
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
      [...$("#cues").children].forEach((b) =>
        b.classList.toggle("active", cue.name === b.textContent),
      );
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
    if (!begin && !pins.has(trackKey)) {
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
      [...$("#cues").children].forEach((b) =>
        b.classList.toggle("active", b.textContent === activeCue?.name),
      );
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
  $("#section").hidden = !file;
  $("#cues").hidden = !!file;
  $("#guide").textContent = file
    ? "Song sections follow LedFx loudness. Adjust the estimated tempo, genre and mood if needed."
    : "64-beat demo · synthesized input";
  $("#section").value = "";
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
    restorePin();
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
  let best = 0,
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
  $("#bpm").value = bpm;
  $("#tempo").value = bpm;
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
  const params = new URLSearchParams(
    ["genre", "bpm", "energy", "mood"].map((id) => [id, $("#" + id).value]),
  );
  const next = await fetch("/director?" + params).then((r) => r.json());
  if (buffer || loading) return;
  info = next;
  duration = info.duration;
  seek.max = duration;
  $("#cues").replaceChildren(
    ...info.cues.map((cue) => {
      const b = document.createElement("button");
      b.textContent = cue.name;
      b.onclick = () => seekTo(cue.time);
      return b;
    }),
  );
}
for (const label of ["intro", "verse", "chorus", "break", "bridge", "outro"])
  $("#section").add(new Option("Force " + label, label));
for (const id of [
  "genre",
  "bpm",
  "energy",
  "mood",
  "power",
  "flash",
  "override",
  "section",
  "color",
]) {
  $("#" + id).onchange = () => {
    if (id === "color") $("#override").checked = true;
    configure();
    if (!buffer && ["genre", "bpm", "energy", "mood"].includes(id)) demo();
  };
}
$("#power").oninput = () => ($("#pct").value = $("#power").value + "%");
$("#bpm").oninput = () => ($("#tempo").value = $("#bpm").value);
$("#drop").onclick = () => {
  if (!running) start();
  configure(true);
};
$("#indexes").onclick = () => {
  testing = !testing;
  $("#inspect").hidden = !testing;
  $("#indexes").classList.toggle("active", testing);
  dirty = true;
};
$("#device").onchange = () => {
  $("#index").max = outputs[+$("#device").value].count - 1;
  $("#index").value = 0;
  $("#index").oninput();
};
$("#index").oninput = () => {
  dirty = true;
  const i = +$("#index").value;
  $("#number").value =
    $("#device").value === "3"
      ? Math.floor(i / barPixels) + 1 + " / " + (i % barPixels)
      : i;
};
$("#exposure").oninput = () => (dirty = true);
function display() {
  const rgb = testing ? new Uint8Array(frameBytes) : frame.slice();
  if (testing) {
    const p = 3 * (outputs[+$("#device").value].start + +$("#index").value);
    rgb.fill(255, p, p + 3);
  }
  for (const { toggle, start, count, line, context } of outputs) {
    if (!toggle.checked && !testing)
      rgb.fill(0, 3 * start, 3 * (start + count));
    for (let i = 0; i < count; i++) {
      const k = 3 * (start + i);
      line.data.set(rgb.subarray(k, k + 3), i * 4);
      line.data[i * 4 + 3] = 255;
    }
    context.putImageData(line, 0, 0);
  }
  // Shift only the rendered geometry. The RGB monitor remains in wire order.
  if (barGroup.count === 240) {
    const start = 3 * basePixels,
      shift = 3 * 2 * barPixels;
    rgb.copyWithin(start + shift, start, start + 3 * barGroup.count);
    rgb.fill(0, start, start + shift);
    rgb.fill(0, start + shift + 3 * barGroup.count);
  }
  illuminate(rgb, +$("#exposure").value / 100);
}
let lastDraw = performance.now();
function draw() {
  requestAnimationFrame(draw);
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
    $("#swatches").style.background =
      "linear-gradient(90deg," + colors.join(",") + ")";
    if (ready)
      tell(
        "LedFx 2.2.1 · " +
          currentSection +
          " · " +
          (basePixels + barGroup.count) +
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
  $("#time").textContent = stamp(t) + " / " + stamp(duration);
  $("#meter div").style.width = samplePower * 100 + "%";
  sky.intensity = 0.025 + $("#ambient").value * 0.038;
  const now = performance.now();
  walk.tick((now - lastDraw) / 1000);
  roomLights(1 - Math.exp(-(now - lastDraw) / 550));
  lastDraw = now;
  r.render(scene, cam);
}
pinStatus();
demo();
connect();
requestAnimationFrame(draw);
