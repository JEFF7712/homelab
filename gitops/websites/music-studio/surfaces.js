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
// A faded, woven field of repeating rosettes and interlocking vines.
function rug() {
  const c = canvas(2048);
  c.scale(2, 2);
  c.fillStyle = "#dfd8ca";
  c.fillRect(0, 0, 1024, 1024);
  const ink = "#494655",
    border = "#625b60",
    paper = "#ebe3d3";
  for (let i = 0; i < 9; i++) {
    c.strokeStyle = [ink, paper, border, paper][i % 4];
    c.lineWidth = i === 4 ? 29 : 5;
    c.strokeRect(4 + i * 9, 4 + i * 9, 1016 - i * 18, 1016 - i * 18);
  }
  function flower(x, y, size, colour) {
    c.save();
    c.translate(x, y);
    c.scale(size, size);
    for (let j = 0; j < 8; j++) {
      c.rotate(Math.PI / 4);
      c.fillStyle = colour;
      c.beginPath();
      c.moveTo(0, 1);
      c.bezierCurveTo(-12, 10, -4, 13, 0, 21);
      c.bezierCurveTo(4, 13, 12, 10, 0, 1);
      c.fill();
    }
    c.fillStyle = paper;
    c.beginPath();
    c.arc(0, 0, 5, 0, 7);
    c.fill();
    c.restore();
  }
  for (let i = 0; i < 4; i++) {
    for (let j = 0; j < 30; j++) flower(40 + j * 31.47, 40, 0.62, paper);
    c.translate(1024, 0);
    c.rotate(Math.PI / 2);
  }
  for (let i = 0; i < 10; i++)
    for (let j = 0; j < 10; j++) {
      const x = 123 + 86.4 * i,
        y = 123 + 86.4 * j;
      c.save();
      c.translate(x, y);
      c.strokeStyle = border;
      c.lineWidth = 2.5;
      for (let n = 0; n < 4; n++) {
        c.beginPath();
        c.moveTo(-43, 0);
        c.bezierCurveTo(-25, -4, -31, -26, -16, -25);
        c.quadraticCurveTo(-5, -24, 0, -43);
        c.stroke();
        flower(-29, -29, 0.43, border);
        c.rotate(Math.PI / 2);
      }
      flower(0, 0, 1.16, (i + j) % 2 ? ink : border);
      c.restore();
    }
  for (let i = 0; i < 64000; i++) {
    c.fillStyle = random() < 0.6 ? "#e8decd61" : "#71676f38";
    c.fillRect(random() * 1024, random() * 1024, random() * 13, random() * 4);
  }
  grain(c, 53, 44);
  return texture(c);
}

function textile(knit) {
  const c = canvas(512);
  c.fillStyle = knit ? "#a39589" : "#d9d9d9";
  c.fillRect(0, 0, 512, 512);
  if (knit) {
    c.lineCap = "round";
    for (let x = 0; x < 512; x += 16)
      for (let y = -8; y < 516; y += 8) {
        for (const side of [-1, 1]) {
          c.beginPath();
          c.moveTo(x + 8, y + 7);
          c.lineTo(x + 8 + side * 5, y);
          c.strokeStyle = "#847a72";
          c.lineWidth = 7;
          c.stroke();
          c.strokeStyle = side > 0 ? "#eae2de" : "#ccc3ba";
          c.lineWidth = 5;
          c.stroke();
        }
      }
  } else {
    for (let i = 0; i < 17000; i++) {
      const x = random() * 512,
        y = random() * 512;
      c.fillStyle = random() > 0.5 ? "#58646919" : "#ffffff37";
      c.save();
      c.translate(x, y);
      c.rotate(0.32 * Math.sin(y * 0.049) + 0.17 * Math.sin(x * 0.02454));
      c.fillRect(0, 0, 1.5, 14 * random());
      c.restore();
    }
  }
  grain(c, 45, 11);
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
// Yield between maps so the page keeps painting while they are woven. Nothing
// else draws from random() until this resolves, so the sequence is unchanged.
const breathe = () => new Promise((resolve) => setTimeout(resolve));
// Linear material data. Red stores relief and green stores microfacet
// roughness. Share one packed texture across every tint of a finish.
function finish(map, kind, roughness) {
  const size = map.image.width,
    ctx = canvas(size);
  ctx.drawImage(map.image, 0, 0);
  const pixels = ctx.getImageData(0, 0, size, size),
    data = pixels.data;
  const timber = kind === "floor" || kind === "wood";
  const cloth = ["fabric", "knit", "velvet", "rug"].includes(kind);
  let mean = 0;
  for (let i = 0; i < data.length; i += 4) mean += data[i];
  mean /= size * size;
  for (let y = 0, i = 0; y < size; y++) {
    const row = Math.cos(((2 * Math.PI * y) / size) * 16);
    for (let x = 0; x < size; x++, i += 4) {
      const grain = (data[i] - mean) / 255;
      // Yarn crosses over and under the warp independently of the rug print.
      const thread = cloth
        ? 0.11 *
          Math.cos((Math.PI * (x + y)) / 2) *
          Math.sin((Math.PI * (x - y)) / 4)
        : 0;
      const relief = kind === "rug" ? thread : grain + thread;
      data[i] = 128 + 255 * relief;
      data[i + 1] =
        255 *
        (roughness -
          (timber ? 0.61 : 0.32) * relief +
          (kind === "floor" ? 0.023 * row : 0));
      data[i + 2] = 0;
    }
  }
  ctx.putImageData(pixels, 0, 0);
  const packed = texture(ctx);
  packed.colorSpace = "";
  return packed;
}

export async function surfaces() {
  seed = 71;
  const maps = [];
  for (const make of [
    fabric,
    () => timber(false),
    () => timber(true),
    rug,
    stone,
    () => textile(false),
    () => textile(true),
  ]) {
    maps.push(make());
    await breathe();
  }
  const [cloth, oak, floor, woven, quartz, velvet, knit] = maps;
  const plaster = canvas();
  plaster.fillStyle = "#f8f6f2";
  plaster.fillRect(0, 0, 512, 512);
  grain(plaster, 12);
  const paint = texture(plaster);
  const cache = new Map(),
    finishes = new Map();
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
      wood: [oak, 0.51, 1.25, 0.002],
      floor: [floor, 0.44, 2.65, 0.0018],
      fabric: [cloth, 0.91, 0.38, 0.0011],
      knit: [knit, 0.98, 0.28, 0.003],
      velvet: [velvet, 0.933, 0.435, 0.0015],
      rug: [woven, 0.97, 1, 0.002],
      wall: [paint, 0.83, 1.1, 0.0015],
      stone: [quartz, 0.29, 0.62, 0.001],
      metal: [null, 0.32, 1, 0],
      screen: [null, 0.14, 1, 0],
    }[kind];
    if (settings) {
      const [map, roughness, length, bumpScale] = settings;
      m.map = map;
      if (map) {
        if (!finishes.has(kind))
          finishes.set(kind, finish(map, kind, roughness));
        m.bumpMap = m.roughnessMap = finishes.get(kind);
      }
      m.bumpScale = bumpScale;
      m.roughness = map ? 1 : roughness;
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

// Prefilter the live linear HDR image before sampling it. Fresnel depends on
// the eye position at each fragment, including in Walk and off-axis views.
function mirror(geometry, width, height, finish) {
  const mirror = new T.Reflector(geometry, {
    textureWidth: width,
    textureHeight: height,
    multisample: 0,
    clipBias: 0.001,
  });
  const target = mirror.getRenderTarget().texture;
  target.generateMipmaps = true;
  target.minFilter = T.LinearMipmapLinearFilter;
  const m = mirror.material;
  m.vertexShader = `
    uniform mat4 textureMatrix;
    varying vec4 projected;
    varying vec3 eye;
    varying vec2 local;
    void main(){
      projected=textureMatrix*vec4(position,1.);
      eye=(cameraPosition-(modelMatrix*vec4(position,1.)).xyz)*mat3(modelMatrix);
      local=position.xy;
      gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);
    }`;
  m.fragmentShader = `
    uniform sampler2D tDiffuse;
    varying vec4 projected;
    varying vec3 eye;
    varying vec2 local;
    void main(){
      vec2 uv=projected.xy/projected.w;
      float cosine=clamp(normalize(eye).z,0.,1.);
      float rim=pow(1.-cosine,5.);
      ${finish}
    }`;
  return mirror;
}

export function reflections(scene, panes, hdr) {
  const glass = mirror(
    T.mergeGeometries(panes),
    768,
    512,
    `
    vec3 pane=textureLod(tDiffuse,uv,.65).rgb;
    // Weaker return from the second glass interface.
    vec2 offset=.002*normalize(eye).xy;
    pane=mix(pane,textureLod(tDiffuse,uv+offset,1.6).rgb,.19);
    gl_FragColor=vec4(vec3(.001,.002,.005)+mix(.091,.66,rim)*pane/(1.+.15*pane),1.);
  `,
  );
  glass.position.z = -2.29;
  const tv = mirror(
    new T.PlaneGeometry(1.069, 0.58),
    512,
    288,
    `
    vec3 panel=textureLod(tDiffuse,uv,1.9).rgb;
    gl_FragColor=vec4(vec3(.001,.001,.002)+mix(.052,.36,rim)*panel/(1.+.24*panel),1.);
  `,
  );
  tv.rotation.y = Math.PI / 2;
  tv.position.set(-5.152, 0.74, -0.88);
  // Match the flat portion of the Blender walnut top. The transparent
  // clearcoat leaves the underlying grain, contact shadows and bevel intact.
  const table = mirror(
    new T.PlaneGeometry(0.96, 0.96),
    384,
    256,
    `
    float edge=1.-smoothstep(.458,.479,length(local));
    if(edge<=0.)discard;
    vec3 varnish=textureLod(tDiffuse,uv,3.6+cosine).rgb;
    gl_FragColor=vec4(varnish,edge*mix(.055,.48,rim));
  `,
  );
  table.rotation.x = -Math.PI / 2;
  table.position.set(-3.1, 0.492, -0.54);
  table.material.transparent = true;
  table.material.depthWrite = false;
  // Never nest reflection renders. Restore the current quality/daylight state.
  const mirrors = [glass, tv, table];
  for (const surface of mirrors) {
    // Match the main render target on GPUs without floating-point attachments.
    if (!hdr) surface.getRenderTarget().texture.type = T.UnsignedByteType;
    const render = surface.onBeforeRender;
    surface.onBeforeRender = function (...args) {
      const visible = mirrors.map((m) => m.visible);
      for (const m of mirrors) m.visible = false;
      try {
        render.apply(this, args);
      } finally {
        mirrors.forEach((m, i) => (m.visible = visible[i]));
      }
    };
    scene.add(surface);
  }
  return (enabled, day) => {
    glass.visible = enabled && !day;
    tv.visible = table.visible = enabled;
  };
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
        if (!["position", "normal", "uv", "color"].includes(a))
          g.deleteAttribute(a);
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
  sun.shadow.radius = 5.5;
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
      gl_FragColor=vec4(vec3(.001,.002,.005)+level*exterior,1.);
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
