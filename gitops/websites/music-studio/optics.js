// Linear HDR scene, ambient obscurance from depth, and a multiscale lens halo.
// The raw RGB monitor and LedFx packets never pass through this pipeline.
import * as T from "/three.js";

export function optics(renderer, scene, camera) {
  const hdr = renderer.extensions.has("EXT_color_buffer_float");
  const type = hdr ? T.HalfFloatType : T.UnsignedByteType;
  const target = () =>
    new T.WebGLRenderTarget(1, 1, { type, depthBuffer: false });
  const beauty = new T.WebGLRenderTarget(1, 1, {
    type,
    depthTexture: new T.DepthTexture(1, 1, T.UnsignedIntType),
    samples: Math.min(4, renderer.capabilities.maxSamples),
  });
  const mip = Array.from({ length: 5 }, target);
  const stage = new T.Scene(),
    screen = new T.OrthographicCamera(-1, 1, 1, -1, 0, 1);
  const quad = new T.Mesh(new T.PlaneGeometry(2, 2));
  quad.frustumCulled = false;
  stage.add(quad);
  const shader = (uniforms, code) =>
    new T.ShaderMaterial({
      uniforms,
      depthTest: false,
      depthWrite: false,
      vertexShader:
        "varying vec2 v;void main(){v=uv;gl_Position=vec4(position.xy,0.,1.);}",
      fragmentShader: "varying vec2 v;\n" + code,
    });
  const down = shader(
    {
      src: { value: null },
      stepUV: { value: new T.Vector2() },
      first: { value: 0 },
    },
    `
 uniform sampler2D src;
 uniform vec2 stepUV;
 uniform float first;
 vec3 readLight(vec2 ofs){
   vec3 c=texture2D(src,v+stepUV*ofs).rgb;
   float peak=max(c.r,max(c.g,c.b));
   return min(c,vec3(24.))*mix(1.,smoothstep(.65,2.5,peak),first);
 }
 void main(){
   vec3 c=readLight(vec2(0.))*.25;
   c+=(readLight(vec2(-1.,-1.))+readLight(vec2(-1.,1.))+readLight(vec2(1.,1.))+readLight(vec2(1.,-1.)))*.125;
   c+=(readLight(vec2(2.,0.))+readLight(vec2(-2.,0.))+readLight(vec2(0.,2.))+readLight(vec2(0.,-2.)))*.0625;
   gl_FragColor=vec4(c,1.);
 }`,
  );
  const finish = shader(
    {
      image: { value: beauty.texture },
      depthMap: { value: beauty.depthTexture },
      size: { value: new T.Vector2() },
      lens: { value: mip.map((m) => m.texture) },
      planes: { value: new T.Vector2(camera.near, camera.far) },
      cinema: { value: false },
      strength: { value: 1 },
      scale: { value: 1 },
      exposure: { value: 1 },
    },
    `
 uniform sampler2D image,depthMap,lens[5];
 uniform vec2 size,planes;
 uniform float strength,scale,exposure;
 uniform bool cinema;
 float depthAt(vec2 uv){
   float z=texture2D(depthMap,uv).r;
   return planes.x*planes.y/(planes.y-z*(planes.y-planes.x));
 }
 float obscurance(){
   float z=depthAt(v);
   float radius=clamp(scale*.18/z,3.,75.);
   float o=0.;
   // Opposed samples cancel the slope of a flat surface.
   for(int i=0;i<10;i++){
     float a=float(i)*2.4+6.283*fract(52.982*fract(dot(gl_FragCoord.xy,vec2(.06711,.005837))));
     float r=(.075+.925*float(i)/9.)*radius;
     vec2 u=vec2(cos(a),sin(a))*r/size;
     float x=z-depthAt(v+u),y=z-depthAt(v-u);
     float gap=max(0.,x+y-.002*z);
     o+=smoothstep(0.,.7*r*z/scale,gap)*(1.-smoothstep(.055,.245,max(abs(x),abs(y))));
   }
   return max(.45,1.-.072*o);
 }
 vec3 film(vec3 c){
    // Compress bright highlights with a continuous shoulder. Blend toward
    // white only at the very centre of hot emitters.
    float p=max(max(c.r,c.g),c.b);
    vec3 mapped=c*(1.15+.19*p)/(1.+1.02*p+.2*p*p);
    // Desaturate near the shoulder without tinting black or clipping a
    // single hot colour channel before the others reach the display.
    float peak=max(mapped.r,max(mapped.g,mapped.b));
    mapped=mix(mapped,vec3(peak),.24*smoothstep(.16,2.3,p));
    return mix(mapped,vec3(1.),.48*smoothstep(2.,16.,p));
 }
 void main(){
   vec3 c=texture2D(image,v).rgb;
   // Stabilize sparse shadow taps on flat surfaces. Depth breaks, high
   // contrast grain and bright diffuser edges reject neighbouring samples.
   if(cinema){
     float z=depthAt(v);
     float sigma=.004+.18*max(c.r,max(c.g,c.b));
     vec3 sum=c*2.;
     float weights=2.;
     for(int i=0;i<4;i++){
       vec2 uv=v+vec2(i<2?-1.:1.,i%2==0?-1.:1.)*.78/size;
       vec3 tap=texture2D(image,uv).rgb;
       vec3 diff=(tap-c)/sigma;
       float w=(1.-smoothstep(.003,.012,abs(depthAt(uv)-z)/z))/(1.+dot(diff,diff));
       sum+=w*tap;
       weights+=w;
     }
     c=sum/weights;
   }
   vec3 bloom=.22*texture2D(lens[0],v).rgb+.29*texture2D(lens[1],v).rgb
    +.28*texture2D(lens[2],v).rgb+.25*texture2D(lens[3],v).rgb+.2*texture2D(lens[4],v).rgb;
   float vignette=1.-.32*dot(v-.5,v-.5);
   c=film(exposure*vignette*(min(c,vec3(48.))*obscurance()+bloom*strength*.145));
   gl_FragColor=vec4(c,1.);
   #include <colorspace_fragment>
   gl_FragColor.rgb+=(fract(52.982*fract(dot(gl_FragCoord.xy,vec2(.06711,.005837))))-.5)/255.;
 }`,
  );
  const size = finish.uniforms.size.value;
  const render = (exposure, strength, cinema) => {
    renderer.getDrawingBufferSize(size);
    const full = cinema;
    const samples = full ? Math.min(4, renderer.capabilities.maxSamples) : 0;
    if (beauty.samples !== samples) {
      beauty.samples = samples;
      beauty.dispose();
    }
    beauty.setSize(size.x, size.y);
    renderer.setRenderTarget(beauty);
    renderer.render(scene, camera);
    quad.material = down;
    let prev = beauty;
    for (const m of mip) {
      m.setSize(Math.max(1, prev.width >> 1), Math.max(1, prev.height >> 1));
      down.uniforms.src.value = prev.texture;
      down.uniforms.stepUV.value.set(0.92 / prev.width, 0.92 / prev.height);
      down.uniforms.first.value = prev === beauty ? 1 : 0;
      renderer.setRenderTarget(m);
      renderer.render(stage, screen);
      prev = m;
    }
    quad.material = finish;
    finish.uniforms.scale.value =
      0.5 * size.y * camera.projectionMatrix.elements[5];
    finish.uniforms.cinema.value = cinema;
    finish.uniforms.strength.value = strength;
    finish.uniforms.exposure.value = exposure;
    renderer.setRenderTarget(null);
    renderer.render(stage, screen);
  };
  // Programs depend on the target they draw into, so compile each pass
  // against its own. KHR_parallel_shader_compile keeps this off the main thread.
  render.prepare = async () => {
    const maps = new Set();
    scene.traverse((o) => {
      for (const m of [o.material].flat())
        for (const key of ["map", "bumpMap", "emissiveMap"])
          if (m?.[key]) maps.add(m[key]);
    });
    for (const map of maps) renderer.initTexture(map);
    renderer.setRenderTarget(beauty);
    const pending = [renderer.compileAsync(scene, camera)];
    quad.material = down;
    renderer.setRenderTarget(mip[0]);
    pending.push(renderer.compileAsync(stage, screen));
    quad.material = finish;
    renderer.setRenderTarget(null);
    pending.push(renderer.compileAsync(stage, screen));
    await Promise.all(pending);
  };
  return render;
}
