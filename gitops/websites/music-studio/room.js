import { stripPaths } from "./score.js";
import { daylight, surfaces, mapped, reflections, batch } from "/surfaces.js";
import { optics } from "/optics.js";
import { dress } from "/interior.js";

import { installWalk } from "/walk.js";
import { installLighting, floorContacts } from "/light.js";
import * as T from "/three.js";
const { OrbitControls, RoundedBoxGeometry } = T;
export async function createRoom({
  walking = true,
  initial = "Lounge",
  progress = () => {},
} = {}) {
  let dirty = true;
  const loader = new T.GLTFLoader();
  progress("Loading room");
  // Weave the surface maps while the models download.
  const [surface, scan, visibility, transport, ...collections] =
    await Promise.all([
      surfaces(),
      fetch("/room.json").then((r) => r.json()),
      fetch("/visibility.rgba").then((r) => r.arrayBuffer()),
      fetch("/bounce.bin").then((r) => r.arrayBuffer()),
      ...["seating", "textiles", "joinery"].map((name) =>
        loader.loadAsync("/" + name + ".glb"),
      ),
    ]);
  const $ = (s) => document.querySelector(s),
    main = $("main"),
    scene = new T.Scene(),
    cam = new T.PerspectiveCamera(71, 1, 0.02, 80),
    r = new T.WebGLRenderer({ antialias: true, preserveDrawingBuffer: false });
  main.append(r.domElement);
  r.setClearColor(0x12141e);
  let orbit = new OrbitControls(cam, r.domElement);
  const quality = $("#quality");
  // Pixel budget scale. draw() lowers it when frames run long, then lets it
  // recover, so slow GPUs settle at a smooth resolution without a setting.
  let budget = 1;
  const cinematic = () =>
    quality
      ? quality.value === "cinema"
      : budget > 0.45 &&
        !matchMedia("(pointer:coarse)").matches &&
        r.extensions.has("EXT_color_buffer_float");
  function resize() {
    dirty = true;
    let w = main.clientWidth,
      h = main.clientHeight;
    if (!w || !h) return;
    const scale = $("#scale")?.value ?? "auto";
    r.setPixelRatio(
      scale === "auto"
        ? Math.min(
            devicePixelRatio,
            Math.sqrt(((cinematic() ? 2300000 : 960000) * budget) / (w * h)),
          )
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
  if ($("#scale")) $("#scale").onchange = resize;
  if (quality) quality.onchange = resize;
  if (
    matchMedia("(pointer:coarse)").matches ||
    !r.extensions.has("EXT_color_buffer_float")
  ) {
    if (quality) quality.value = "fast";
  }
  const day = daylight(scene),
    panes = [];
  function mat(c) {
    if (c.isMaterial) return c;
    if (c === wood || c === 0xb58761)
      return surface(c === wood ? 0xd3ad88 : 0xe2bd98, "wood");
    if (c === cream) return surface(c, "wall");
    if (c === ink) return surface(0x363139, "metal");
    return surface(c);
  }
  function add(g, c, x = 0, y = 0, z = 0) {
    const material = mat(c);
    let m = new T.Mesh(mapped(g, material), material);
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
  for (let [k, [v, i]] of Object.entries(scan)) {
    let g = new T.BufferGeometry();
    g.setAttribute("position", new T.Float32BufferAttribute(v.flat(), 3));
    g.setIndex(i);
    g.computeVertexNormals();
    g.computeBoundingBox();
    let { x, y, z } = g.boundingBox.getCenter(new T.Vector3()),
      { x: w, y: h, z: d } = g.boundingBox.getSize(new T.Vector3());
    if (
      /^(Wall|Floor|Storage|Refrigerator|Oven|Stove|Door[01245])/.test(k) &&
      !["Storage4", "Storage2", "Storage9"].includes(k)
    )
      add(
        g,
        k.startsWith("Wall")
          ? cream
          : k == "Floor0"
            ? surface(0xe7d3bb, "floor")
            : k.startsWith("Door") || k.startsWith("Storage")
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
        return box(
          x + (side ? 0 : u),
          j,
          z + (side ? u : 0),
          side ? a : l,
          t,
          side ? l : a,
          c,
        );
      }
      frame(0, y, L, h, day.glass, 0.025).castShadow = false;
      if (!side) panes.push(new T.PlaneGeometry(L, h).translate(x, y, 0));
      for (let s of [-1, 1]) {
        frame((s * L) / 2, y, 0.04, h, wood);
        frame(0, y + (s * h) / 2, L + 0.08, 0.045, cream, 0.16);
      }
      if (k == "Door3") frame(0, y, 0.045, h, wood);
      else {
        frame(0, y, L, 0.04, cream);
        frame(0, y + h / 4, 0.014, h / 2, cream, 0.05);
        frame(0, y + h / 4, L, 0.014, cream, 0.05);
      }
      for (let n = 0; n < (k === "Door3" ? 1 : 3); n++)
        frame(0, y + h / 2 - 0.04 * n, L, 0.028, cream, 0.12);
    }
  }
  // Separate the breakfast ledge from the lower sink worktop.
  box(0.566, 0.535, 1.389, 1.87, 1.07, 0.184, cream);
  box(-0.421, 0.535, 1.684, 0.139, 1.07, 0.76, cream);

  box(0.58, 1.115, 1.32, 2.24, 0.055, 0.43, surface(0xfff9ef, "stone"), 0.02);
  box(
    -0.353,
    1.115,
    1.807,
    0.374,
    0.055,
    0.552,
    surface(0xfff9ef, "stone"),
    0.019,
  );

  const reflection = reflections(scene, panes);
  const ceiling = box(-0.8, 2.54, 1.3, 9.5, 0.06, 7.8, cream);
  box(-3.38, 0.009, -0.28, 2.87, 0.018, 2.43, surface(0xd8d4dc, "rug"));
  // Blender exports linked meshes. Keep individual bounds until Walk and
  // contact shading are ready. Project the textures in metres after scaling.
  for (const collection of collections) {
    for (const mesh of [...collection.scene.children]) {
      const source = mesh.material;
      const kind =
        source.name === "fabric-knit"
          ? "knit"
          : source.name === "fabric-pine"
            ? "velvet"
            : source.name.split("-")[0];
      const material = surface(source.color.getHex(), kind);
      material.vertexColors = !!mesh.geometry.attributes.color;
      const g = mesh.geometry.clone();
      g.scale(...mesh.scale.toArray());
      g.computeVertexNormals();
      mesh.scale.set(1, 1, 1);
      mesh.geometry = mapped(g, material);
      mesh.material = material;
      mesh.castShadow = mesh.receiveShadow = true;
      scene.add(mesh);
    }
  }
  box(-5.22, 0.74, -0.88, 0.1, 0.63, 1.12, ink);
  box(-5.16, 0.74, -0.88, 0.012, 0.58, 1.07, surface(0x0b101a, "screen"));
  for (let n = 0; n < 5; n++)
    box(-1.21, 0.09 + n * 0.445, -1.87, 0.73, 0.055, 0.68, ink);
  for (let x of [-1.54, -0.88])
    for (let z of [-2.16, -1.58]) box(x, 0.93, z, 0.038, 1.85, 0.038, ink);
  disk(-5, 0.02, -1.88, 0.16, 0.04, ink);
  disk(-5, 0.8, -1.88, 0.018, 1.6, ink);
  let shade = disk(-5, 1.61, -1.88, 0.164, 0.25, cream);
  function light(x, y, z, c, p, d) {
    let l = new T.PointLight(c, p, d);
    scene.add(l);
    l.position.set(x, y, z);
    return l;
  }
  let lamp = light(-4.96, 1.6, -1.8, 0xffdaa4, 1, 5.5),
    sky = new T.HemisphereLight(0xfffaff, 0xd6c5bb, 1);
  scene.add(sky);
  r.shadowMap.enabled = true;
  r.shadowMap.type = T.PCFShadowMap;
  lamp.castShadow = true;
  lamp.shadow.mapSize.set(768, 768);
  lamp.shadow.radius = 3;
  lamp.shadow.bias = -0.004;
  lamp.shadow.normalBias = 0.022;
  shade.castShadow = false;
  r.shadowMap.autoUpdate = false;
  r.shadowMap.needsUpdate = true;
  const walk = walking
    ? installWalk(scene, cam, orbit, ceiling, r.domElement)
    : null;
  dress({ scene, box, add, disk, surface });
  const contacts = floorContacts(scene);
  batch(scene, ceiling);
  let views = {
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
    dirty = true;
    ceiling.visible = cam.position.y < 2.51;
  });
  for (let [name, v] of Object.entries(views)) {
    let b = document.createElement("button");
    $("nav").insertBefore(b, $("#walk"));
    b.textContent = name;
    if (name === "Strips") b.dataset.overview = "";
    b.onclick = () => {
      walk?.leave();
      let old = $("nav .active");
      if (old) old.className = "";
      b.className = "active";
      cam.position.set(...v);
      orbit.target.set(...v.slice(3));
      orbit.update();
    };
    if (name === initial) b.click();
  }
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
  // The room texture stores windows, dining, counter, then eight bar slots.
  const paths = stripPaths(8);
  const rails = [];
  for (const { id, n, path } of [
    ...paths.slice(0, 2),
    ...paths.slice(-2),
    ...paths.slice(2, -2),
  ]) {
    strip(id, n, path);
    if (id.startsWith("bar")) {
      const [[x, y, z], top] = path;
      // A shallow extruded channel behind the opal lens. End caps stop
      // just outside the first and last LED centres.
      const aluminium = surface(0x9ba0a4, "metal");
      const housing = box(
        x,
        (y + top[1]) / 2,
        z + 0.019,
        0.023,
        1,
        0.022,
        aluminium,
        0.002,
      );
      for (const dir of [-1, 1]) {
        const cap = box(
          0,
          dir * 0.499,
          -0.008,
          0.023,
          0.004,
          0.035,
          aluminium,
          0.0015,
        );
        housing.add(cap);
      }
      rails.push({ housing, strip: strips.at(-1) });
    }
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
    point.divideScalar(ids.length);
    return { el, point };
  });
  function locate() {
    labels.hidden = !$("nav .active")?.matches("[data-overview]");
    if (labels.hidden) return;
    cam.updateMatrixWorld();
    for (const { el, point } of markers) {
      const v = point.clone().project(cam);
      el.hidden = Math.abs(v.z) > 1;
      el.style.left = (1 + v.x) * 50 + "%";
      el.style.top = (1 - v.y) * 50 + "%";
      el.style.transform =
        point.z < 0 ? "translate(-50%, 14px)" : "translate(-50%, -165%)";
    }
  }
  // Area order matches music_director.areas. The sign is a switched neon glow.
  const fixtures = [];
  function fixture(id, area, bulb, mesh, intensity) {
    fixtures.push({ id, area, bulb, mesh, intensity });
    if (mesh) {
      mesh.castShadow = false;
      mesh.material = mesh.material.clone();
    }
  }
  fixture("lamp", 2, lamp, shade, 1.6);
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
  const bowl = add(
    new T.CylinderGeometry(0.236, 0.062, 0.146, 48),
    cream,
    0.71,
    2.035,
    -1.14,
  );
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

  const target = new T.Color();
  const accents = new Set(["lamp", "tulip", "sign"]);
  function roomLights(dt, areas) {
    const follow = $("#follow")?.checked ?? true;
    const lamps = $("#lamps")?.checked;
    for (const { id, area, bulb, mesh, intensity } of fixtures) {
      // One switch drives the lounge accents; task lights stay off.
      const chosen = $("#" + id)?.checked ?? (lamps && accents.has(id));
      const enabled = walking && chosen && (area !== 5 || areas[16]);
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
          .multiplyScalar(bulb.intensity * (id === "lamp" ? 0.25 : 2.6));
    }
  }

  const ceilingFill = new T.Color(0);
  const update = installLighting(
    scene,
    strips,
    contacts,
    visibility,
    transport,
    ceilingFill,
  );
  const render = optics(r, scene, cam);
  let exposure = 1;
  function illuminate(rgb, level) {
    dirty = true;
    exposure = level;
    update(rgb);
  }
  function setBars(count) {
    rails.forEach(({ housing, strip }, i) => {
      const visible = count === 8 || (i >= 2 && i < 6);
      if (housing.visible !== visible) dirty = true;
      housing.visible = strip.core.visible = visible;
    });
  }
  let pace = 1 / 60,
    paced = 0;
  function adapt(dt) {
    if (!(dt > 0 && dt < 5) || $("#scale")) return;
    pace += (Math.min(dt, 0.1) - pace) * 0.05;
    paced += dt;
    if (paced < 1.5) return;
    const next =
      pace > 0.026
        ? Math.max(0.3, budget * 0.8)
        : pace < 0.0185
          ? Math.min(1, budget * 1.12)
          : budget;
    if (next !== budget) {
      budget = next;
      paced = 0;
      resize();
    }
  }
  function draw(dt, areas, ambient) {
    adapt(dt);
    if (!walking && !dirty) return;
    dirty = false;
    const daylightLevel = Number($("#daylight")?.value ?? 0) / 100;
    day.update(daylightLevel);
    sky.intensity = 0.03 + ambient * 0.033 + daylightLevel * 1.55;
    walk?.tick(dt);
    roomLights(walking ? 1 - Math.exp(-dt / 0.55) : 1, areas);
    ceilingFill.copy(lamp.color).multiplyScalar(lamp.intensity);
    reflection(cinematic() && cam.position.y < 2.51, daylightLevel);
    for (const strip of strips)
      strip.core.material.uniforms.ambient.value = 0.012 + sky.intensity * 0.23;
    locate();
    render(exposure, Number($("#bloom")?.value ?? 56) / 100, cinematic());
  }
  // Compile every program and upload every map before the first frame, so
  // the room appears without the multi-second stall of lazy compilation.
  progress("Compiling shaders");
  await render.prepare();
  return { illuminate, draw, setBars, rails };
}
