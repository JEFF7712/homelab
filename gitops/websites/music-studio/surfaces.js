// Finishes for the traced room. bake/model.py owns the table of colours,
// roughness and maps; this module turns each entry into one HDR material.
import * as T from "/three.js";
import { lightCode, pass, painter, squash } from "/light.js";
import { pixels } from "/pack.js";

const FACE = 64;
const PROBE = 128;
// Reflection probes: centre, then the box its reflections are fitted to.
const PROBES = [
  { at: [-3.25, 1.25, -0.45], min: [-5.38, 0, -2.28], max: [-0.9, 2.51, 1.68] },
  { at: [0.35, 1.45, 0.1], min: [-1.3, 0, -2.28], max: [2.6, 2.51, 1.3] },
  { at: [0.8, 1.35, 2.65], min: [-0.5, 0, 1.6], max: [3.6, 2.51, 3.9] },
];

function detail(image) {
  // Three stacked grey planes become one linear RGB texture.
  const size = image.width,
    data = new Uint8Array(size * size * 4);
  for (let k = 0; k < 3; k++)
    for (let y = 0; y < size; y++)
      for (let x = 0; x < size; x++)
        data[4 * ((size - 1 - y) * size + x) + k] =
          image.data[4 * ((k * size + y) * size + x)];
  return texture(data, size, size, "");
}
function texture(data, w, h, space) {
  const map = new T.DataTexture(data, w, h, T.RGBAFormat, T.UnsignedByteType);
  map.wrapS = map.wrapT = T.RepeatWrapping;
  map.minFilter = T.LinearMipmapLinearFilter;
  map.magFilter = T.LinearFilter;
  map.generateMipmaps = true;
  map.anisotropy = 8;
  map.colorSpace = space;
  map.needsUpdate = true;
  return map;
}
function colour(image) {
  const { width: w, height: h, data } = image;
  const flipped = new Uint8Array(data.length);
  const mean = [0, 0, 0];
  for (let y = 0; y < h; y++)
    flipped.set(data.subarray(y * w * 4, (y + 1) * w * 4), (h - 1 - y) * w * 4);
  let n = 0;
  for (let i = 0; i < data.length; i += 4 * 97, n++)
    for (let k = 0; k < 3; k++) mean[k] += (data[i + k] / 255) ** 2.2;
  return {
    map: texture(flipped, w, h, T.SRGBColorSpace),
    mean: mean.map((t) => t / n),
  };
}

const vertexShader = `
  in vec2 light;
  out vec3 world;out vec3 normalW;out vec2 metres;out vec2 lightUV;
  void main(){
    world=(modelMatrix*vec4(position,1.)).xyz;
    normalW=normal;metres=uv;lightUV=light;
    gl_Position=projectionMatrix*viewMatrix*vec4(world,1.);
  }`;

const octahedron = `
  vec2 toOct(vec3 d){
    d/=abs(d.x)+abs(d.y)+abs(d.z);
    vec2 p=d.y>=0.?d.xz:(1.-abs(d.zx))*vec2(d.x>=0.?1.:-1.,d.z>=0.?1.:-1.);
    return p*.5+.5;
  }`;

export async function installSurfaces(renderer, files, table, light) {
  const decoded = new Map();
  const load = (name, make) => {
    if (!decoded.has(name))
      decoded.set(
        name,
        files.has(name) ? pixels(files.get(name)).then(make) : null,
      );
    return decoded.get(name);
  };
  const probes = PROBES.map(
    () =>
      new T.WebGLRenderTarget(PROBE, PROBE, {
        type: T.HalfFloatType,
        depthBuffer: false,
        generateMipmaps: true,
        minFilter: T.LinearMipmapLinearFilter,
      }),
  );
  const shared = {
    probe0: { value: probes[0].texture },
    probe1: { value: probes[1].texture },
    probe2: { value: probes[2].texture },
    glow: { value: new T.Vector3() },
    fine: { value: true },
  };
  const materials = {};
  const albedo = {};
  await Promise.all(
    Object.entries(table).map(async ([name, f]) => {
      const [map, grain] = await Promise.all([
        f.map && load(f.map + ".webp", colour),
        (f.detail || f.map) && load((f.detail ?? f.map) + "-d.webp", detail),
      ]);
      const base = new T.Color(f.color);
      // The bake used the plain finish colour, so the map keeps its average.
      const tint = new T.Vector3(base.r, base.g, base.b);
      if (map && f.map !== "art")
        tint.set(
          ...tint.toArray().map((t, k) => t / Math.max(0.02, map.mean[k])),
        );
      const make = (atlas) => {
        const turned = ["floor", "oak", "elm", "birch"].includes(name);
        const defines = {};
        if (map) defines.MAP = 1;
        if (grain) defines.GRAIN = 1;
        if (f.glass) defines.GLASS = 1;
        if (turned) defines.TURNED = 1;
        if (f.rough < 0.66 || f.metal) defines.SHINY = 1;
        if (f.sheen) defines.SHEEN = 1;
        return new T.ShaderMaterial({
          glslVersion: T.GLSL3,
          side: T.DoubleSide,
          transparent: !!f.glass,
          depthWrite: !f.glass,
          defines,
          uniforms: {
            ...light.atlases[atlas].uniforms,
            ...shared,
            glow: { value: new T.Vector3() },
            map: { value: map?.map ?? null },
            grain: { value: grain ?? null },
            tint: { value: tint },
            rough: { value: f.rough },
            metal: { value: f.metal ?? 0 },
            relief: { value: f.relief ?? 0 },
            sheen: { value: f.sheen ?? 0 },
            glass: { value: f.glass ?? 1 },
            tile: { value: f.tile ?? 1 },
          },
          vertexShader,
          fragmentShader: `
          precision highp float;
          in vec3 world;in vec3 normalW;in vec2 metres;in vec2 lightUV;
          out vec4 color;
          uniform sampler2D map,grain,bounced,probe0,probe1,probe2;
          uniform highp sampler2DArray sunMap,seen;
          uniform vec3 tint,glow,sunTint;
          uniform float rough,metal,relief,sheen,glass,tile,sunScale;
          uniform bool fine;
          ${lightCode(light.count)}
          ${octahedron}
          ${squash}
          vec3 look(sampler2D probe,vec3 d,vec3 at,vec3 lo,vec3 hi,float lod){
            // Fit the ray to the room box before reading its probe.
            vec3 t=max((hi-world)/d,(lo-world)/d);
            vec3 q=world+d*max(.05,min(t.x,min(t.y,t.z)))-at;
            return textureLod(probe,toOct(normalize(q)),lod).rgb;
          }
          vec3 around(vec3 d,float lod){
            d+=vec3(1e-4);
            float kitchen=smoothstep(1.35,1.75,world.z)*step(-1.,world.x);
            float east=smoothstep(-1.5,-.7,world.x);
            vec3 c=vec3(0.);
            ${PROBES.map((p, i) => {
              const v = (a) => `vec3(${a.map((t) => t.toFixed(3)).join()})`;
              const w = [
                "(1.-kitchen)*(1.-east)",
                "(1.-kitchen)*east",
                "kitchen",
              ][i];
              return `{float w=${w};if(w>0.)c+=w*look(probe${i},d,${v(p.at)},${v(p.min)},${v(p.max)},lod);}`;
            }).join("\n")}
            return c;
          }
          void main(){
            vec3 eye=normalize(cameraPosition-world);
            vec3 n=normalize(normalW);
            if(dot(n,eye)<0.&&!gl_FrontFacing)n=-n;
            #ifdef TURNED
            vec2 uv=vec2(metres.y,metres.x);
            #else
            vec2 uv=metres;
            #endif
            vec3 base=tint;
            #ifdef MAP
            base*=texture(map,${["rug", "art"].includes(f.map) ? "uv" : "uv/tile"}).rgb;
            #endif
            float roughness=rough;
            #ifdef GRAIN
            vec3 g=texture(grain,uv/tile${f.map === "rug" ? "*vec2(3.02,2.12)" : ""}).rgb;
            base*=${f.map && files.has(f.map + ".webp") && f.map !== "rug" ? "1." : "g.b*2."};
            // Tangents from screen derivatives of the metre UVs.
            vec3 px=dFdx(world),py=dFdy(world);vec2 ux=dFdx(uv),uy=dFdy(uv);
            float det=ux.x*uy.y-uy.x*ux.y;
            if(abs(det)>1e-14){
              vec3 tu=normalize((px*uy.y-py*ux.y)*sign(det)),tv=normalize((py*ux.x-px*uy.x)*sign(det));
              vec2 slope=(g.rg*2.-1.)*relief;
              n=normalize(n+tu*slope.x+tv*slope.y);
              roughness=clamp(roughness+.18*(.5-g.b),.04,1.);
            }
            #endif
            // Fine or curved parts blur their highlights instead of sparkling.
            vec3 nx=dFdx(n),ny=dFdy(n);
            float a2=roughness*roughness;
            roughness=sqrt(sqrt(min(1.,a2*a2+min(.35,.6*(dot(nx,nx)+dot(ny,ny))))));
            float ne=max(1e-3,dot(n,eye));
            vec3 irradiance=texture(bounced,lightUV).rgb;
            vec3 s=texture(sunMap,vec3(lightUV,0.)).rgb;
            irradiance+=s*s*sunScale*sunTint;
            #ifdef GLASS
            irradiance=vec3(0.);
            #endif
            vec3 direct=vec3(0.),gloss=vec3(0.),f0=mix(vec3(.04),base,metal);
            #ifdef SHINY
            bool shiny=fine||roughness<.3;
            #else
            bool shiny=false;
            #endif
            railLight(seen,world,n,eye,roughness,f0,lightUV,shiny,direct,gloss);
            irradiance+=direct;
            vec3 radiance=base*(1.-metal)*irradiance*.31831;
            #ifdef SHEEN
            // Nap catches light at grazing angles, tinted toward white.
            float edge=pow(1.-ne,2.6);
            radiance+=sheen*edge*irradiance*.31831*mix(sqrt(base),vec3(1.),.12)*.42;
            #endif
            #ifdef SHINY
            // Split-sum fit for the mirrored surroundings.
            vec4 r=roughness*vec4(-1.,-.0275,-.572,.022)+vec4(1.,.0425,1.04,-.04);
            float a=min(r.x*r.x,exp2(-9.28*ne))*r.x+r.y;
            vec2 ab=vec2(-1.04,1.04)*a+r.zw;
            vec3 env=around(reflect(-eye,n),roughness*6.);
            // Corners that see little light also reflect little.
            float shade=clamp(dot(irradiance,vec3(.33))/(3.1416*max(1e-5,dot(env,vec3(.33)))),0.,1.);
            radiance+=(env*(f0*ab.x+ab.y))*mix(.35,1.,shade)+gloss;
            #endif
            radiance+=glow;
            #ifdef GLASS
            float f=f0.x+(1.-f0.x)*pow(1.-ne,5.);
            color=vec4(squash(radiance),clamp(glass+f,0.,1.));
            #else
            color=vec4(squash(radiance),1.);
            #endif
          }`,
        });
      };
      albedo[name] = {
        tint: base,
        make,
      };
    }),
  );
  function material(name, atlas) {
    const key = atlas + name;
    return (materials[key] ??= albedo[name].make(atlas));
  }

  // Photograph the static room once from each probe. Every frame only the
  // light on those 24,576 texels is worked out again.
  const paint = painter(renderer);
  const shots = PROBES.map(({ at }, index) => {
    const kept = ["base", "place", "turn"].map(
      () =>
        new T.WebGLRenderTarget(PROBE, PROBE, {
          type: T.FloatType,
          depthBuffer: false,
          minFilter: T.NearestFilter,
          magFilter: T.NearestFilter,
        }),
    );
    const relight = pass(
      {
        base: { value: kept[0].texture },
        place: { value: kept[1].texture },
        turn: { value: kept[2].texture },
        ...Object.fromEntries(
          ["table", "runStart", "runAxis", "power"].map((k) => [
            k,
            light.atlases.shell.uniforms[k],
          ]),
        ),
        ...Object.fromEntries(
          ["furniture", "shell"].flatMap((a) =>
            ["seen", "bounced", "sunMap", "sunScale", "sunTint"].map((k) => [
              a + k,
              light.atlases[a].uniforms[k],
            ]),
          ),
        ),
      },
      `
      uniform sampler2D base,place,turn,furniturebounced,shellbounced;
      uniform highp sampler2DArray furnitureseen,shellseen,furnituresunMap,shellsunMap;
      uniform float furnituresunScale;uniform vec3 furnituresunTint;
      uniform float shellsunScale;uniform vec3 shellsunTint;
      ${lightCode(light.count)}
      void main(){
        vec4 b=texture(base,v),p=texture(place,v),t=texture(turn,v);
        if(b.a<.5){color=vec4(0.);return;}
        vec2 uv=vec2(p.w,t.w);
        vec3 e=vec3(0.),g=vec3(0.),n=normalize(t.xyz);
        if(b.a<1.5){
          vec3 s=texture(furnituresunMap,vec3(uv,0.)).rgb;
          e=texture(furniturebounced,uv).rgb+s*s*furnituresunScale*furnituresunTint;
          railLight(furnitureseen,p.xyz,n,n,1.,vec3(0.),uv,false,e,g);
        }else{
          vec3 s=texture(shellsunMap,vec3(uv,0.)).rgb;
          e=texture(shellbounced,uv).rgb+s*s*shellsunScale*shellsunTint;
          railLight(shellseen,p.xyz,n,n,1.,vec3(0.),uv,false,e,g);
        }
        color=vec4(b.rgb*e*.31831,1.);
      }`,
    );
    return { at, kept, relight, target: probes[index] };
  });
  function photograph(scene) {
    const cube = new T.WebGLCubeRenderTarget(FACE * 2, {
      type: T.FloatType,
      minFilter: T.NearestFilter,
      magFilter: T.NearestFilter,
      generateMipmaps: false,
    });
    const camera = new T.CubeCamera(0.05, 30, cube);
    const kind = { value: 0 };
    const swapped = new Map();
    const hidden = [];
    scene.traverse((mesh) => {
      if (!mesh.isMesh) return;
      const { finish, atlas } = mesh.userData;
      if (!finish || table[finish].glass) {
        if (mesh.visible) hidden.push(mesh);
        mesh.visible = false;
        return;
      }
      swapped.set(mesh, mesh.material);
      mesh.material = new T.ShaderMaterial({
        glslVersion: T.GLSL3,
        side: T.DoubleSide,
        uniforms: {
          kind,
          tint: { value: albedo[finish].tint },
          atlas: { value: atlas === "shell" ? 2 : 1 },
        },
        vertexShader,
        fragmentShader: `
        in vec3 world;in vec3 normalW;in vec2 metres;in vec2 lightUV;
        out vec4 color;uniform int kind;uniform vec3 tint;uniform float atlas;
        void main(){
          vec3 n=normalize(normalW);
          color=kind==0?vec4(tint,atlas):kind==1?vec4(world,lightUV.x):vec4(n,lightUV.y);
        }`,
      });
    });
    const unfold = pass(
      { cube: { value: cube.texture } },
      `uniform samplerCube cube;
      void main(){
        vec2 p=v*2.-1.;
        vec3 d=vec3(p.x,1.-abs(p.x)-abs(p.y),p.y);
        if(d.y<0.)d.xz=(1.-abs(d.zx))*vec2(d.x>=0.?1.:-1.,d.z>=0.?1.:-1.);
        // Cube maps are left-handed.
        d=normalize(d);color=textureLod(cube,vec3(-d.x,d.yz),0.);
      }`,
    );
    const clear = renderer.getClearAlpha();
    renderer.setClearAlpha(0);
    for (const { at, kept } of shots) {
      camera.position.set(...at);
      kept.forEach((target, k) => {
        kind.value = k;
        camera.update(renderer, scene);
        paint.paint(unfold, target);
      });
    }
    renderer.setClearAlpha(clear);
    for (const [mesh, original] of swapped) {
      mesh.material.dispose();
      mesh.material = original;
    }
    for (const mesh of hidden) mesh.visible = true;
    cube.dispose();
    renderer.setRenderTarget(null);
  }
  return {
    material,
    photograph,
    shared,
    update() {
      for (const { relight, target } of shots) paint.paint(relight, target);
    },
  };
}

// Prefilter the live linear HDR image before sampling it.
function mirror(geometry, width, height, finish) {
  const plane = new T.Reflector(geometry, {
    textureWidth: width,
    textureHeight: height,
    multisample: 0,
    clipBias: 0.001,
  });
  const image = plane.getRenderTarget().texture;
  image.type = T.HalfFloatType;
  image.generateMipmaps = true;
  image.minFilter = T.LinearMipmapLinearFilter;
  const m = plane.material;
  m.vertexShader = `
    uniform mat4 textureMatrix;
    varying vec4 projected;varying vec3 eye,point;
    void main(){
      projected=textureMatrix*vec4(position,1.);
      point=(modelMatrix*vec4(position,1.)).xyz;
      eye=(cameraPosition-point)*mat3(modelMatrix);
      gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);
    }`;
  m.fragmentShader = `
    uniform sampler2D tDiffuse;
    varying vec4 projected;varying vec3 eye,point;
    uniform float day,live;
    ${squash}
    ${finish}`;
  m.uniforms.day = { value: 0 };
  m.uniforms.live = { value: 1 };
  return plane;
}

const outdoors = `
  float hash(vec2 p){return fract(sin(dot(p,vec2(17.13,43.71)))*17914.47);}
  float roofs(float b,float scale,float seed){return hash(vec2(floor(b*scale),seed));}
  float cloud(vec2 p){
    vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);
    return mix(mix(hash(i),hash(i+vec2(1.,0.)),f.x),mix(hash(i+vec2(0.,1.)),hash(i+1.),f.x),f.y);
  }
  vec3 outside(vec3 ray){
    float b=atan(ray.x,-ray.z),up=ray.y/max(.2,length(ray.xz));
    // Winter sky by day; sodium haze over the street by night.
    vec3 noon=mix(vec3(2.5,2.6,2.7),vec3(.75,1.35,2.4),smoothstep(-.02,.6,up));
    vec3 dusk=mix(vec3(.0013,.0009,.0010),vec3(.00012,.00022,.0006),smoothstep(-.02,.42,up));
    vec3 c=mix(dusk,noon,day);
    for(int i=0;i<3;i++){
      // Far towers first, then nearer and lower blocks.
      float k=float(i),scale=8.+4.*k,cell=floor(b*scale),x=fract(b*scale);
      float size=roofs(b,scale,k);
      float roof=(.115-.04*k)*size*size-.012-.028*k+.008*step(.62,x)*roofs(b,scale,k+9.);
      if(up<roof&&size>.22){
        vec2 grid=vec2(x*(11.-2.*k),(up+.4)*(118.-26.*k)),w=fract(grid);
        float pane=step(.3,w.x)*step(w.x,.7)*step(.3,w.y)*step(w.y,.72);
        float tone=hash(vec2(cell,k+3.));
        vec3 wall=mix(vec3(.62,.62,.64),mix(vec3(.46,.33,.27),vec3(.52,.49,.45),step(.45,tone)),.4+.25*k);
        float busy=hash(vec2(cell,k+17.));
        float on=step(.97-.3*busy*busy,hash(floor(grid)+cell*7.+k*31.));
        vec3 lamp=mix(vec3(1.,.52,.2),vec3(.7,.82,1.),step(.82,hash(floor(grid)+5.)));
        vec3 night=wall*.0005+pane*on*lamp*.02*(.3+hash(floor(grid)+2.));
        // Winter haze keeps the distance pale.
        c=mix(night,mix(wall*(1.1-.22*pane),noon,.42-.16*k),day);
      }
    }
    // Bare treetops and the street behind them fill the lower panes.
    vec2 q=vec2(b,up)*26.;
    float crown=-.045+.05*(cloud(vec2(b*9.,1.))-.5)+.05*(cloud(vec2(b*38.,4.))-.5);
    float twig=cloud(q*vec2(1.6,1.))*.6+cloud(q*vec2(5.3,3.1))*.4;
    float cover=smoothstep(crown+.03,crown-.05,up+.05*(twig-.5));
    vec3 light=vec3(.0065,.0032,.0011)*pow(max(0.,1.-9.*length(vec2(fract(b*2.3)-.5,.55*(up+.33)*2.3))),2.);
    c=mix(c,mix(vec3(.00022,.0002,.00022)*(1.+twig)+light,mix(vec3(.56,.49,.41),noon,.18)*(.55+.62*twig),day),cover*.96);
    return c;
  }`;

export function glazing(scene, scan) {
  const faces = { north: [], west: [], other: [] };
  for (const [name, [vertices]] of Object.entries(scan)) {
    if (!name.startsWith("Window") && name !== "Door3") continue;
    const box = new T.Box3().setFromPoints(
      vertices.map((p) => new T.Vector3(...p)),
    );
    const c = box.getCenter(new T.Vector3()),
      s = box.getSize(new T.Vector3());
    if (s.x > s.z)
      faces.north.push(new T.PlaneGeometry(s.x, s.y).translate(c.x, c.y, 0));
    else if (c.x < 0)
      faces.west.push(new T.PlaneGeometry(s.z, s.y).translate(-c.z, c.y, 0));
    else faces.other.push([c, s]);
  }
  const pane = `
    ${outdoors}
    void main(){
      vec2 uv=projected.xy/projected.w;
      float cosine=clamp(normalize(eye).z,0.,1.);
      // Two panes: a sharp return and a weaker, offset one.
      float f=.042+.958*pow(1.-cosine,5.);
      vec3 near=unsquash(textureLod(tDiffuse,uv,0.).rgb);
      vec3 far=unsquash(textureLod(tDiffuse,uv+.0035*normalize(eye).xy,1.4).rgb);
      vec3 back=f*(near+.75*(1.-f)*far)*live;
      gl_FragColor=vec4(squash((1.-f)*.86*outside(normalize(point-cameraPosition))+back),1.);
    }`;
  const north = mirror(T.mergeGeometries(faces.north), 768, 512, pane);
  north.position.z = -2.35;
  const west = mirror(T.mergeGeometries(faces.west), 384, 384, pane);
  west.rotation.y = Math.PI / 2;
  west.position.x = -5.45;
  const tv = mirror(
    new T.PlaneGeometry(0.94, 0.53),
    512,
    288,
    `void main(){
      vec2 uv=projected.xy/projected.w;
      float cosine=clamp(normalize(eye).z,0.,1.);
      float f=.035+.965*pow(1.-cosine,5.);
      vec3 panel=mix(unsquash(textureLod(tDiffuse,uv,1.6).rgb),unsquash(textureLod(tDiffuse,uv,4.).rgb),.35);
      gl_FragColor=vec4(squash(vec3(.00008)+f*panel*live),1.);
    }`,
  );
  tv.rotation.y = Math.PI / 2;
  tv.position.set(-5.1752, 0.806, -0.92);
  const mirrors = [north, west, tv];
  // The hallway window is far from every strip; it only shows the street.
  for (const [c, s] of faces.other) {
    const m = new T.Mesh(
      new T.PlaneGeometry(s.z, s.y),
      new T.ShaderMaterial({
        uniforms: { day: { value: 0 } },
        side: T.DoubleSide,
        vertexShader:
          "varying vec3 point;void main(){point=(modelMatrix*vec4(position,1.)).xyz;gl_Position=projectionMatrix*viewMatrix*vec4(point,1.);}",
        fragmentShader: `varying vec3 point;uniform float day;${squash}${outdoors}
        void main(){gl_FragColor=vec4(squash(.8*outside(normalize(point-cameraPosition))),1.);}`,
      }),
    );
    m.position.copy(c);
    m.rotation.y = -Math.PI / 2;
    scene.add(m);
    faces.sheet = m;
  }
  for (const plane of mirrors) {
    const render = plane.onBeforeRender;
    // Never nest reflection renders.
    plane.onBeforeRender = function (...args) {
      if (!plane.material.uniforms.live.value) return;
      const visible = mirrors.map((m) => m.visible);
      for (const m of mirrors) m.visible = false;
      try {
        render.apply(this, args);
      } finally {
        mirrors.forEach((m, i) => (m.visible = visible[i]));
      }
    };
    scene.add(plane);
  }
  return (live, day) => {
    for (const plane of mirrors) {
      plane.material.uniforms.live.value = live ? 1 : 0;
      plane.material.uniforms.day.value = day;
    }
    if (faces.sheet) faces.sheet.material.uniforms.day.value = day;
  };
}

// Opal tubes: bright, faintly limb-darkened cylinders fed straight from the
// LED texture.
export function tubes(scene, strips, light) {
  for (const strip of strips) {
    const curve = new T.CurvePath();
    for (let i = 1; i < strip.path.length; i++)
      curve.add(
        new T.LineCurve3(
          new T.Vector3(...strip.path[i - 1]),
          new T.Vector3(...strip.path[i]),
        ),
      );
    strip.curve = curve;
    strip.core = new T.Mesh(
      new T.TubeGeometry(curve, strip.path.length > 2 ? 160 : 2, 0.0095, 12),
      new T.ShaderMaterial({
        glslVersion: T.GLSL3,
        uniforms: {
          leds: { value: light.leds },
          first: { value: strip.offset },
          count: { value: strip.n },
          ambient: { value: 0 },
        },
        vertexShader: `out float along;out vec3 n,e;
        void main(){along=uv.x;vec4 p=modelMatrix*vec4(position,1.);n=normal;e=cameraPosition-p.xyz;gl_Position=projectionMatrix*viewMatrix*p;}`,
        fragmentShader: `in float along;in vec3 n,e;out vec4 color;
        uniform sampler2D leds;uniform float first,count,ambient;${squash}
        vec3 led(float i){return texelFetch(leds,ivec2(int(first+clamp(i,0.,count-1.)),0),0).rgb;}
        void main(){
          float x=along*(count-1.),i=floor(x);
          vec3 c=mix(led(i),led(i+1.),smoothstep(0.,1.,x-i));
          float cosine=max(0.,dot(normalize(n),normalize(e)));
          color=vec4(squash(c*(.62+.38*sqrt(cosine))+vec3(.8,.82,.85)*ambient*(.5+.5*cosine)),1.);
        }`,
      }),
    );
    scene.add(strip.core);
  }
}
