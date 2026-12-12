// A line of point emitters is rotationally symmetric about its axis. Tabulate
// inverse-square irradiance against axial position and distance from that
// axis, then apply the receiving surface's cosine in world space.
import * as T from "/three.js";
const WIDTH = 160,
  ROWS = 24;
const gamma = Float32Array.from({ length: 256 }, (_, i) => (i / 255) ** 2.8);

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

function emitters(scene, points) {
  const count = points.length;
  const core = new T.InstancedMesh(
    new T.BoxGeometry(0.009, 0.009, 0.009),
    new T.MeshBasicMaterial(),
    count,
  );
  const glow = new T.InstancedMesh(
    new T.PlaneGeometry(0.19, 0.19),
    new T.ShaderMaterial({
      transparent: true,
      depthWrite: false,
      blending: T.AdditiveBlending,
      vertexShader: `varying vec2 vUv; varying vec3 tint;
  void main(){
    tint=instanceColor;vUv=uv*2.-1.;
    vec4 center=modelViewMatrix*instanceMatrix*vec4(0.,0.,0.,1.);
    center.xy+=position.xy;
    gl_Position=projectionMatrix*center;
  }`,
      fragmentShader: `varying vec2 vUv; varying vec3 tint;
  void main(){
    float d=dot(vUv,vUv);
    float alpha=exp(-d*105.)*1.5+exp(-d*7.)*.065;
    gl_FragColor=vec4(sqrt(tint),alpha);
  }`,
    }),
    count,
  );
  for (let i = 0; i < count; i++) {
    const matrix = new T.Matrix4().setPosition(points[i]);
    core.setMatrixAt(i, matrix);
    glow.setMatrixAt(i, matrix);
    core.setColorAt(i, new T.Color(0));
    glow.setColorAt(i, new T.Color(0));
  }
  scene.add(core, glow);
  return { core, glow };
}

export function installLighting(scene, strips) {
  const segments = [];
  let barWeights;
  let total = 0;
  for (const strip of strips) {
    strip.offset = total;
    total += strip.n;
    const points = Array.from({ length: strip.n }, (_, i) =>
      strip.curve.getPoint(i / (strip.n - 1)),
    );
    Object.assign(strip, emitters(scene, points));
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
        `spill+=rail(world,normalW,${vec(start)},${vec(axis)},${length.toFixed(5)},${i}.0);`,
    )
    .join("\n");
  const shaderCode = `
   varying vec3 world;
   uniform sampler2D emission;
   vec3 rail(vec3 p,vec3 n,vec3 a,vec3 axis,float len,float row){
     float x=clamp(dot(p-a,axis),0.,len);
     vec3 delta=a+x*axis-p;
     float d=max(.018,length(delta));
     float v=clamp(log(d/.018)/log(320.),0.,1.);
     vec2 uv=vec2((x/len*${WIDTH - 1}.+.5)/${WIDTH}.,(row*${ROWS}.+.5+${ROWS - 1}.*v)/${ROWS * segments.length}.);
     vec3 flux=texture2D(emission,uv).rgb*5.1;
     float incidence=max(0.,dot(n,delta)/d);
     // Backscatter from trim and diffuse interreflection.
     float bounce=.065+.14*smoothstep(.12,1.8,d);
     float visibility=1.;
     if(row<3. && p.z>1.4) visibility*=1.-.9*smoothstep(.6,1.3,p.z-1.4);
     if(row>=3. && row<5.) {
        // Counter lip shields the ceiling and cabinet backs.
        visibility*=1.-.91*smoothstep(1.09,1.18,p.y);
        if(row==3.) visibility*=1.-.92*smoothstep(1.28,1.48,p.z);
        else visibility*=1.-.92*smoothstep(-.35,-.18,p.x);
     }
     return flux*flux*(incidence*.72+bounce)*visibility*(1.-smoothstep(3.,5.7,d));
   }
 `;
  scene.traverse((m) => {
    if (!m.material?.isMeshLambertMaterial) return;
    m.material.onBeforeCompile = (shader) => {
      shader.uniforms.emission = { value: map };
      shader.vertexShader =
        "varying vec3 world;\n" +
        shader.vertexShader.replace(
          "#include <project_vertex>",
          "#include <project_vertex>\nworld=(modelMatrix*vec4(transformed,1.)).xyz;",
        );
      shader.fragmentShader =
        shaderCode +
        shader.fragmentShader.replace(
          "#include <opaque_fragment>",
          `
       vec3 normalW=inverseTransformDirection(normal,viewMatrix);
       vec3 spill=vec3(0.);
       ${sample}
       float contact=min(min(abs(world.z+2.28),abs(world.x+5.38)),min(abs(world.y),abs(world.y-2.51)));
       float ao=.78+.22*smoothstep(.0,.17,contact);
       outgoingLight=ao*(outgoingLight+diffuseColor.rgb*spill);
       outgoingLight=outgoingLight/(1.+.55*outgoingLight);
       #include <opaque_fragment>
     `,
        );
    };
  });
  const rgb = new Float32Array(total * 3),
    color = new T.Color();
  return function update(frame, exposure) {
    let current = 0;
    for (let i = 0; i < rgb.length; i++) {
      rgb[i] = gamma[frame[i]];
      if (i < 309) current += (rgb[i] * 55) / 3;
    }
    // The 12 V strips stay below their limits even at full white.
    const gain = Math.min(1, 4000 / Math.max(1, current));
    for (let i = 0; i < rgb.length; i++)
      rgb[i] *= exposure * (i < 309 ? gain : 1);
    for (const strip of strips) {
      const { n, offset, core, glow } = strip;
      for (let j = 0; j < n; j++) {
        color.fromArray(rgb, 3 * (offset + j));
        glow.setColorAt(j, color);
        core.setColorAt(j, color.multiplyScalar(35));
      }
      core.instanceColor.needsUpdate = glow.instanceColor.needsUpdate = true;
    }
    segments.forEach((seg, i) => {
      const base = i * WIDTH * ROWS * 4;
      if (seg.core.visible) illuminate(seg, rgb, data, base);
      else data.fill(0, base, base + WIDTH * ROWS * 4);
    });
    map.needsUpdate = true;
  };
}
