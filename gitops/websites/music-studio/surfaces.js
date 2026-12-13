import * as T from "/three.js";

// Deterministic, locally generated surface maps. No texture network requests.
let seed = 71;
export function random() {
  seed = (Math.imul(1664525, seed) + 1013904223) >>> 0;
  return seed / 4294967296;
}
function canvas(size = 512) {
  const el = document.createElement("canvas");
  el.width = el.height = size;
  return el.getContext("2d");
}
function texture(ctx) {
  const map = new T.CanvasTexture(ctx.canvas);
  map.wrapS = map.wrapT = T.RepeatWrapping;
  map.anisotropy = 8;
  map.colorSpace = T.SRGBColorSpace;
  return map;
}
function grain(ctx, amount, weave = 0) {
  const n = ctx.canvas.width,
    im = ctx.getImageData(0, 0, n, n);
  for (let y = 0, i = 0; y < n; y++)
    for (let x = 0; x < n; x++, i += 4) {
      const thread = (((x >> 1) + (y >> 1)) % 2 ? x : y) % 2;
      const value = amount * (random() + random() - 1) + weave * (thread - 0.5);
      for (let k = 0; k < 3; k++) im.data[i + k] += value;
    }
  ctx.putImageData(im, 0, 0);
}
function fabric() {
  const c = canvas();
  c.fillStyle = "#dfdfdf";
  c.fillRect(0, 0, 512, 512);
  for (let i = 0; i < 12000; i++) {
    c.fillStyle = random() > 0.5 ? "#aaa2" : "#fff2";
    c.fillRect(random() * 512, random() * 512, random() * 6, 1);
  }
  for (let i = 0; i < 1600; i++) {
    c.fillStyle = i % 2 ? "#5148390a" : "#ffffff25";
    c.fillRect(
      random() * 512,
      random() * 512,
      2 + random() * 3,
      5 + random() * 31,
    );
  }
  grain(c, 49, 41);
  return texture(c);
}
function timber(floor) {
  const c = canvas(1024),
    h = floor ? 64 : 1024;
  for (let y = 0; y < 1024; y += h) {
    let start = 0;
    while (start < 1024) {
      const width = floor ? Math.floor(225 + random() * 350) : 1024;
      c.save();
      c.beginPath();
      c.rect(start, y, width, h);
      c.clip();
      c.fillStyle =
        "hsl(" +
        (26 + random() * 8) +
        ", 33%, " +
        (floor ? 53 + random() * 18 : 73) +
        "%)";
      c.fillRect(start, y, width, h);
      const knot = start + random() * width,
        phase = random() * 7;
      for (let j = -22; j < h + 24; j += 0.65) {
        c.strokeStyle =
          random() > 0.32
            ? "rgba(49,22,8," + random() * 0.24 + ")"
            : "rgba(255,236,193,.24)";
        c.lineWidth = 0.25 + random() * 1.45;
        c.beginPath();
        for (let x = start; x <= start + width + 4; x += 4) {
          const warp =
            Math.exp(-(((x - knot) / 52) ** 2)) * Math.sin(j * 0.065) * 8;
          c.lineTo(
            x,
            y +
              j +
              warp +
              Math.sin(phase + x * 0.019 + j * 0.05) * 2 +
              Math.sin(x * 0.006) * 4 +
              random() * 0.9,
          );
        }
        c.stroke();
      }
      if (floor) {
        c.lineWidth = 1.6;
        c.strokeStyle = "#352012bb";
        c.strokeRect(start, y, width, h);
        c.fillStyle = "#ffe7c162";
        c.fillRect(start, y + 1, width, 1);
      }
      c.restore();
      start += width;
    }
  }
  grain(c, 15);
  return texture(c);
}
function rug() {
  const c = canvas(1024);
  c.fillStyle = "#b1a69a";
  c.fillRect(0, 0, 1024, 1024);
  for (let i = 0; i < 8; i++) {
    c.strokeStyle = ["#645962", "#e7d4bd", "#91848a", "#514f59"][i % 4];
    c.lineWidth = i === 3 ? 20 : 4;
    c.strokeRect(5 + i * 9, 5 + i * 9, 1014 - 18 * i, 1014 - 18 * i);
  }
  for (let j = 0; j < 11; j++)
    for (let i = 0; i < 11; i++) {
      c.save();
      c.translate(112 + i * 80, 112 + j * 80);
      c.rotate(Math.PI / 4);
      for (let k = 0; k < 5; k++) {
        const r = 28 - k * 5;
        c.fillStyle = ["#766b68", "#d6c8b7", "#a69185", "#595963", "#e5d6c4"][
          k
        ];
        if ((i + j) % 2) c.globalAlpha = 0.45;
        c.fillRect(-r, -r, r * 2, r * 2);
      }
      c.restore();
    }
  for (let i = 0; i < 45000; i++) {
    c.fillStyle = random() < 0.6 ? "#e8decd45" : "#71676f47";
    c.fillRect(random() * 1024, random() * 1024, random() * 14, random() * 4);
  }
  grain(c, 47, 35);
  return texture(c);
}
function stone() {
  const c = canvas();
  c.fillStyle = "#efeee6";
  c.fillRect(0, 0, 512, 512);
  for (let i = 0; i < 35000; i++) {
    c.fillStyle = random() < 0.3 ? "#47312e46" : "#fff9";
    c.fillRect(random() * 512, random() * 512, random() * 3, random() * 3);
  }
  grain(c, 18);
  return texture(c);
}
export function surfaces() {
  seed = 71;
  const cloth = fabric(),
    oak = timber(false),
    floor = timber(true),
    woven = rug(),
    quartz = stone();
  const plaster = canvas();
  plaster.fillStyle = "#f8f6f2";
  plaster.fillRect(0, 0, 512, 512);
  grain(plaster, 12);
  const paint = texture(plaster);
  const cache = new Map();
  function material(color, kind = "matte") {
    if (color.isMaterial) return color;
    const key = kind + color;
    if (cache.has(key)) return cache.get(key);
    const m = new T.MeshStandardMaterial({
      color,
      roughness: 0.65,
      side: T.DoubleSide,
    });
    const settings = {
      wood: [oak, 0.4, 1.25, 0.002],
      floor: [floor, 0.38, 2.65, 0.0018],
      fabric: [cloth, 0.91, 0.38, 0.0011],
      rug: [woven, 0.97, 1, 0.002],
      wall: [paint, 0.83, 1.1, 0.0015],
      stone: [quartz, 0.29, 0.62, 0.001],
      metal: [null, 0.32, 1, 0],
      screen: [null, 0.14, 1, 0],
    }[kind];
    if (settings) {
      const [map, roughness, length, bumpScale] = settings;
      m.map = map;
      m.bumpMap = map;
      m.bumpScale = bumpScale;
      m.roughness = roughness;
      m.userData.tile = length;
      m.userData.surface = kind;
      if (kind === "metal") m.metalness = 0.52;
    }
    cache.set(key, m);
    return m;
  }
  return material;
}

// Project by dominant face so the scanned triangle meshes receive a common
// physical texel density. Duplicate vertices at hard edges first.
export function mapped(g, m) {
  const tile = m.userData.tile;
  if (!m.map || !tile || m.userData.surface === "rug") return g;
  if (g.index) g = g.toNonIndexed();
  const p = g.attributes.position,
    n = g.attributes.normal;
  const uv = new Float32Array(p.count * 2);
  for (let i = 0; i < p.count; i += 3) {
    const a = Math.abs(n.getX(i)),
      b = Math.abs(n.getY(i)),
      c = Math.abs(n.getZ(i));
    for (let j = i; j < i + 3; j++) {
      uv[2 * j] = (a > b && a > c ? p.getZ(j) : p.getX(j)) / tile;
      uv[2 * j + 1] = (b > a && b > c ? p.getZ(j) : p.getY(j)) / tile;
    }
  }
  g.setAttribute("uv", new T.Float32BufferAttribute(uv, 2));
  return g;
}

export function mirrorWindows(scene, panes, enabled) {
  const glass = new T.Reflector(T.mergeGeometries(panes), {
    textureWidth: 768,
    textureHeight: 512,
    multisample: 0,
    clipBias: 0.001,
  });
  glass.position.z = -2.29;
  glass.material.fragmentShader = glass.material.fragmentShader.replace(
    "blendOverlay( base.rgb, color )",
    "vec3(.004,.009,.021)+.24*base.rgb/(1.+.38*base.rgb)",
  );
  glass.material.uniforms.color.value.set(0x0b1020);
  const render = glass.onBeforeRender;
  glass.onBeforeRender = function (...args) {
    if (enabled()) render.apply(this, args);
  };
  scene.add(glass);
  return glass;
}

// Consolidate static decor after collision bounds are captured. Keep light
// sources, switchable parts and the ceiling separate from the merged geometry.
export function batch(scene, ceiling) {
  const groups = new Map();
  for (const mesh of scene.children) {
    if (
      !mesh.isMesh ||
      mesh === ceiling ||
      !mesh.material.isMeshStandardMaterial ||
      !mesh.castShadow
    )
      continue;
    const list = groups.get(mesh.material) || [];
    list.push(mesh);
    groups.set(mesh.material, list);
  }
  for (const [material, meshes] of groups) {
    if (meshes.length < 2) continue;
    const parts = meshes.map((mesh) => {
      mesh.updateMatrix();
      const g = mesh.geometry.index
        ? mesh.geometry.toNonIndexed()
        : mesh.geometry;
      for (const a in g.attributes)
        if (!["position", "normal", "uv"].includes(a)) g.deleteAttribute(a);
      if (!g.attributes.uv)
        g.setAttribute(
          "uv",
          new T.Float32BufferAttribute(
            new Float32Array(g.attributes.position.count * 2),
            2,
          ),
        );
      return g.applyMatrix4(mesh.matrix);
    });
    const combined = new T.Mesh(T.mergeGeometries(parts), material);
    combined.castShadow = combined.receiveShadow = true;
    scene.remove(...meshes);
    scene.add(combined);
    for (const part of parts) part.dispose();
  }
}

// Soften the machine-straight edges of upholstered foam and add compression
// wrinkles around the sewn perimeter. Work in local metres before UV mapping.
export function cushion(w, h, d, r) {
  const g = new T.RoundedBoxGeometry(w, h, d, 6, r);
  const { position: p, normal: n } = g.attributes;
  const phase = random() * 6;
  for (let i = 0; i < p.count; i++) {
    const x = p.getX(i),
      y = p.getY(i),
      z = p.getZ(i);
    const u = (x / w) * 2,
      v = (y / h) * 2,
      t = (z / d) * 2;
    const pressure = Math.max(
      (1 - u * u) * (1 - v * v) * Math.abs(t),
      (1 - u * u) * (1 - t * t) * Math.abs(v),
    );
    const distance = Math.min(w * 0.5 - Math.abs(x), h * 0.5 - Math.abs(y));
    const folds =
      0.0025 *
      Math.sin(x * 92 + phase + Math.sin(y * 11)) *
      Math.exp(-Math.abs(distance - 0.044) * 23);
    const bulge = 0.014 * Math.max(0, pressure) + folds;
    p.setXYZ(
      i,
      x + n.getX(i) * bulge,
      y + n.getY(i) * bulge,
      z + n.getZ(i) * bulge,
    );
    const normal = new T.Vector3(
      n.getX(i) + u * 0.15,
      n.getY(i) + v * 0.15,
      n.getZ(i) + t * 0.15,
    ).normalize();
    n.setXYZ(i, normal.x, normal.y, normal.z);
  }
  return g;
}

// A distant, anonymous skyline. World-space coordinates keep the view aligned
// across mullions and neighbouring windows as the camera moves.
export function daylight(scene) {
  const sun = new T.DirectionalLight(0xffe5b9, 0);
  sun.target.position.set(-1, 0, 0.8);
  sun.position.set(-7, 3.4, 0.26);
  sun.castShadow = true;
  Object.assign(sun.shadow.camera, {
    left: -6,
    right: 6,
    bottom: -6,
    top: 6,
    near: 0.1,
    far: 20,
  });
  sun.shadow.camera.updateProjectionMatrix();
  sun.shadow.mapSize.set(1536, 1536);
  sun.shadow.bias = -0.00025;
  sun.shadow.normalBias = 0.012;
  sun.shadow.radius = 3;
  scene.add(sun, sun.target);
  const level = { value: 0 };
  const glass = new T.ShaderMaterial({
    side: T.DoubleSide,
    uniforms: { level },
    vertexShader: `
    varying vec3 point;
    void main(){
      point=(modelMatrix*vec4(position,1.)).xyz;
      gl_Position=projectionMatrix*viewMatrix*vec4(point,1.);
    }`,
    fragmentShader: `
    varying vec3 point;
    uniform float level;
    float hash(float n){return fract(sin(n*17.13)*1791.47);}
    void main(){
      vec3 ray=normalize(point-cameraPosition);
      float bearing=atan(ray.x,-ray.z);
      vec3 exterior=mix(vec3(2.9,3.,3.1),vec3(.54,1.4,2.7),smoothstep(-.1,.48,ray.y));
      for(int i=0;i<3;i++){
        float id=bearing*(14.-3.*float(i))+float(i)*52.;
        float roof=.066*hash(floor(id))-.064*float(i)-.038;
        float windows=step(.36,fract(id*5.))*step(.49,fract(ray.y*68.));
        vec3 building=mix(vec3(.75,.82,.89),vec3(.34,.31,.26),float(i)*.45);
        exterior=mix(exterior,building*(.9+.19*hash(floor(id))-.28*windows),1.-smoothstep(roof-.003,roof+.003,ray.y));
      }
      if(point.z < -2.28 && point.x > -1.26){
        vec3 rail = point + ray * ((-2.61-point.z)/min(-.001,ray.z));
        if(abs(rail.y-1.065)<.02 || (rail.y<1.065 && abs(fract(rail.x*7.)-.5)<.06)) exterior=vec3(.045);
      }
      gl_FragColor=vec4(vec3(.004,.009,.021)+level*exterior,1.);
    }`,
  });
  return {
    glass,
    update(value) {
      level.value = value;
      sun.intensity = value * 6.5;
    },
  };
}
