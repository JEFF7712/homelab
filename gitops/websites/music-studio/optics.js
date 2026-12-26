// Linear HDR scene, a wide lens halo, and a photographic display curve.
// The raw RGB monitor and LedFx packets never pass through this pipeline.
import * as T from "/three.js";
import { pass, painter, squash } from "/light.js";

const LEVELS = 6;

export function optics(renderer, scene, camera) {
  const target = (extra) =>
    new T.WebGLRenderTarget(1, 1, {
      type: T.HalfFloatType,
      depthBuffer: false,
      ...extra,
    });
  const beauty = target({
    depthBuffer: true,
    samples: 4,
    depthTexture: new T.DepthTexture(1, 1, T.UnsignedIntType),
  });
  const crevice = target({ type: T.UnsignedByteType });
  const down = Array.from({ length: LEVELS }, () => target()),
    up = Array.from({ length: LEVELS - 1 }, () => target());
  const paint = painter(renderer);
  const shrink = pass(
    {
      src: { value: null },
      texel: { value: new T.Vector2() },
      first: { value: 1 },
    },
    `uniform sampler2D src;uniform vec2 texel;uniform float first;${squash}
    vec3 tap(float x,float y){
      vec3 c=texture(src,v+texel*vec2(x,y)).rgb;
      if(first>0.)c=unsquash(c);
      // Weigh down single hot pixels on the first step so thin tubes do not
      // shimmer as the camera moves.
      return c/(1.+first*.05*max(c.r,max(c.g,c.b)));
    }
    void main(){
      vec3 c=.125*tap(0.,0.);
      c+=.125*(tap(-1.,-1.)+tap(1.,-1.)+tap(-1.,1.)+tap(1.,1.));
      c+=.0625*(tap(-2.,0.)+tap(2.,0.)+tap(0.,-2.)+tap(0.,2.));
      c+=.03125*(tap(-2.,-2.)+tap(2.,-2.)+tap(-2.,2.)+tap(2.,2.));
      color=vec4(c,1.);
    }`,
  );
  const grow = pass(
    {
      src: { value: null },
      wide: { value: null },
      texel: { value: new T.Vector2() },
    },
    `uniform sampler2D src,wide;uniform vec2 texel;
    void main(){
      vec3 c=4.*texture(wide,v).rgb;
      for(int i=0;i<4;i++){
        vec2 o=vec2(i<2?-1.:1.,i%2==0?-1.:1.);
        c+=texture(wide,v+o*texel).rgb+2.*texture(wide,v+(i<2?vec2(o.y,0.):vec2(0.,o.y))*texel).rgb;
      }
      color=vec4(texture(src,v).rgb+c/16.*.92,1.);
    }`,
  );
  // Creases finer than the traced light can hold: under cushions, behind
  // cables, along frames. Opposed taps cancel the slope of flat surfaces.
  const occlude = pass(
    {
      depth: { value: beauty.depthTexture },
      planes: { value: new T.Vector2(camera.near, camera.far) },
      size: { value: new T.Vector2() },
      scale: { value: 1 },
    },
    `uniform highp sampler2D depth;uniform vec2 planes,size;uniform float scale;
    float far(vec2 uv){float z=texture(depth,uv).r;return planes.x*planes.y/(planes.y-z*(planes.y-planes.x));}
    void main(){
      float z=far(v);
      ivec2 cell=ivec2(gl_FragCoord.xy)&3;
      float turn=float(cell.x*4+cell.y)*.3927/2.;
      float reach=clamp(scale*.11/z,2.,46.),o=0.;
      for(int i=0;i<8;i++){
        float a=float(i)*2.39996+turn,r=(float(i)+.6)/8.6*reach;
        vec2 u=vec2(cos(a),sin(a))*r/size;
        float p=z-far(v+u),q=z-far(v-u),gap=max(0.,p+q-.0012*z);
        o+=smoothstep(0.,.55*r*z/scale,gap)*(1.-smoothstep(.05,.16,max(abs(p),abs(q))));
      }
      color=vec4(1.-.105*o,0.,0.,1.);
    }`,
  );
  const finish = pass(
    {
      crevice: { value: crevice.texture },
      half_: { value: new T.Vector2() },
      detail: { value: true },
      time: { value: 0 },
      image: { value: beauty.texture },
      halo: { value: up[0].texture },
      strength: { value: 1 },
      exposure: { value: 1 },
    },
    `uniform sampler2D image,halo,crevice;uniform vec2 half_;uniform bool detail;uniform float strength,exposure,time;${squash}
    // Film-like shoulder. Bright saturated light rolls off per channel, so a
    // tube reads as a hot core inside a pure-coloured glow.
    vec3 curve(vec3 x){return x*(1.+x/30.)/(1.+x);}
    vec3 film(vec3 c){
      // A little crosstalk between dye layers lets hot colours reach white.
      c=mat3(.965,.017,.018,.02,.96,.02,.015,.015,.97)*c;
      float peak=max(c.r,max(c.g,c.b))+1e-5;
      vec3 kept=c/peak*curve(vec3(peak));
      return clamp(pow(mix(curve(c),kept,.55),vec3(1.05)),0.,1.);
    }
    float noise(vec2 p){return fract(52.982*fract(dot(p,vec2(.06711,.005837))));}
    void main(){
      vec3 s=texture(image,v).rgb;
      if(detail){
        // Restore the bite that antialiasing and texture filtering soften.
        vec2 t=.5*half_;
        vec3 a=texture(image,v+vec2(t.x,0.)).rgb,b=texture(image,v-vec2(t.x,0.)).rgb;
        vec3 d=texture(image,v+vec2(0.,t.y)).rgb,e=texture(image,v-vec2(0.,t.y)).rgb;
        vec3 lo=min(s,min(min(a,b),min(d,e))),hi=max(s,max(max(a,b),max(d,e)));
        vec3 gap=hi-lo;
        // Leave strong edges alone; they are already as sharp as the pixels.
        s=clamp(s+.2*(1.-smoothstep(.04,.16,max(gap.r,max(gap.g,gap.b))))*(4.*s-a-b-d-e)*.5,lo,hi);
      }
      vec3 c=unsquash(s);
      if(detail){
        // Four filtered reads between texels average the 4 by 4 taps' pattern.
        vec2 m=(floor(v/half_-.5)+1.)*half_;
        float o=texture(crevice,m-half_).r+texture(crevice,m+half_).r;
        o+=texture(crevice,m+vec2(half_.x,-half_.y)).r+texture(crevice,m+vec2(-half_.x,half_.y)).r;
        // Lamps and highlights do not darken.
        c*=mix(o/4.,1.,smoothstep(.02,.2,max(c.r,max(c.g,c.b))));
      }
      c=mix(c,texture(halo,v).rgb*.21,.10*strength);
      vec2 q=v-.5;
      c*=exposure*(1.-.42*dot(q,q));
      // A show reads as colour first. Lift saturation a little, as phones do.
      c=max(vec3(0.),mix(vec3(dot(c,vec3(.2126,.7152,.0722))),c,1.1));
      c=film(c);
      c=mix(12.92*c,1.055*pow(max(c,vec3(1e-6)),vec3(1./2.4))-.055,step(.0031308,c));
      color=vec4(c+(noise(gl_FragCoord.xy+time)-.5)*(detail?.016*(1.-.6*dot(c,vec3(.33)))+.004:.005),1.);
    }`,
  );
  const size = new T.Vector2();
  const render = (exposure, strength, high) => {
    renderer.getDrawingBufferSize(size);
    const samples = high ? 4 : 0;
    if (beauty.samples !== samples) {
      beauty.samples = samples;
      beauty.dispose();
    }
    beauty.setSize(size.x, size.y);
    renderer.setRenderTarget(beauty);
    renderer.render(scene, camera);
    const half = finish.uniforms.half_.value;
    if (high) {
      crevice.setSize(Math.max(1, size.x >> 1), Math.max(1, size.y >> 1));
      half.set(1 / crevice.width, 1 / crevice.height);
      occlude.uniforms.size.value.set(crevice.width, crevice.height);
      occlude.uniforms.scale.value =
        0.5 * crevice.height * camera.projectionMatrix.elements[5];
      paint.paint(occlude, crevice);
    }
    finish.uniforms.detail.value = high;
    finish.uniforms.time.value = (finish.uniforms.time.value + 5.588) % 640;
    let from = beauty;
    down.forEach((to, i) => {
      to.setSize(Math.max(1, from.width >> 1), Math.max(1, from.height >> 1));
      shrink.uniforms.src.value = from.texture;
      shrink.uniforms.texel.value.set(1 / from.width, 1 / from.height);
      shrink.uniforms.first.value = i ? 0 : 1;
      paint.paint(shrink, to);
      from = to;
    });
    for (let i = LEVELS - 2; i >= 0; i--) {
      up[i].setSize(down[i].width, down[i].height);
      grow.uniforms.src.value = down[i].texture;
      grow.uniforms.wide.value = from.texture;
      grow.uniforms.texel.value.set(1 / from.width, 1 / from.height);
      paint.paint(grow, up[i]);
      from = up[i];
    }
    finish.uniforms.strength.value = strength;
    finish.uniforms.exposure.value = exposure;
    paint.paint(finish, null);
  };
  // Compile each pass against the target it draws into, off the main thread
  // where the driver allows it.
  render.prepare = () => {
    renderer.setRenderTarget(beauty);
    const pending = [renderer.compileAsync(scene, camera)];
    pending.push(
      paint.compile(occlude, crevice),
      paint.compile(shrink, down[0]),
      paint.compile(grow, up[0]),
      paint.compile(finish, null),
    );
    return Promise.all(pending);
  };
  return render;
}
