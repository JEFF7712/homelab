/* Draws a shaded scene as text. Three passes: the scene is rendered with six
   samples per character, each character picks the glyph whose ink sits where the
   light is, then the glyphs are painted. */
const SETS = " .`'-,:_~\"^;!i|/\\()<>+=*?cvrxzsnuoaeLTJYCFt1l7jIZV235469SXPAEUOKHNDRGBQWM8&%$#@0";
const QUAD = `#version 300 es
void main(){ vec2 p=vec2((gl_VertexID<<1)&2,gl_VertexID&2); gl_Position=vec4(p*2.-1.,0,1); }`;
const MATCH = `#version 300 es
precision highp float; precision highp int;
uniform sampler2D scene, shapes; uniform int count; out vec4 o;
void main(){
  ivec2 c=ivec2(gl_FragCoord.xy); float s[6]; float top=0.,sum=0.,heat=0.;
  for(int i=0;i<6;i++){ vec4 v=texelFetch(scene,c*ivec2(2,3)+ivec2(i%2,i/2),0); s[i]=v.r; top=max(top,v.r); sum+=v.r; heat+=v.g*v.r; }
  float mean=sum/6.; if(top<.02){ o=vec4(0); return; }
  vec3 a=vec3(s[0],s[1],s[2]),b=vec3(s[3],s[4],s[5]);
  a=mix(a,pow(a/top,vec3(1.7))*top,.75); b=mix(b,pow(b/top,vec3(1.7))*top,.75);
  float best=1e9; int pick=0;
  for(int g=0;g<count;g++){ vec3 x=texelFetch(shapes,ivec2(g,0),0).rgb-a,y=texelFetch(shapes,ivec2(g,1),0).rgb-b; float d=(dot(x,x)+dot(y,y))*(1.+.5*fract(sin(dot(vec3(c,g),vec3(12.9898,78.233,37.719)))*43758.5453)); if(d<best){best=d;pick=g;} }
  o=vec4(float(pick)/255.,mean,sum>0.?heat/sum:0.,top);
}`;
const PAINT = `#version 300 es
precision highp float; precision highp int;
uniform sampler2D cells, atlas; uniform ivec2 cell; uniform vec3 ink, accent; uniform ivec2 size; out vec4 o;
void main(){
  ivec2 p=ivec2(gl_FragCoord.xy), c=p/cell; if(c.x>=size.x||c.y>=size.y){ o=vec4(0); return; }
  vec4 v=texelFetch(cells,c,0); int g=int(v.r*255.+.5); ivec2 q=p%cell;
  float a=texelFetch(atlas,ivec2(g*cell.x+q.x,cell.y-1-q.y),0).r;
  float l=clamp(pow(mix(v.g,v.a,.5),.62)*1.2,0.,1.);
  vec3 tint=mix(ink,mix(accent,vec3(1.,.8,.6),smoothstep(.8,1.05,l)*.6),smoothstep(.12,.6,v.b));
  o=vec4(tint*l*a,1);
}`;

function program(gl, source) {
  const made = gl.createProgram();
  for (const [kind, text] of [[gl.VERTEX_SHADER, QUAD], [gl.FRAGMENT_SHADER, source]]) {
    const shader = gl.createShader(kind);
    gl.shaderSource(shader, text); gl.compileShader(shader); gl.attachShader(made, shader);
  }
  gl.linkProgram(made);
  if (!gl.getProgramParameter(made, gl.LINK_STATUS)) throw new Error(gl.getAttachedShaders(made).map(s => gl.getShaderInfoLog(s)).join("\n") || gl.getProgramInfoLog(made));
  const at = new Map();
  return { use: () => gl.useProgram(made), at: name => { if (!at.has(name)) at.set(name, gl.getUniformLocation(made, name)); return at.get(name); } };
}

const rgb = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255);

/* scene: GLSL for the first pass. Writes o.r light, o.g heat, and reads `view`
   (pixels) plus whatever tick() sets. Returns null without WebGL 2. */
export function createGlyphs(canvas, { scene, font, ink, accent, cell, tick }) {
  const gl = canvas.getContext("webgl2", { alpha: false, antialias: false, depth: false, powerPreference: "low-power" });
  if (!gl || gl.isContextLost()) return null;
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  let passes, targets = [], atlas, shapes, cw, ch, cols = 0, rows = 0, count, frame = 0, shown = false, dead = false, last = 0, slow = 0, coarse = 1;
  const touch = matchMedia("(pointer: coarse)").matches;

  const texture = () => {
    const made = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, made);
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
    return made;
  };
  function target(w, h) {
    const tex = texture(), fb = gl.createFramebuffer();
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    gl.bindFramebuffer(gl.FRAMEBUFFER, fb); gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
    return { tex, fb, w, h };
  }

  function setup() {
    passes = [scene, MATCH, PAINT].map(source => program(gl, source));
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    targets = []; cw = 0;
  }
  function letters() {
    const sheet = document.createElement("canvas"), set = [...SETS];
    count = set.length; sheet.width = count * cw; sheet.height = ch;
    const pen = sheet.getContext("2d", { willReadFrequently: true });
    pen.fillStyle = "#000"; pen.fillRect(0, 0, sheet.width, ch); pen.fillStyle = "#fff"; pen.textAlign = "center"; pen.textBaseline = "alphabetic";
    pen.font = `100px ${font}`;
    pen.font = `${cw / pen.measureText("M").width * 100 * 1.06}px ${font}`;
    set.forEach((c, i) => { pen.save(); pen.beginPath(); pen.rect(i * cw, 0, cw, ch); pen.clip(); pen.fillText(c, (i + .5) * cw, ch * .85); pen.restore(); });
    const px = pen.getImageData(0, 0, sheet.width, ch).data, ink = new Uint8Array(sheet.width * ch), form = new Float32Array(count * 6);
    for (let i = 0; i < ink.length; i++) ink[i] = px[i * 4];
    for (let g = 0; g < count; g++) for (let y = 0; y < ch; y++) for (let x = 0; x < cw; x++)
      form[g * 6 + (2 - Math.min(2, Math.floor(y * 3 / ch))) * 2 + Math.min(1, Math.floor(x * 2 / cw))] += ink[y * sheet.width + g * cw + x];
    const top = Math.max(...form), packed = new Uint8Array(count * 2 * 4);
    for (let g = 0; g < count; g++) for (let k = 0; k < 6; k++) packed[(Math.floor(k / 3) * count + g) * 4 + k % 3] = 255 * form[g * 6 + k] / top;
    atlas = texture(); gl.texImage2D(gl.TEXTURE_2D, 0, gl.R8, sheet.width, ch, 0, gl.RED, gl.UNSIGNED_BYTE, ink);
    shapes = texture(); gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, count, 2, 0, gl.RGBA, gl.UNSIGNED_BYTE, packed);
  }
  function size() {
    const dpr = Math.min(2, devicePixelRatio || 1), w = Math.round(canvas.clientWidth * dpr), h = Math.round(canvas.clientHeight * dpr);
    if (!w || !h) return false;
    const [x, y] = typeof cell === "function" ? cell(canvas.clientWidth, dpr) : cell, nw = Math.round(x * dpr * coarse), nh = Math.round(y * dpr * coarse);
    if (canvas.width === w && canvas.height === h && nw === cw && targets.length) return true;
    canvas.width = w; canvas.height = h;
    if (nw !== cw || nh !== ch) { gl.deleteTexture(atlas); gl.deleteTexture(shapes); cw = nw; ch = nh; letters(); }
    for (const t of targets) { gl.deleteTexture(t.tex); gl.deleteFramebuffer(t.fb); }
    cols = Math.ceil(w / cw); rows = Math.ceil(h / ch);
    targets = [target(cols * 2, rows * 3), target(cols, rows)];
    return true;
  }
  const bind = (unit, tex, where) => { gl.activeTexture(gl.TEXTURE0 + unit); gl.bindTexture(gl.TEXTURE_2D, tex); gl.uniform1i(where, unit); };
  function into(pass, t) {
    passes[pass].use(); gl.bindFramebuffer(gl.FRAMEBUFFER, t?.fb || null); gl.viewport(0, 0, t ? t.w : canvas.width, t ? t.h : canvas.height);
    return passes[pass].at;
  }
  const quad = () => gl.drawArrays(gl.TRIANGLES, 0, 3);

  function draw(time) {
    frame = 0;
    if (dead || gl.isContextLost()) return;
    // Phones draw every other frame to save battery.
    if (touch && !calm.matches && time - last < 28) { wake(); return; }
    // A device that can't keep up gets larger characters instead of a slideshow.
    slow = time - last < 250 ? slow * .95 + (time - last > 75 ? .05 : 0) : 0;
    if (slow > .6 && coarse < 1.5) { coarse += .25; slow = 0; }
    if (!size()) return;
    const step = Math.min(.1, (time - last) / 1000 || 0);
    last = time;
    let at = into(0, targets[0]);
    gl.uniform2f(at("view"), targets[0].w, targets[0].h);
    tick({ gl, at, bind, time: time / 1000, step: calm.matches ? 0 : step, aspect: canvas.width / canvas.height });
    quad();
    at = into(1, targets[1]); bind(0, targets[0].tex, at("scene")); bind(1, shapes, at("shapes")); gl.uniform1i(at("count"), count); quad();
    at = into(2, null); bind(0, targets[1].tex, at("cells")); bind(1, atlas, at("atlas"));
    gl.uniform2i(at("cell"), cw, ch); gl.uniform2i(at("size"), cols, rows); gl.uniform3fv(at("ink"), rgb(ink)); gl.uniform3fv(at("accent"), rgb(accent)); quad();
    if (!calm.matches) wake();
  }
  function wake() { if (!frame && shown && !dead && !document.hidden) frame = requestAnimationFrame(draw); }

  setup();
  const off = new AbortController(), on = (node, name, run) => node.addEventListener(name, run, { signal: off.signal });
  const sight = new IntersectionObserver(([entry]) => { shown = entry.isIntersecting; wake(); });
  const shape = new ResizeObserver(wake);
  sight.observe(canvas); shape.observe(canvas);
  on(document, "visibilitychange", wake); on(calm, "change", wake);
  on(canvas, "webglcontextlost", event => event.preventDefault());
  on(canvas, "webglcontextrestored", () => { setup(); wake(); });
  document.fonts.load(`12px ${font}`).finally(() => { cw = 0; wake(); });
  return { wake, on, destroy() { dead = true; cancelAnimationFrame(frame); off.abort(); sight.disconnect(); shape.disconnect(); gl.getExtension("WEBGL_lose_context")?.loseContext(); } };
}
