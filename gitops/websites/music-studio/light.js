// A line of point emitters is rotationally symmetric about its axis. Tabulate
// inverse-square irradiance against axial position and distance from that
// axis, then apply the receiving surface's cosine in world space.
import { mixer, width, height, depth } from "/bounce.js";
import * as T from "/three.js";
import { emitted } from "/diffusion.js";
const WIDTH = 128,
  ROWS = 20;
function segment(start, end, offset, count, shared) {
  const axis = end.clone().sub(start),
    length = axis.length();
  axis.normalize();
  if (shared) return { start, axis, length, offset, count, weights: shared };
  const weights = new Float32Array(WIDTH * ROWS * count);
  for (let y = 0; y < ROWS; y++) {
    const radius = 0.018 * Math.pow(320, y / (ROWS - 1));
    for (let x = 0; x < WIDTH; x++) {
      const along = (length * x) / (WIDTH - 1);
      for (let i = 0; i < count; i++) {
        const dx = along - (length * i) / (count - 1);
        weights[(y * WIDTH + x) * count + i] =
          0.022 / (radius * radius + dx * dx);
      }
    }
  }
  return { start, axis, length, offset, count, weights };
}

// Store sqrt irradiance for precision at low levels without requiring float
// texture filtering. This table only changes when the LEDs change.
function illuminate(seg, rgb, data, base) {
  const { weights, offset, count } = seg;
  for (let j = 0, k = 0; j < WIDTH * ROWS; j++) {
    let r = 0,
      g = 0,
      b = 0;
    for (let i = offset * 3, end = i + count * 3; i < end; i += 3) {
      const f = weights[k++];
      r += f * rgb[i];
      g += f * rgb[i + 1];
      b += f * rgb[i + 2];
    }
    const p = base + 4 * j;
    data[p] = Math.min(255, 50 * Math.sqrt(r));
    data[p + 1] = Math.min(255, 50 * Math.sqrt(g));
    data[p + 2] = Math.min(255, 50 * Math.sqrt(b));
  }
}

// Addressable LEDs illuminate a continuous opal cover. Convolve in linear
// light along the actual cable, including the corner under the counter.
function diffuser(scene, strip) {
  const { curve, n } = strip;
  const data = new Uint8Array(n * 4);
  const pixels = new T.DataTexture(
    data,
    n,
    1,
    T.RGBAFormat,
    T.UnsignedByteType,
  );
  pixels.magFilter = pixels.minFilter = T.LinearFilter;
  const material = new T.ShaderMaterial({
    uniforms: {
      pixels: { value: pixels },
      count: { value: n },
      ambient: { value: 0.1 },
    },
    vertexShader: `
      varying float along; varying vec3 N,V;
      void main(){
        along=uv.x;
        vec4 p=modelViewMatrix*vec4(position,1.);
        N=normalMatrix*normal;V=-p.xyz;
        gl_Position=projectionMatrix*p;
      }`,
    fragmentShader: `
      uniform sampler2D pixels;
      uniform float count,ambient;
      varying float along; varying vec3 N,V;
      vec3 sampleLED(float x){
        vec3 s=texture2D(pixels,vec2((x+.5)/count,.5)).rgb;
        return s*s;
      }
      void main(){
        float x=along*(count-1.);
        vec3 energy=sampleLED(x);
        float cosine=max(0.,dot(normalize(N),normalize(V)));
        vec3 milky=vec3(.86,.89,.95)*ambient*(.38+.62*cosine);
        vec3 radiance=energy*(9.+11.*sqrt(cosine));
        gl_FragColor=vec4(milky+radiance,1.);
      }`,
  });
  const core = new T.Mesh(
    new T.TubeGeometry(
      curve,
      strip.id === "counter" ? 160 : 2,
      0.0095,
      12,
      false,
    ),
    material,
  );
  scene.add(core);
  return { core, data, pixels };
}
export function installLighting(
  scene,
  strips,
  contacts,
  bytes,
  transport,
  ceilingFill,
) {
  const probes = mixer(transport, strips);
  const field = new T.DataTexture(
    probes.pixels,
    width,
    height * depth * 4,
    T.RGBAFormat,
    T.UnsignedByteType,
  );
  field.minFilter = field.magFilter = T.LinearFilter;

  if (bytes.byteLength !== 192 * 320 * 4)
    throw new Error("Incorrect room lighting map size");
  const visibilityMap = new T.DataTexture(
    new Uint8Array(bytes),
    192,
    320,
    T.RGBAFormat,
    T.UnsignedByteType,
  );
  visibilityMap.magFilter = visibilityMap.minFilter = T.LinearFilter;
  visibilityMap.needsUpdate = true;
  const segments = [];
  let barWeights;
  let total = 0;
  for (const strip of strips) {
    strip.offset = total;
    total += strip.n;
    const points = Array.from({ length: strip.n }, (_, i) =>
      strip.curve.getPoint(i / (strip.n - 1)),
    );
    Object.assign(strip, diffuser(scene, strip));
    // Keep the bend's LEDs in physical order. Split the table at the corner.
    const bend =
      strip.id === "counter" ? points.findIndex((p) => p.z > 1.13) : -1;
    const spans =
      bend < 0
        ? [[0, points.length]]
        : [
            [0, bend],
            [bend, points.length],
          ];
    for (const [a, b] of spans) {
      const bar = strip.id.startsWith("bar");
      const span = segment(
        points[a],
        points[b - 1],
        strip.offset + a,
        b - a,
        bar ? barWeights : null,
      );
      if (bar) barWeights = span.weights;
      segments.push({ ...span, core: strip.core });
    }
  }
  const data = new Uint8Array(WIDTH * ROWS * segments.length * 4);
  const map = new T.DataTexture(
    data,
    WIDTH,
    ROWS * segments.length,
    T.RGBAFormat,
    T.UnsignedByteType,
  );
  map.magFilter = map.minFilter = T.LinearFilter;
  const vec = (v) =>
    "vec3(" +
    v
      .toArray()
      .map((n) => n.toFixed(5))
      .join(",") +
    ")";
  const sample = segments
    .map(
      ({ start, axis, length }, i) =>
        `spill+=mix(.16,1.,mask.${i < 3 ? "r" : i < 5 ? "b" : "g"})*rail(world,normalW,roughnessFactor,highlights,${vec(start)},${vec(axis)},${length.toFixed(5)},${i}.0);`,
    )
    .join("\n");
  const shaderCode = `
   varying vec3 world;
   uniform sampler2D emission,contacts,visibilityMap,field;
   uniform vec3 ceilingFill;
   vec3 plane(vec2 uv,float layer,float t){
     uv.y+=layer*.25;
     return mix(texture2D(field,uv).rgb,texture2D(field,uv+vec2(0.,.025)).rgb,t);
   }
   vec3 indirectLight(vec3 p,vec3 n){
     vec3 q=2.*(p-vec3(-5.38,0.,-2.28))-.5+n*.44;
     vec3 cell=clamp(q,vec3(0.),vec3(14.,4.,8.9999));
     vec2 uv=(cell.xy+vec2(.5,.5+floor(cell.z)*5.))/vec2(15.,200.);
     float t=fract(cell.z);
     vec3 energy=plane(uv,0.,t)*(255./180.);
     vec3 direction=n.x*(2.*plane(uv,1.,t)-1.)+n.y*(2.*plane(uv,2.,t)-1.)+n.z*(2.*plane(uv,3.,t)-1.);
     float fade=1.-smoothstep(.3,3.,length(q-cell));
     return energy*energy*max(vec3(.08),1.+1.68*direction)*.19*fade;
   }
   // See receiver_map in model.py. Fade to the live estimate on curved
   // edges and outside the measured footprint. Avoid adjacent atlas rows.
   vec4 receiver(vec3 p){
      vec2 uv=(p.xz+vec2(5.38,2.28))/vec2(7.5,4.1);
      float h=p.y/2.51;
      float distanceToPlane=abs(p.y-.011);
      float y=clamp(uv.y*128.,.5,127.5);
      if(distanceToPlane>.034){
        float offset=128.;
        distanceToPlane=abs(1.68-p.z);
        if(abs(p.z+2.28)<distanceToPlane){distanceToPlane=abs(p.z+2.28);offset=192.;}
        if(abs(p.x+5.38)<distanceToPlane){distanceToPlane=abs(p.x+5.38);offset=256.;uv.x=uv.y;}
        uv.y=h;
        y=offset+clamp(h*64.,.5,63.5);
      }
      if(distanceToPlane>.057 || any(lessThan(uv,vec2(0.))) || any(greaterThan(uv,vec2(1.))))return vec4(1.);
      return mix(texture2D(visibilityMap,vec2(uv.x,y/320.)),vec4(1.),smoothstep(.02,.057,distanceToPlane));
   }
   vec3 rail(vec3 p,vec3 n,float rough,inout vec3 highlights,vec3 a,vec3 axis,float len,float row){
     float x=clamp(dot(p-a,axis),0.,len);
     vec3 delta=a+x*axis-p;
     float d=max(.018,length(delta));
     float v=clamp(log(d/.018)/log(320.),0.,1.);
     vec2 uv=vec2((x/len*${WIDTH - 1}.+.5)/${WIDTH}.,(row*${ROWS}.+.5+${ROWS - 1}.*v)/${ROWS * segments.length}.);
     vec3 flux=texture2D(emission,uv).rgb*5.1;
     float incidence=clamp(dot(n,delta)/d,0.,1.);

     float visibility=1.;
     if(row<3. && p.z>1.4) visibility*=1.-.9*smoothstep(.6,1.3,p.z-1.4);
     if(row>=3. && row<5.) {
        // Counter lip shields the ceiling and cabinet backs.
        float softness=.045+.34*d;
        visibility*=1.-.91*smoothstep(1.13-softness,1.13+softness,p.y);
        if(row==3.) visibility*=1.-.92*smoothstep(1.28,1.48,p.z);
        else visibility*=1.-.92*smoothstep(-.35,-.18,p.x);
     }
     // Attenuate the light behind the sofa backs and kitchen island.
     if(row>=5.){
        float seat=smoothstep(1.98,2.6,-p.x)*(1.-smoothstep(4.7,5.,-p.x));
        float shadow=smoothstep(.14,.78,p.z)*(1.-smoothstep(.36,1.,p.y));
        visibility*=1.-.93*seat*shadow;
     }
     vec3 light=flux*flux*visibility*(1.-smoothstep(3.,5.7,d));
     if(rough<.65){
       // Approximate the reflected solid angle of a finite luminous cylinder.
     vec3 ray=reflect(normalize(p-cameraPosition),n);
     float k=dot(ray,axis);
     vec3 perp=ray-k*axis;
     float reach=max(0.,dot(delta,perp)/max(.002,dot(perp,perp)));
     vec3 q=p+reach*ray;
     float u=clamp(dot(q-a,axis),0.,len);
     float miss=length(q-a-axis*u);
     float width=.012+reach*rough*rough*.44;
     float spec=pow(max(0.,1.-rough),3.)*max(0.,incidence)*.35/(1.+miss*miss/(width*width));

       highlights+=spec*light*.45;
     }
     return light*incidence*(.034+.044*smoothstep(.12,.66,d));
   }
 `;
  scene.traverse((m) => {
    if (!m.material?.isMeshStandardMaterial) return;
    m.material.onBeforeCompile = (shader) => {
      const finish = m.material.userData.surface;
      shader.uniforms.pile = {
        value:
          finish === "velvet"
            ? 1
            : ["fabric", "knit", "rug"].includes(finish)
              ? 0.48
              : 0,
      };
      shader.uniforms.field = { value: field };
      shader.uniforms.ceilingFill = { value: ceilingFill };
      shader.uniforms.visibilityMap = { value: visibilityMap };
      shader.uniforms.contacts = { value: contacts };
      shader.uniforms.emission = { value: map };
      shader.vertexShader =
        "varying vec3 world;\n" +
        shader.vertexShader.replace(
          "#include <project_vertex>",
          "#include <project_vertex>\nworld=(modelMatrix*vec4(transformed,1.)).xyz;",
        );
      shader.fragmentShader =
        "uniform float pile;\n" +
        shaderCode +
        shader.fragmentShader.replace(
          "#include <opaque_fragment>",
          `
       vec3 normalW=inverseTransformDirection(normal,viewMatrix);
       if(any(isnan(normalW))) normalW=vec3(0.,1.,0.);
       if(any(isnan(outgoingLight))||any(isinf(outgoingLight)))outgoingLight=diffuseColor.rgb*.13;
       vec3 spill=indirectLight(world,normalW),highlights=vec3(0.);
       // Broad diffuse return from the patch of ceiling above the floor lamp.
       vec3 toCeiling=vec3(-4.5,2.5,-1.45)-world;
       float falloff=1./(1.+dot(toCeiling,toCeiling)*.22);
       spill+=ceilingFill*.053*falloff*max(0.,dot(normalW,toCeiling)/max(.55,length(toCeiling)));
       vec4 mask=receiver(world);
       ${sample}
       float contact=min(min(abs(world.z+2.28),abs(world.x+5.38)),min(abs(world.y),abs(world.y-2.51)));
       float ao=(.78+.22*smoothstep(.0,.17,contact))*mix(.32,1.,mask.a);
       vec3 gap=min(abs(world-vec3(-5.38,0.,-2.28)),abs(world-vec3(1.82,2.51,1.68)));
       float corner=min(min(max(gap.x,gap.z),max(gap.x,gap.y)),max(gap.y,gap.z));
       ao*=.62+.38*smoothstep(0.,.38,corner);
       if(world.y<.045)ao*=mix(.24,1.,texture2D(contacts,(world.xz+vec2(5.6,2.55))*.1).r);
       if(abs(world.y-.49)<.0015 && length(world.xz-vec2(-3.1,-.54))<.49){
         ao*=.42+.58*smoothstep(.03,.14,length(world.xz-vec2(-2.89,-.42)));
         ao*=.44+.56*smoothstep(-.025,.053,max(abs(world.x+3.22)-.106,abs(world.z+.55)-.08));
       }
       float facing=clamp(dot(normalW,normalize(cameraPosition-world)),0.,1.);
       vec3 sheen=vec3(.0);
       if(pile>0.) {
         // The nap returns some incident colour even on dark upholstery.
         float grazing=pow(1.-facing,2.);
         vec3 fibre=mix(vec3(1.),sqrt(max(diffuseColor.rgb,vec3(0.))),.36);
         vec3 incident=spill+reflectedLight.directDiffuse/max(diffuseColor.rgb,vec3(.035));
         sheen=pile*fibre*(.043+.175*grazing)*incident+.22*grazing*outgoingLight;
       }
       outgoingLight=ao*(outgoingLight+diffuseColor.rgb*spill+sheen+highlights);
       #include <opaque_fragment>
     `,
        );
    };
  });
  const rgb = new Float32Array(total * 3),
    linear = new Float32Array(total * 3);
  return function update(frame) {
    emitted(frame, linear, rgb, strips);
    probes.update(rgb);
    field.needsUpdate = true;
    for (const strip of strips) {
      for (let j = 0; j < strip.n; j++) {
        for (let k = 0; k < 3; k++)
          strip.data[j * 4 + k] = Math.round(
            255 * Math.sqrt(rgb[3 * (strip.offset + j) + k]),
          );
      }
      strip.pixels.needsUpdate = true;
    }
    segments.forEach((seg, i) => {
      const base = i * WIDTH * ROWS * 4;
      if (seg.core.visible) illuminate(seg, rgb, data, base);
      else data.fill(0, base, base + WIDTH * ROWS * 4);
    });
    map.needsUpdate = true;
  };
}

// Bake contact attenuation into a floor-plane map from the static geometry.
// Low furniture gives a tight shadow, lifted surfaces a wider penumbra.
export function floorContacts(scene) {
  const size = 1024,
    scale = size / 10;
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = size;
  const c = canvas.getContext("2d");
  c.fillStyle = "white";
  c.fillRect(0, 0, size, size);
  scene.updateMatrixWorld(true);
  for (const m of scene.children) {
    if (!m.isMesh || !m.material.isMeshStandardMaterial) continue;
    const g = m.geometry;
    if (!g.boundingBox) g.computeBoundingBox();
    const { min, max } = g.boundingBox.clone().applyMatrix4(m.matrixWorld);
    if (max.y < 0.035 || min.y > 0.84 || min.y < -0.3) continue;
    const w = (max.x - min.x) * scale,
      h = (max.z - min.z) * scale;
    if (w > size * 0.96 || h > size * 0.96) continue;
    const x = (min.x + 5.6) * scale,
      z = (min.z + 2.55) * scale;
    for (const [spread, strength] of [
      [0.028, 0.61],
      [0.14, 0.38],
    ]) {
      c.filter =
        "blur(" +
        Math.max(1, (spread + Math.max(0, min.y) * 0.48) * scale) +
        "px)";
      c.fillStyle = "rgba(0,0,0," + strength / (1 + min.y * 4) + ")";
      if (
        g.type === "CylinderGeometry" ||
        m.userData.name?.startsWith("Bullnose tabletop")
      ) {
        c.beginPath();
        c.ellipse(x + w / 2, z + h / 2, w / 2, h / 2, 0, 0, Math.PI * 2);
        c.fill();
      } else c.fillRect(x, z, w, h);
    }
  }
  const texture = new T.CanvasTexture(canvas);
  texture.flipY = false;
  return texture;
}
