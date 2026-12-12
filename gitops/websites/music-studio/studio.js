import * as T from "/three.js";
const { OrbitControls, RoundedBoxGeometry } = T;
const scan = await fetch("/room.json").then((r) => r.json());
const $ = (s) => document.querySelector(s),
  main = $("main"),
  scene = new T.Scene(),
  cam = new T.PerspectiveCamera(71, 1, 0.02, 80),
  r = new T.WebGLRenderer({ antialias: false, preserveDrawingBuffer: false });
main.append(r.domElement);
r.setClearColor(0x12141e);
let orbit = new OrbitControls(cam, r.domElement);
new ResizeObserver(() => {
  let w = main.clientWidth,
    h = main.clientHeight;
  r.setPixelRatio(Math.min(1, Math.sqrt(1400000 / (w * h))));
  r.setSize(w, h);
  cam.aspect = w / h;
  cam.fov = (2 * Math.atan(0.714 / Math.min(1, cam.aspect)) * 180) / Math.PI;
  cam.updateProjectionMatrix();
}).observe(main);
let mat = (c) => new T.MeshLambertMaterial({ color: c, side: T.DoubleSide });
function add(g, c, x = 0, y = 0, z = 0) {
  let m = new T.Mesh(g, c.isMaterial ? c : mat(c));
  m.position.set(x, y, z);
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
let views = {
  Windows: [-3.27, 1.28, 1.03, -3.27, 1.37, -2.2],
  Dining: [-0.24, 1.46, 0.94, -0.24, 1.33, -2.2],
  Lounge: [-0.55, 1.64, 0.41, -3.52, 1.19, -0.67],
  Kitchen: [0.35, 1.48, -0.62, 0.68, 1.22, 1.8],
  Plan: [-0.81, 9, 1.41, -0.81, 0, 1.35],
};
for (let [name, v] of Object.entries(views)) {
  let b = document.createElement("button");
  $("nav").append(b);
  b.textContent = name;
  b.onclick = () => {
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
let swatches = [...document.querySelectorAll("input[type=color]")],
  palette = $("#palette");
function paint(colors) {
  swatches.forEach((el, i) => (el.value = colors[i]));
}
palette.onchange = () => {
  if (palette.value === "Twilight") paint(["#386aff", "#9b49ff", "#ff4499"]);
};
for (const input of swatches) input.oninput = () => (palette.value = "Custom");
let strips = [];
function strip(id, n, path, reverse = false) {
  let curve = new T.CurvePath();
  for (let i = 1; i < path.length; i++)
    curve.add(
      new T.LineCurve3(
        new T.Vector3(...path[i - 1]),
        new T.Vector3(...path[i]),
      ),
    );
  let mesh = new T.InstancedMesh(
      new T.SphereGeometry(0.012, 8, 6),
      new T.MeshBasicMaterial(),
      n,
    ),
    lights = [];
  scene.add(mesh);
  for (let i = 0; i < n; i++)
    mesh.setMatrixAt(
      i,
      new T.Matrix4().setPosition(curve.getPoint(i / (n - 1))),
    );
  let count = n > 100 ? 5 : 3;
  for (let i = 0; i < count; i++) {
    let p = curve.getPoint((i + 0.5) / count);
    if (id == "counter") {
      p.y -= 0.125;
      p.z -= 0.1;
      if (p.x < -0.49) p.x -= 0.09;
    } else p.z += 0.134;
    lights.push(light(...p.toArray(), 0xffffff, 1, 1.65));
  }
  strips.push({ mesh, lights, n, id, reverse });
}
// The two window rails are level despite the scan's different frame heights.
const windowRail = 2.23;
function wallStrip(id, pixels, left, right, height, reverse = false) {
  strip(
    id,
    pixels,
    [
      [left, height, -2.164],
      [right, height, -2.164],
    ],
    reverse,
  );
}
wallStrip("left", 51, -4.55, -3.71, windowRail, true);
wallStrip("right", 52, -2.87, -1.99, windowRail);
wallStrip("dining", 119, door.min.x, door.max.x, door.max.y + 0.05);
strip("counter", 179, [
  [1.46, 1.091, 1.106],
  [-0.49, 1.091, 1.106],
  [-0.55, 1.091, 1.17],
  [-0.55, 1.091, 2.07],
]);
let audio = new Audio(),
  ctx,
  fft,
  bins = new Uint8Array(128),
  t = 0,
  prev = performance.now(),
  run = true,
  loaded = false,
  play = $("#play"),
  seek = $("#seek");
function state(v) {
  run = v;
  play.textContent = v ? "Pause" : "Play";
}
audio.onended = () => state(false);
async function start() {
  try {
    await ctx.resume();
    await audio.play();
    state(true);
  } catch {
    state(false);
    $("#track").textContent = "Cannot play file · Try MP3 or WAV";
  }
}
play.onclick = () => {
  if (!loaded) state(!run);
  else if (run) {
    audio.pause();
    state(false);
  } else start();
};
$("#file").onchange = (e) => {
  let f = e.target.files[0];
  if (!f) return;
  if (!ctx) {
    ctx = new AudioContext();
    fft = ctx.createAnalyser();
    fft.fftSize = 256;
    ctx.createMediaElementSource(audio).connect(fft).connect(ctx.destination);
  }
  if (audio.src) URL.revokeObjectURL(audio.src);
  loaded = true;
  $("#track").textContent = f.name;
  audio.src = URL.createObjectURL(f);
  audio.onloadedmetadata = () => (seek.max = audio.duration);
  start();
};
seek.oninput = () => {
  t = +seek.value;
  if (loaded) audio.currentTime = t;
};
let sheet,
  revision = 0,
  active;
async function refresh() {
  const token = ++revision;
  const params = new URLSearchParams(
    ["genre", "bpm", "energy", "mood"].map((id) => [id, $("#" + id).value]),
  );
  try {
    const response = await fetch("/director?" + params);
    if (!response.ok) throw Error("Director unavailable");
    const next = await response.json();
    if (token !== revision) return;
    sheet = next;
    if (!loaded) {
      seek.max = sheet.duration;
      $("#track").textContent = "Demo loop · " + sheet.bpm + " BPM";
    }
    $("#cues").replaceChildren(
      ...sheet.cues.map((cue) => {
        const b = document.createElement("button");
        b.textContent = cue.name;
        b.onclick = () => {
          seek.value = cue.time;
          seek.oninput();
        };
        return b;
      }),
    );
  } catch {
    if (token === revision)
      $("#status").textContent = "Director unavailable · reload to reconnect";
  }
}
for (const id of ["genre", "bpm", "energy", "mood"])
  $("#" + id).onchange = refresh;
$("#bpm").oninput = () => ($("#tempo").textContent = $("#bpm").value);
await refresh();
function animate(effect, x, bass, u, cue) {
  switch (effect) {
    case "blade_power_plus":
      return x < Math.min(1, bass * (0.94 + cue.drive)) ? 1 : 0.07;
    case "power":
      return 0.1 + 0.9 * bass ** 2;
    case "bands":
    case "energy":
      return 0.1 + 0.9 * Math.max(0, 1 - 3 * Math.abs(x - bass));
    case "scroll":
    case "wavelength":
      return 0.5 + 0.45 * Math.sin(9 * x - u * 4);
    case "strobe":
      return 0.2 + 0.8 * bass;
    default:
      return 0.58 + 0.38 * Math.sin(x * 5 - u);
  }
}
function draw(now) {
  if (!sheet) return;
  if (run) {
    if (loaded) {
      t = audio.currentTime;
      fft.getByteFrequencyData(bins);
    } else t = (t + (now - prev) / 1000) % sheet.duration;
  }
  prev = now;
  seek.value = t;
  $("#time").textContent =
    Math.floor(t / 60) + ":" + String(Math.floor(t % 60)).padStart(2, "0");
  const phase = t % sheet.duration;
  const cue = sheet.cues.findLast((c) => c.time <= phase);
  if (active !== cue) {
    active = cue;
    $("#status").textContent =
      sheet.family +
      " · Track Auto selects " +
      sheet.effect.replaceAll("_", " ");
    [...$("#cues").children].forEach((b) =>
      b.classList.toggle("active", b.textContent === cue.name),
    );
  }
  if (palette.value === "Director") paint(cue.colors);
  let bass = loaded ? bins[1] / 255 : Math.exp(-7 * (phase % (60 / sheet.bpm))),
    u = t * $("#speed").value,
    e = $("#effect").selectedIndex - 2,
    power = $("#power").value / 100,
    cols = swatches.map((s) => new T.Color(s.value));
  $("#meter div").style.width = bass * 100 + "%";
  sky.intensity = 0.06 + $("#ambient").value * 0.044;
  lamp.intensity = $("#lamp").checked ? 1.3 : 0;
  shade.material.emissive.set(lamp.intensity ? 0xffdda8 : 0);
  for (let { mesh, lights, n, id, reverse } of strips) {
    let on = $("#" + id).checked;
    for (let l of lights) l.color.set(0);
    for (let i = 0; i < n; i++) {
      let x = (reverse ? n - 1 - i : i) / (n - 1),
        w = 1 + Math.sin(4 * x - u * 2),
        c = cols[0]
          .clone()
          .lerp(cols[1], Math.min(1, w))
          .lerp(cols[2], Math.max(0, w - 1)),
        a = 0.65 + 0.35 * bass;
      if (e == 1) a = 0.08 + bass ** 2;
      if (e == 2)
        a = 0.04 + Math.max(0, 1 - 6 * Math.abs(x - ((u * 0.55) % 1)));
      if (e == 3) {
        c.copy(cols[0]);
        a = 1;
      }
      if (e == 4) {
        c.set(0xffffff);
        a = Math.round((n - 1) * x) == Math.floor(((u * 0.35) % 1) * n) ? 1 : 0;
      }
      if (e < 0) {
        const kitchen = id === "counter";
        const name =
          e === -1 ? sheet.effect : kitchen ? "power" : "blade_power_plus";
        a =
          animate(name, x, bass, u, cue) *
          cue.brightness *
          (kitchen ? 0.55 : 1);
        if (cue.name === "drop" && phase - cue.time < 0.13) a = 1;
      }
      c.multiplyScalar(on ? power * a : 0);
      lights[Math.floor((i / n) * lights.length)].color.add(c);
      mesh.setColorAt(i, c.multiplyScalar(2.5));
    }
    mesh.instanceColor.needsUpdate = true;
    for (let l of lights) l.intensity = (1.05 * lights.length) / n;
  }
  r.render(scene, cam);
  requestAnimationFrame(draw);
}
requestAnimationFrame(draw);
