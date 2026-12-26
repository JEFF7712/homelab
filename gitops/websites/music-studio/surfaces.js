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

// Fills only the depth buffer, so that each pixel lights one surface and not
// everything behind it. Pushed back a hair: the surface itself must pass.
export const depthOnly = () =>
  new T.ShaderMaterial({
    glslVersion: T.GLSL3,
    side: T.DoubleSide,
    colorWrite: false,
    polygonOffset: true,
    polygonOffsetFactor: 1,
    polygonOffsetUnits: 2,
    vertexShader: `void main(){
      vec3 world=(modelMatrix*vec4(position,1.)).xyz;
      gl_Position=projectionMatrix*viewMatrix*vec4(world,1.);
    }`,
    fragmentShader: "out vec4 color;void main(){color=vec4(0.);}",
  });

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
    floorMap: { value: null },
    floorMatrix: { value: null },
    floorLive: { value: false },
    plain: { value: false },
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
        const ground = name === "floor" || name === "tile";
        const defines = {};
        if (map) defines.MAP = 1;
        if (grain) defines.GRAIN = 1;
        if (f.glass) defines.GLASS = 1;
        if (f.turn) defines.TURNED = 1;
        if (ground) defines.GROUND = 1;
        if (name === "wall") defines.WALL = 1;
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
            tile: {
              value: new T.Vector2(
                ...[f.tile ?? 1, f.tile ?? 1].flat().slice(-2),
              ),
            },
          },
          vertexShader,
          fragmentShader: `
          precision highp float;
          in vec3 world;in vec3 normalW;in vec2 metres;in vec2 lightUV;
          out vec4 color;
          uniform sampler2D map,grain,bounced,probe0,probe1,probe2;
          uniform highp sampler2DArray sunMap,seen;
          uniform vec3 tint,glow,sunTint;
          uniform float rough,metal,relief,sheen,glass,sunScale;uniform vec2 tile;
          uniform bool fine,plain;
          #ifdef GROUND
          uniform sampler2D floorMap;uniform mat4 floorMatrix;uniform bool floorLive;
          #endif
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
            base*=texture(map,${f.fit || f.map === "art" ? "uv" : "uv/tile"}).rgb;
            #endif
            float roughness=rough;
            #ifdef WALL
            // Years of living: faint clouding, and scuffs along the skirting.
            float cloud=sin(world.x*3.1+2.*sin(world.y*2.3))*sin(world.z*2.7+1.7*sin(world.y*3.1));
            float scuff=smoothstep(.55,.08,world.y)*(.5+.5*sin(world.x*17.+world.z*13.+5.*sin(world.y*9.)));
            base*=1.-.022*cloud-.05*scuff;
            #endif
            #ifdef GRAIN
            // Reflections are too soft to show the weave.
            if(!plain){
            vec3 g=texture(grain,uv/tile${f.fit ? `*vec2(${f.fit.map((t) => t.toFixed(2)).join()})` : ""}).rgb;
            base*=${f.map && files.has(f.map + ".webp") && !f.fit ? "1." : "g.b*2."};
            // Tangents from screen derivatives of the metre UVs.
            vec3 px=dFdx(world),py=dFdy(world);vec2 ux=dFdx(uv),uy=dFdy(uv);
            float det=ux.x*uy.y-uy.x*ux.y;
            if(abs(det)>1e-14){
              vec3 tu=normalize((px*uy.y-py*ux.y)*sign(det)),tv=normalize((py*ux.x-px*uy.x)*sign(det));
              vec2 slope=(g.rg*2.-1.)*relief;
              n=normalize(n+tu*slope.x+tv*slope.y);
              roughness=clamp(roughness+.18*(.5-g.b),.04,1.);
            }
            }
            #endif
            // Fine or curved parts blur their highlights instead of sparkling.
            vec3 nx=dFdx(n),ny=dFdy(n);
            float a2=roughness*roughness;
            roughness=sqrt(sqrt(min(1.,a2*a2+min(.35,.6*(dot(nx,nx)+dot(ny,ny))))));
            float ne=max(1e-3,dot(n,eye));
            vec3 irradiance=texture(bounced,lightUV).rgb;
            if(sunTint.r>0.){
              vec3 s=texture(sunMap,vec3(lightUV,0.)).rgb;
              irradiance+=s*s*s*sunScale*sunTint;
            }
            #ifdef GLASS
            irradiance=vec3(0.);
            #endif
            vec3 direct=vec3(0.),gloss=vec3(0.),f0=mix(vec3(.04),base,metal);
            #ifdef SHINY
            bool shiny=fine||roughness<.3;
            #ifdef GROUND
            // The planar reflection already holds the strips.
            shiny=shiny&&!floorLive;
            #endif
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
            #ifdef GROUND
            if(floorLive){
              vec4 m=floorMatrix*vec4(world,1.);
              vec2 at=m.xy/m.w+(n.xz-normalW.xz)*.035;
              // Reflected height sits in alpha: contacts stay sharp and tall
              // things blur, as on satin laminate.
              float tall=textureLod(floorMap,at,2.).a*2.6;
              float lod=clamp(1.+3.4*sqrt(tall)*roughness*2.6,0.,5.2);
              vec2 step_=exp2(lod)*vec2(.0008,.0022);
              vec3 seenThere=vec3(0.);
              for(int i=0;i<4;i++){
                vec2 o=vec2(i<2?-.5:.5,i%2==0?-1.:1.)*step_;
                seenThere+=.25*unsquash(textureLod(floorMap,at+o,lod).rgb);
              }
              env=seenThere;shade=1.;
            }
            #endif
            radiance+=(env*(f0*ab.x+ab.y))*mix(.35,1.,shade)+gloss;
            #endif
            radiance+=glow;
            #ifdef GLASS
            float f=f0.x+(1.-f0.x)*pow(1.-ne,5.);
            color=vec4(squash(radiance),clamp(glass+f,0.,1.));
            #else
            // Alpha carries height for the floor reflection.
            color=vec4(squash(radiance),clamp(world.y/2.6,0.,1.));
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
  let turn = 0;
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
          ["table", "runStart", "runAxis", "peak"].map((k) => [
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
          e=texture(furniturebounced,uv).rgb+s*s*s*furnituresunScale*furnituresunTint;
          railLight(furnitureseen,p.xyz,n,n,1.,vec3(0.),uv,false,e,g);
        }else{
          vec3 s=texture(shellsunMap,vec3(uv,0.)).rgb;
          e=texture(shellbounced,uv).rgb+s*s*s*shellsunScale*shellsunTint;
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
      // Reflected surroundings change slowly enough to take turns.
      const next = shots[turn++ % shots.length];
      for (const shot of shots)
        if (shot === next || turn <= shots.length)
          paint.paint(shot.relight, shot.target);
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

// The neighbourhood by day and by night (bake/view.py), looked up by
// bearing and elevation so the view shifts correctly with every step.
const outdoors = `
  uniform sampler2D viewDay,viewNight;
  vec3 outside(vec3 ray){
    float bearing=degrees(atan(ray.x,-ray.z)),up=degrees(asin(clamp(ray.y,-1.,1.)));
    vec2 uv=vec2((bearing+190.)/270.,(up+38.)/70.);
    vec3 noon=texture2D(viewDay,uv).rgb,dark=texture2D(viewNight,uv).rgb;
    return mix(dark*.03,noon*.075,day);
  }`;

export async function glazing(renderer, scene, scan, files, shared) {
  const [viewDay, viewNight] = await Promise.all(
    ["view-day.webp", "view-night.webp"].map(async (name) => {
      const { map } = colour(await pixels(files.get(name)));
      map.wrapS = map.wrapT = T.ClampToEdgeWrapping;
      return { value: map };
    }),
  );
  const faces = { north: [], west: [] };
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
    // The scan's east "window" is a staircase, built in bake/model.py.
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
  north.position.z = -2.374;
  const west = mirror(T.mergeGeometries(faces.west), 384, 384, pane);
  west.rotation.y = Math.PI / 2;
  west.position.x = -5.474;
  const tv = mirror(
    new T.PlaneGeometry(0.94, 0.53),
    512,
    288,
    `void main(){
      vec2 uv=projected.xy/projected.w;
      float cosine=clamp(normalize(eye).z,0.,1.);
      float f=.035+.965*pow(1.-cosine,5.);
      vec3 panel=mix(unsquash(textureLod(tDiffuse,uv,1.6).rgb),unsquash(textureLod(tDiffuse,uv,4.).rgb),.35);
      gl_FragColor=vec4(squash(vec3(.00002)+f*panel*live),1.);
    }`,
  );
  tv.rotation.y = Math.PI / 2;
  tv.position.set(-5.1752, 0.806, -0.92);
  const mirrors = [north, west, tv];
  for (const plane of [north, west])
    Object.assign(plane.material.uniforms, { viewDay, viewNight });
  // The floor is a mirror too, sampled by its own material rather than drawn.
  const floor = new T.Reflector(new T.PlaneGeometry(1, 1), {
    textureWidth: 896,
    textureHeight: 512,
    multisample: 0,
    clipBias: 0.001,
  });
  floor.rotation.x = -Math.PI / 2;
  floor.position.y = 0.0045;
  floor.updateMatrixWorld();
  const image = floor.getRenderTarget().texture;
  image.type = T.HalfFloatType;
  image.generateMipmaps = true;
  image.minFilter = T.LinearMipmapLinearFilter;
  const matrix = floor.material.uniforms.textureMatrix.value;
  const toLocal = floor.matrixWorld.clone().invert();
  shared.floorMap.value = image;
  shared.floorMatrix.value = matrix.clone();
  // Flat things on the floor would hide the room from below.
  const flat = [];
  scene.traverse((m) => {
    if (["floor", "tile", "rug", "bricks"].includes(m.userData.finish))
      flat.push(m);
  });
  // Each reflection redraws the room, so they take turns: the floor one
  // frame, a window or the television the next. A waiting mirror keeps the
  // matrix it was drawn with, so its image still sits in the right place.
  let nested = false,
    frame = 0,
    jumped = true,
    free = false;
  const drawn = new Map(mirrors.map((plane) => [plane, -1]));
  const seenLately = new Map(mirrors.map((plane) => [plane, -1]));
  const waiting = (plane) =>
    mirrors.some(
      (other) =>
        other !== plane &&
        seenLately.get(other) >= frame - 1 &&
        drawn.get(other) < drawn.get(plane),
    );
  function reflect(render) {
    nested = shared.plain.value = true;
    try {
      render();
    } finally {
      nested = shared.plain.value = false;
    }
  }
  for (const plane of mirrors) {
    const render = plane.onBeforeRender;
    // Never nest reflection renders.
    plane.onBeforeRender = function (...args) {
      // Inside another mirror, show what this one last held.
      if (nested || !plane.material.uniforms.live.value) return;
      const stale = jumped || seenLately.get(plane) < frame - 1;
      seenLately.set(plane, frame);
      if (!stale && (!free || waiting(plane))) return;
      free = false;
      drawn.set(plane, frame);
      reflect(() => render.apply(this, args));
    };
    scene.add(plane);
  }
  const eye = new T.Vector3(),
    turned = scene.quaternion.clone();
  return (live, day, camera) => {
    frame++;
    // A new preset leaves nothing worth keeping.
    jumped =
      camera.position.distanceTo(eye) > 0.4 ||
      camera.quaternion.angleTo(turned) > 0.35;
    eye.copy(camera.position);
    turned.copy(camera.quaternion);
    const due = live && (jumped || !shared.floorLive.value || frame % 2 === 0);
    free = !due;
    if (!live) shared.floorLive.value = false;
    if (due) {
      // Bound while it is drawn, the reflection may not also be sampled.
      shared.floorLive.value = false;
      const seen = flat.map((m) => m.visible);
      for (const m of flat) m.visible = false;
      camera.updateMatrixWorld();
      reflect(() => floor.onBeforeRender(renderer, scene, camera));
      flat.forEach((m, i) => (m.visible = seen[i]));
      shared.floorMatrix.value.multiplyMatrices(matrix, toLocal);
      shared.floorLive.value = true;
    }
    for (const plane of mirrors) {
      plane.material.uniforms.live.value = live ? 1 : 0;
      plane.material.uniforms.day.value = day;
    }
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
