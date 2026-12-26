// The shared 3D room: a path-traced apartment whose strips, lamps and
// daylight stay live. Rebuild steps are in docs/runbooks/shared-music-mode.md.
import { graphics } from "./graphics.js";
import { stripPaths } from "./score.js";
import { unzip, inflate, readMesh } from "/pack.js";
import { buildShell } from "/shell.js";
import { installLight } from "/light.js";
import { installSurfaces, depthOnly, glazing, tubes } from "/surfaces.js";
import { optics } from "/optics.js";
import { installWalk, obstacles } from "/walk.js";
import * as T from "/three.js";

// Camera exposure. Tubes sit well above the display's white, as on camera.
const EXPOSURE = 40;

// Open the page with ?perf to see what the room costs on this computer.
function gauge(main, renderer) {
  if (!new URLSearchParams(location.search).has("perf")) return () => {};
  const gl = renderer.getContext(),
    info = gl.getExtension("WEBGL_debug_renderer_info"),
    name = gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER),
    el = document.createElement("div");
  el.style.cssText =
    "position:absolute;right:12px;bottom:12px;z-index:3;padding:6px 9px;background:#000c;color:#9f9;font:12px/1.5 monospace;white-space:pre;pointer-events:none";
  main.append(el);
  let from = performance.now(),
    last = from,
    frames = 0,
    slowest = 0,
    script = 0;
  return (began) => {
    const now = performance.now();
    frames++;
    script += now - began;
    slowest = Math.max(slowest, began - last);
    last = began;
    if (now - from < 1000) return;
    const { width, height } = renderer.domElement;
    el.textContent =
      `${((frames * 1000) / (now - from)).toFixed(0)} fps, slowest ${slowest.toFixed(0)} ms\n` +
      `script ${(script / frames).toFixed(1)} ms, ${width} x ${height}\n${name}`;
    from = now;
    frames = slowest = script = 0;
  };
}

export async function createRoom({
  walking = true,
  initial = "Lounge",
  progress = () => {},
} = {}) {
  const $ = (s) => document.querySelector(s),
    main = $("main"),
    quality = $("#quality"),
    settings = graphics(quality);
  progress("Loading room");
  const get = async (path) => {
    const response = await fetch(path);
    if (!response.ok) throw new Error(path + " returned " + response.status);
    return response;
  };
  const [scan, files] = await Promise.all([
    get("/room.json").then((r) => r.json()),
    get("/room.zip")
      .then((r) => r.arrayBuffer())
      .then(unzip),
  ]);
  const model = readMesh(await inflate(files.get("room.mesh")));

  const scene = new T.Scene(),
    camera = new T.PerspectiveCamera(71, 1, 0.03, 60),
    renderer = new T.WebGLRenderer({
      antialias: false,
      powerPreference: "high-performance",
    });
  if (!renderer.extensions.has("EXT_color_buffer_float"))
    throw new Error("this browser cannot draw HDR images");
  renderer.setClearColor(0x000000);
  main.append(renderer.domElement);
  const orbit = new T.OrbitControls(camera, renderer.domElement);
  function resize() {
    const w = main.clientWidth,
      h = main.clientHeight;
    if (!w || !h) return;
    // Only a user selection or a viewport resize can change the pixel count.
    renderer.setPixelRatio(settings.pixelRatio(w, h, devicePixelRatio));
    renderer.setSize(w, h);
    camera.aspect = w / h;
    camera.fov =
      (2 * Math.atan(0.714 / Math.min(1, camera.aspect)) * 180) / Math.PI;
    camera.updateProjectionMatrix();
  }
  new ResizeObserver(resize).observe(main);
  quality.addEventListener("change", resize);

  // The bake orders strips windows, dining, counter, then eight bars.
  const paths = stripPaths(8);
  const strips = [
    ...paths.slice(0, 2),
    ...paths.slice(-2),
    ...paths.slice(2, -2),
  ].map(({ id, n, path }) => ({ id, n, path }));
  const rails = strips.filter((s) => s.id.startsWith("bar"));

  progress("Unpacking light");
  const light = await installLight(renderer, files, strips);
  const finishes = await installSurfaces(
    renderer,
    files,
    model.finishes,
    light,
  );
  const behind = depthOnly();
  function add(finish, atlas, { position, normal, uv, light: lightUV, index }) {
    const g = new T.BufferGeometry();
    const attribute = (name, data, size) =>
      g.setAttribute(name, new T.BufferAttribute(new Float32Array(data), size));
    attribute("position", position, 3);
    attribute("normal", normal, 3);
    attribute("uv", uv, 2);
    attribute("light", lightUV, 2);
    if (index) g.setIndex(new T.BufferAttribute(index, 1));
    const mesh = new T.Mesh(g, finishes.material(finish, atlas));
    mesh.userData = { finish, atlas };
    if (!model.finishes[finish].glass) {
      // A child, so that hiding the surface hides its depth as well.
      const depth = new T.Mesh(g, behind);
      depth.renderOrder = -1;
      mesh.add(depth);
    }
    scene.add(mesh);
    return mesh;
  }
  const parts = {};
  for (const group of model.groups)
    parts[group.finish] = add(group.finish, "furniture", group);
  for (const [finish, group] of Object.entries(buildShell(scan)))
    parts["shell-" + finish] = add(finish, "shell", group);
  const ceiling = parts["shell-ceiling"];
  tubes(scene, strips, light);
  const glass = await glazing(renderer, scene, scan, files, finishes.shared);

  const walk = walking
    ? installWalk(
        [
          ...obstacles(scan),
          ...model.blocks.map(([a, b, c, d, e, f]) => ({
            min: { x: a, y: b, z: c },
            max: { x: d, y: e, z: f },
            radius: 0,
          })),
        ],
        camera,
        orbit,
        ceiling,
        renderer.domElement,
      )
    : null;

  const views = {
    Strips: [-1.65, 6.9, 0.32, -1.65, 1.6, -0.2],
    Windows: [-3.27, 1.28, 1.03, -3.27, 1.37, -2.2],
    Dining: [-0.24, 1.46, 0.94, -0.24, 1.33, -2.2],
    Lounge: [-0.79, 1.556, 0.126, -3.69, 1.205, -0.205],
    Kitchen: [0.35, 1.48, -0.62, 0.68, 1.22, 1.8],
    Bars: [-3.69, 1.38, -1.26, -3.69, 1.43, 1.65],
    Sofa: [-4.33, 1.055, 1.074, -2.86, 1.214, -1.96],
    Plan: [-0.81, 9, 1.41, -0.81, 0, 1.35],
  };
  const labels = document.createElement("div");
  labels.className = "strip-labels";
  main.append(labels);
  // The initial preset also has to hide the ceiling for overhead views.
  orbit.addEventListener("change", () => {
    ceiling.visible = camera.position.y < 2.5;
  });
  for (const [name, v] of Object.entries(views)) {
    const b = document.createElement("button");
    $("nav").insertBefore(b, $("#walk"));
    b.textContent = name;
    if (name === "Strips") b.dataset.overview = "";
    b.onclick = () => {
      walk?.leave();
      const old = $("nav .active");
      if (old) old.className = "";
      b.className = "active";
      camera.position.set(...v);
      orbit.target.set(...v.slice(3));
      orbit.update();
    };
    if (name === initial) b.click();
  }
  const markers = [
    ["Windows", "left", "right"],
    ["Dining", "dining"],
    ["Couch bars", "bar3", "bar4"],
    ["Counter", "counter"],
  ].map(([title, ...ids]) => {
    const el = document.createElement("span");
    el.textContent = title;
    el.style.cssText =
      "position:absolute;pointer-events:none;z-index:2;background:#101120eb;border:1px solid #b6ddd985;border-radius:6px;padding:3px 7px;white-space:nowrap;color:#e7fffb;font:600 clamp(10px,1.4vw,14px) system-ui";
    labels.append(el);
    const point = new T.Vector3();
    for (const id of ids)
      point.add(strips.find((s) => s.id === id).curve.getPoint(0.5));
    return { el, point: point.divideScalar(ids.length) };
  });
  function locate() {
    labels.hidden = !$("nav .active")?.matches("[data-overview]");
    if (labels.hidden) return;
    camera.updateMatrixWorld();
    for (const { el, point } of markers) {
      const v = point.clone().project(camera);
      el.hidden = Math.abs(v.z) > 1;
      el.style.left = (1 + v.x) * 50 + "%";
      el.style.top = (1 - v.y) * 50 + "%";
      el.style.transform =
        point.z < 0 ? "translate(-50%, 14px)" : "translate(-50%, -165%)";
    }
  }

  // One switch drives the lounge accents. Areas match music_director.areas;
  // the sign is a switched neon with its own flag.
  const lamps = [
    { name: "lamp", area: 2, gain: 9, glow: 0.012, finish: "shade" },
    { name: "tulip", area: 3, gain: 0.7, glow: 0.22, finish: "tulip" },
    { name: "sign", area: 5, gain: 2.2, glow: 1.6, finish: "neon" },
  ].map((lamp) => ({ ...lamp, color: new T.Color(0) }));
  const target = new T.Color();
  function roomLights(dt, areas) {
    const on = walking && $("#lamps")?.checked;
    for (const { name, area, gain, glow, finish, color } of lamps) {
      if (area === 5) target.set(0xff2288);
      else {
        // A lamp Home Assistant has switched off still shows a warm bulb.
        const known = areas.slice(area * 3, area * 3 + 3);
        if (known.some(Boolean))
          target
            .setRGB(...known)
            .multiplyScalar(1 / 255)
            .convertSRGBToLinear();
        else target.setRGB(1, 0.62, 0.3);
      }
      const power = on && (area !== 5 || areas[16]) ? areas[15] / 100 : 0;
      color.lerp(target.multiplyScalar(power), dt);
      light.set(name, color, gain);
      parts[finish].material.uniforms.glow.value
        .set(color.r, color.g, color.b)
        .multiplyScalar(glow);
    }
  }

  const render = optics(renderer, scene, camera);
  const sky = new T.Color(),
    white = new T.Color(1, 1, 1);
  let level = 1;
  function illuminate(rgb, exposure) {
    level = exposure;
    light.illuminate(rgb);
  }
  const measure = gauge(main, renderer);
  function draw(dt, areas, ambient) {
    const began = performance.now();
    const day = Number($("#daylight")?.value ?? 0) / 100;
    walk?.tick(dt);
    roomLights(1 - Math.exp(-dt / 0.55), areas);
    // Unlit, the room keeps a trace of skylight from the street.
    sky.setRGB(0.55, 0.7, 1).lerp(white, Math.min(1, day * 4));
    const dusk = 0.0009 * ambient;
    light.set("sky", sky, dusk + day * 0.15);
    light.set("sun", white, day * 0.12);
    for (const { core } of strips)
      core.material.uniforms.ambient.value = 0.0004 * ambient + day * 0.05;
    finishes.shared.fine.value = settings.high;
    light.update();
    finishes.update();
    glass(settings.high && camera.position.y < 2.5, day, camera);
    locate();
    render(
      level * EXPOSURE,
      Number($("#bloom")?.value ?? 56) / 56,
      settings.high,
    );
    measure(began);
  }
  // Compile every program before the first frame, so the room appears without
  // the multi-second stall of lazy compilation.
  progress("Compiling shaders");
  await light.prepare();
  finishes.photograph(scene);
  await render.prepare();
  return { illuminate, draw, rails };
}
