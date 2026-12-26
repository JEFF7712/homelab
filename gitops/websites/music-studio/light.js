// Live light for the traced room. Light adds up, so bake/light.py traces each
// source once in white, and this module mixes the results every frame:
//   direct   an exact line integral per strip, from its individual LEDs,
//            dimmed by the traced share the furniture lets through
//   bounced  one traced map per source, tinted by its current colour
import * as T from "/three.js";
import { emitted } from "/diffusion.js";
import { pixels } from "/pack.js";

const RADIUS = 0.0095; // opal cover, the same as bake/lamps.py
const COLUMNS = 160;
const ROWS = 24;
const REACH = 7;

// Straight runs of each strip. The counter's hair-width corner piece only
// keeps its pixels in order.
export function runs(strips) {
  const out = [];
  strips.forEach(({ path, n }, strip) => {
    const points = path.map((p) => new T.Vector3(...p));
    const total = points
      .slice(1)
      .reduce((sum, p, i) => sum + p.distanceTo(points[i]), 0);
    let before = 0;
    for (let i = 1; i < points.length; i++) {
      const length = points[i].distanceTo(points[i - 1]);
      if (length > 0.1)
        out.push({
          strip,
          start: points[i - 1],
          axis: points[i]
            .clone()
            .sub(points[i - 1])
            .normalize(),
          length,
          before,
          pitch: total / (n - 1),
        });
      before += length;
    }
  });
  return out;
}

const table = `
  const float R=${RADIUS};
  // The middle of the table covers the strip itself, its ends the approach.
  float column(float x,float len){
    float u=x<0.?.2-.2*sqrt(min(1.,-x/${REACH}.)):x>len?.8+.2*sqrt(min(1.,(x-len)/${REACH}.)):.2+.6*x/len;
    return (.5+u*${COLUMNS - 1}.)/${COLUMNS}.;
  }
  float row(float r,float k,float count){
    float v=clamp(log(r/R)*${(1 / Math.log(REACH / RADIUS)).toFixed(6)},0.,1.);
    return (k*${ROWS}.+.5+v*${ROWS - 1}.)/(count*${ROWS}.);
  }
  float bulk(vec3 c){return dot(c,vec3(.3333));}`;

export const lightCode = (count) => `
  ${table}
  uniform sampler2D table;
  uniform vec4 runStart[${count}],runAxis[${count}];
  uniform float peak[12];
  float blocked(int strip,vec4 a,vec4 b,vec4 c){
    vec4 v=strip<4?a:strip<8?b:c;
    return v[strip&3];
  }
  // Irradiance and, for smooth finishes, the strips' own reflections.
  void railLight(highp sampler2DArray seen,vec3 p,vec3 n,vec3 eye,float rough,vec3 f0,vec2 lightUV,bool shiny,inout vec3 diffuse,inout vec3 gloss){
    vec4 sa=texture(seen,vec3(lightUV,0.)),sb=texture(seen,vec3(lightUV,1.)),sc=texture(seen,vec3(lightUV,2.));
    if(lightUV.x<0.)sa=sb=sc=vec4(1.);
    vec3 ray=reflect(-eye,n);
    float a=max(.004,rough*rough);
    for(int k=0;k<${count};k++){
      int strip=int(runAxis[k].w);
      float open=blocked(strip,sa,sb,sc),bright=peak[strip]*2.*R*runStart[k].w;
      if(bright<=0.)continue;
      vec3 axis=runAxis[k].xyz,d=runStart[k].xyz-p;
      float len=runStart[k].w,along=dot(d,axis);
      vec3 across=d-along*axis,near=d-clamp(along,-len,0.)*axis;
      // Most strips are blocked or too far to change a pixel's last bit.
      if(open*bright>1e-5*dot(near,near)){
        float r=max(R,length(across));
        vec4 t=texture(table,vec2(column(-along,len),row(r,float(k),${count}.)));
        diffuse+=open*t.rgb*max(0.,dot(n,across)/r+dot(n,axis)*t.a/max(1e-7,bulk(t.rgb)));
      }
      if(!shiny)continue;
      // Nearest point of the strip to the mirror ray, a lobe around it, and
      // the share of that lobe a thin cylinder fills.
      float b=dot(ray,axis);
      vec3 flatRay=ray-b*axis;
      float t=max(0.,dot(across,flatRay)/max(1e-4,dot(flatRay,flatRay)));
      float x=clamp(t*b-along,0.,len);
      vec3 l=d+x*axis;
      float dist=length(l);
      l/=dist;
      float facing=dot(n,l);
      if(facing<=0.)continue;
      vec3 h=normalize(l+eye);
      float nh=max(1e-3,dot(n,h)),wide=a*a+.25*R*R/(dist*dist);
      float lobe=exp(-(1.-nh*nh)/(nh*nh*wide))*min(1.,R/(dist*sqrt(wide)*1.7725));
      if(lobe<1e-4)continue;
      float blur=clamp(2.*a*dist,R,2.);
      vec3 c=texture(table,vec2(column(x,len),row(blur,float(k),${count}.))).rgb*blur/(3.1416*R);
      vec3 f=f0+(1.-f0)*pow(1.-max(0.,dot(h,eye)),5.);
      gloss+=f*c*lobe*mix(.03,1.,open)*smoothstep(0.,.08,facing);
    }
  }`;

// Colours are stored squashed so that antialiasing averages what the display
// will show: a lit tube against a dark wall resolves to a clean edge.
export const squash = `
  vec3 squash(vec3 c){return c/(1.+40.*max(c.r,max(c.g,c.b)));}
  vec3 unsquash(vec3 c){return c/max(1e-3,1.-40.*max(c.r,max(c.g,c.b)));}`;

const quadVertex =
  "out vec2 v;void main(){v=uv;gl_Position=vec4(position.xy,0.,1.);}";

export function pass(uniforms, fragmentShader, extra = {}) {
  return new T.ShaderMaterial({
    glslVersion: T.GLSL3,
    depthTest: false,
    depthWrite: false,
    uniforms,
    vertexShader: quadVertex,
    fragmentShader: "in vec2 v;out vec4 color;\n" + fragmentShader,
    ...extra,
  });
}
export function painter(renderer) {
  const scene = new T.Scene(),
    camera = new T.OrthographicCamera(-1, 1, 1, -1, 0, 1),
    quad = new T.Mesh(new T.PlaneGeometry(2, 2));
  quad.frustumCulled = false;
  scene.add(quad);
  return {
    compile(material, target) {
      quad.material = material;
      renderer.setRenderTarget(target);
      return renderer.compileAsync(scene, camera);
    },
    paint(material, target) {
      quad.material = material;
      renderer.setRenderTarget(target);
      renderer.render(scene, camera);
    },
  };
}

// Decode one atlas into an array texture, `channels` strips to a texel.
async function layers(files, names, size, channels) {
  const depth = Math.ceil(names.length / channels);
  const data = new Uint8Array(size * size * 4 * depth);
  await Promise.all(
    names.map(async (name, i) => {
      const image = await pixels(files.get(name));
      if (image.width !== size) throw new Error("Unexpected size: " + name);
      const at = Math.floor(i / channels) * size * size * 4;
      // WebP rows start at the top, texture rows at v = 0.
      for (let y = 0; y < size; y++) {
        const from = (size - 1 - y) * size * 4,
          to = at + y * size * 4;
        if (channels === 1)
          data.set(image.data.subarray(from, from + size * 4), to);
        else
          for (let x = 0; x < size * 4; x += 4)
            data[to + x + (i % channels)] = image.data[from + x];
      }
    }),
  );
  const texture = new T.DataArrayTexture(data, size, size, depth);
  texture.minFilter = texture.magFilter = T.LinearFilter;
  texture.needsUpdate = true;
  return texture;
}

export async function installLight(renderer, files, strips) {
  const info = JSON.parse(new TextDecoder().decode(files.get("light.json")));
  if (info.strips.some((id, i) => strips[i]?.id !== id))
    throw new Error("The light bake does not match the room layout");
  const spans = runs(strips),
    count = spans.length;
  const total = strips.reduce((sum, s) => sum + s.n, 0);
  let offset = 0;
  for (const strip of strips) {
    strip.offset = offset;
    offset += strip.n;
  }

  const leds = new Float32Array(total * 4);
  const ledMap = new T.DataTexture(leds, total, 1, T.RGBAFormat, T.FloatType);
  const tableTarget = new T.WebGLRenderTarget(COLUMNS, count * ROWS, {
    type: T.HalfFloatType,
    depthBuffer: false,
  });
  const tablePass = pass(
    {
      leds: { value: ledMap },
      run: {
        value: spans.map(
          (s) =>
            new T.Vector4(s.length, s.before, s.pitch, strips[s.strip].offset),
        ),
      },
      pixels: { value: spans.map((s) => strips[s.strip].n) },
    },
    `uniform sampler2D leds;uniform vec4 run[${count}];uniform float pixels[${count}];
    ${table}
    // Antiderivatives of the light arriving across and along a strip.
    vec2 area(float s,float r){
      float q=.5/(r*r+s*s);
      return vec2(s*q+atan(s,r)*.5/r,-r*q);
    }
    void main(){
      int line=int(gl_FragCoord.y),k=line/${ROWS};
      float r=R*pow(${REACH}./R,float(line%${ROWS})/${ROWS - 1}.);
      float len=run[k].x,u=(gl_FragCoord.x-.5)/${COLUMNS - 1}.;
      float x=u<.2?-${REACH}.*pow(1.-u/.2,2.):u>.8?len+${REACH}.*pow((u-.8)/.2,2.):(u-.2)/.6*len;
      vec4 sum=vec4(0.);
      // Only the pixels on this run, each starting where the last one ended.
      int first=max(0,int(floor(run[k].y/run[k].z-.5)));
      int last=min(int(pixels[k])-1,int(ceil((run[k].y+len)/run[k].z+.5)));
      vec2 before=area(clamp((float(first)-.5)*run[k].z-run[k].y,0.,len)-x,r);
      for(int i=first;i<=last;i++){
        vec2 after=area(clamp((float(i)+.5)*run[k].z-run[k].y,0.,len)-x,r);
        vec3 led=texelFetch(leds,ivec2(int(run[k].w)+i,0),0).rgb;
        // The part along a strip is slight, and shares the other's colour.
        sum+=vec4(led*(after.x-before.x),bulk(led)*(after.y-before.y));
        before=after;
      }
      color=sum*2.*R;
    }`,
  );

  const uniforms = {
    table: { value: tableTarget.texture },
    runStart: {
      value: spans.map((s) => new T.Vector4(...s.start, s.length)),
    },
    runAxis: { value: spans.map((s) => new T.Vector4(...s.axis, s.strip)) },
    peak: { value: strips.map(() => 0) },
  };
  const tints = info.layers.map(() => new T.Vector3());
  const atlases = {};
  await Promise.all(
    Object.entries(info.sizes).map(async ([name, [sharp, soft]]) => {
      const size = Math.max(soft, 0);
      const mixed = info.layers.filter((l) => l !== "sun");
      const [seen, bounced, sun] = await Promise.all([
        layers(
          files,
          info.strips.map((s) => `${name}-${s}-seen.webp`),
          sharp,
          4,
        ),
        layers(
          files,
          mixed.map((l) => `${name}-${l}.webp`),
          size,
          1,
        ),
        layers(files, [`${name}-sun.webp`], 1024, 1),
      ]);
      const target = new T.WebGLRenderTarget(size, size, {
        type: T.HalfFloatType,
        depthBuffer: false,
      });
      atlases[name] = {
        target,
        mix: pass(
          {
            maps: { value: bounced },
            tint: { value: tints.slice(0, mixed.length) },
            scale: { value: mixed.map((l) => info.scales[`${name}-${l}`]) },
          },
          `uniform highp sampler2DArray maps;uniform vec3 tint[${mixed.length}];uniform float scale[${mixed.length}];
          void main(){
            vec3 sum=vec3(0.);
            for(int i=0;i<${mixed.length};i++){
              if(dot(tint[i],vec3(1.))<=0.)continue;
              vec3 m=texelFetch(maps,ivec3(gl_FragCoord.xy,i),0).rgb;
              sum+=m*m*m*scale[i]*tint[i];
            }
            color=vec4(sum,1.);
          }`,
        ),
        uniforms: {
          ...uniforms,
          seen: { value: seen },
          bounced: { value: target.texture },
          sunMap: { value: sun },
          sunTint: { value: new T.Vector3() },
          sunScale: { value: info.scales[`${name}-sun`] },
        },
      };
    }),
  );

  const linear = new Float32Array(total * 3),
    spread = new Float32Array(total * 3);
  const paint = painter(renderer);
  let dirty = true,
    turn = 0;
  // Skip an atlas while its light holds still. Bounced light follows the
  // strips by at most a frame, since the two atlases take turns.
  const mixed = {};
  const moved = (name) => {
    const now = tints.flatMap((t) => t.toArray());
    const old = mixed[name];
    if (old?.every((t, i) => Math.abs(t - now[i]) <= 1e-3 * now[i] + 1e-8))
      return false;
    mixed[name] = now;
    return true;
  };
  return {
    count,
    leds: ledMap,
    atlases,
    prepare: () =>
      Promise.all([
        paint.compile(tablePass, tableTarget),
        ...Object.values(atlases).map((a) => paint.compile(a.mix, a.target)),
      ]),
    // Controller bytes to emitted light, per LED and per strip.
    illuminate(frame) {
      emitted(frame, linear, spread, strips);
      strips.forEach(({ n, offset }, s) => {
        const mean = tints[s].set(0, 0, 0);
        let peak = 0;
        for (let i = offset; i < offset + n; i++) {
          for (let c = 0; c < 3; c++) {
            leds[4 * i + c] = spread[3 * i + c];
            peak = Math.max(peak, spread[3 * i + c]);
          }
          mean.x += spread[3 * i];
          mean.y += spread[3 * i + 1];
          mean.z += spread[3 * i + 2];
        }
        mean.divideScalar(n);
        uniforms.peak.value[s] = peak;
      });
      ledMap.needsUpdate = dirty = true;
    },
    set(name, color, gain) {
      const tint = name === "sun" ? null : tints[info.layers.indexOf(name)];
      if (tint) tint.set(color.r, color.g, color.b).multiplyScalar(gain);
      else
        for (const { uniforms: u } of Object.values(atlases))
          u.sunTint.value.set(color.r, color.g, color.b).multiplyScalar(gain);
    },
    update() {
      if (dirty) paint.paint(tablePass, tableTarget);
      dirty = false;
      const names = Object.keys(atlases),
        next = names[turn++ % names.length];
      for (const name of names)
        if ((name === next || !mixed[name]) && moved(name))
          paint.paint(atlases[name].mix, atlases[name].target);
    },
  };
}
