/* The pool as a surface. Every machine is a chip floorplan standing in a sea of
   columns. Lit columns are VRAM in use, movement is load, and a job that gets
   placed crosses the surface to its machine and lands with a ripple. */
import { palette } from "/core.js";
import { createGlyphs } from "/glyphs.js";

const SCENE = `#version 300 es
precision highp float; precision highp int; precision highp sampler2D;
uniform vec2 view; uniform sampler2D ground; uniform ivec2 grid; uniform vec3 eye, right, up, ahead; uniform vec2 shift; uniform float lens, high, fade, wide, reach, clock; out vec4 o;
void main(){
  vec2 p=gl_FragCoord.xy*2./view-1.;
  vec3 d=normalize(ahead*lens+right*(p.x*wide+shift.x)+up*(p.y+shift.y)); d+=step(abs(d),vec3(1e-5))*1e-5;
  float t=max(0.,(high-eye.y)/d.y); if(d.y>=0.&&eye.y>high){ o=vec4(0); return; }
  vec2 low=-eye.xz/d.xz, hi=(vec2(grid)-eye.xz)/d.xz, a=min(low,hi), b=max(low,hi);
  t=max(t,max(a.x,a.y)+1e-4); float end=min(min(b.x,b.y),-eye.y/d.y); if(t>=end){ o=vec4(0); return; }
  vec3 q=eye+d*t; ivec2 c=ivec2(floor(q.xz)), s=ivec2(sign(d.xz)); vec2 inv=abs(1./d.xz), next=(vec2(c)+max(vec2(s),0.)-eye.xz)/d.xz; int axis=-1;
  for(int i=0;i<260;i++){
    if(c.x<0||c.y<0||c.x>=grid.x||c.y>=grid.y) break;
    vec4 v=texelFetch(ground,c,0); float y=eye.y+d.y*t, leave=min(next.x,next.y), l=-1.;
    if(v.b<0.){ if(eye.y+d.y*leave<v.r){ t=(v.r-eye.y)/d.y; l=-v.b*smoothstep(.1+t*.0042,t*.0026,length(fract(eye.xz+d.xz*t)-.5)); } }
    else if(y<v.r&&axis>=0){
      float w=axis==0?fract(eye.z+d.z*t):fract(eye.x+d.x*t), depth=v.r-y;
      l=v.b*(axis==0?.7:.34)*(.2+.8*exp(-depth*.3))*mix(1.,smoothstep(0.,.16,min(w,1.-w)),.55)+(depth<.2?v.b*.45:0.);
    } else if(eye.y+d.y*leave<v.r){
      t=(v.r-eye.y)/d.y; vec2 f=fract(eye.xz+d.xz*t); f=min(f,1.-f);
      vec2 g=eye.xz+d.xz*t; float sheen=.5+.5*sin(g.x*.31+g.y*.23+clock*.5)*cos(g.y*.37-g.x*.11-clock*.3); l=v.b*(.55+.45*smoothstep(.02,.2,min(f.x,f.y)))*(.62+.5*sheen);
    }
    if(l>=0.){ vec2 m=(eye.xz+d.xz*t)/vec2(grid); vec2 e=smoothstep(vec2(0),vec2(.16,.2),min(m,1.-m)); float fog=mix(1.,e.x*e.y,fade)*clamp(1.25-t/reach,.0,1.); o=vec4(clamp(l*fog,0.,1.),v.a,0,1); return; }
    if(leave>=end) break;
    t=leave; if(next.x<next.y){ next.x+=inv.x; c.x+=s.x; axis=0; } else { next.y+=inv.y; c.y+=s.y; axis=1; }
  }
  o=vec4(0);
}`;

const { abs, ceil, cos, exp, floor, hypot, max, min, round, sin, sqrt, PI } = Math;
const clamp = (x, a = 0, b = 1) => max(a, min(b, x)), mix = (a, b, t) => a + (b - a) * t, ease = t => t * t * (3 - 2 * t);
const hash = text => { let h = 2166136261; for (const c of text) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return h >>> 0; };
const random = seed => () => { seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };

/* A floorplan from the card's name: the area is split into blocks the way a die
   is, mirrored down the middle. The same model always gets the same plan. */
function floorplan(name, n) {
  const roll = random(hash(name)), plan = new Float32Array(n * n), order = new Float32Array(n * n), half = ceil(n / 2);
  const split = (x, y, w, h, deep) => {
    if (deep && (w > 3 || h > 3)) {
      const tall = h > w * 1.1 || (h > w * .9 && roll() < .5), size = tall ? h : w, cut = clamp(round(size * (.3 + .4 * roll())), 2, size - 2);
      if (size > 4) { tall ? (split(x, y, w, cut, deep - 1), split(x, y + cut, w, h - cut, deep - 1)) : (split(x, y, cut, h, deep - 1), split(x + cut, y, w - cut, h, deep - 1)); return; }
    }
    const level = [.12, .3, .5, .72, 1][floor(roll() * 5)], turn = roll();
    for (let j = y; j < y + h; j++) for (let i = x; i < x + w; i++) {
      const rim = (i === x || j === y) && w > 2 && h > 2;
      for (const k of [i, n - 1 - i]) { plan[j * n + k] = rim ? 0 : level; order[j * n + k] = clamp(turn * .92 + roll() * .08); }
    }
  };
  split(0, 0, half, n, 4);
  const rank = [...order.keys()].sort((a, b) => order[a] - order[b]);
  rank.forEach((cell, i) => { order[cell] = i / rank.length; });
  return { plan, order };
}

/* A layout takes the chips and the aspect ratio and returns the grid size, a
   spot for each chip, the queue (index to spot, or null) and the camera. */
export function surface(chips, aspect) {
  const wide = aspect > 1.2, per = wide ? (chips.length > 10 ? 5 : chips.length > 4 ? ceil(chips.length / 2) : max(1, chips.length)) : 2;
  const rows = max(1, ceil(chips.length / per)), gap = 20, deep = wide ? 24 : 30;
  const span = wide ? max(3, per) * gap + (rows > 1 ? 22 : 12) : 44, W = round(max(170, span * 2)), H = round(100 + rows * deep), x = W / 2, z = H / 2 + 8;
  const spots = chips.map((_, i) => { const row = floor(i / per), size = min(per, chips.length - row * per); return [x + (i % per - (size - 1) / 2) * gap + (wide ? 7 : 0), z + ((rows - 1) / 2 - row) * deep]; });
  const reach = wide ? max(span / aspect * (rows > 1 ? 1.16 : 1), rows * deep * 1.12) + 5 : max(span / aspect * 1.12, rows * deep * 1.12) + 8;
  return { grid: [W, H], spots, queue: i => wide ? [x - span / 2 + 3 + i % 2 * 5, z + (rows - 1) * deep / 2 - 4 - floor(i / 2) * 5] : [x - 14 + i * 5, z + rows * deep / 2 + 7],
    eye: [x - reach * .16, reach * .78, z + reach * .86], look: [x, 0, z + (wide ? -5 - rows : 9)], lens: 2.3, reach: reach * 2.5 };
}
// One chip up close. shift moves it sideways and down, in fractions of the view.
export const solo = (shiftX = 0, shiftY = 0) => ([chip], aspect) => {
  const n = chip?.n || 20, far = n * (aspect > 1.2 ? 1.5 : 2), W = 130, H = 110, x = W / 2, z = H / 2;
  return { grid: [W, H], spots: [[x, z]], queue: null, eye: [x - far * .5, far * .72, z + far * .75], look: [x, 1, z], lens: 2.3, reach: far * 2.6, shift: [shiftX * aspect, shiftY] };
};

export function createPool(canvas, { layout, onPlace }) {
  const colors = palette(), calm = matchMedia("(prefers-reduced-motion: reduce)");
  let chips = [], plan = null, W = 0, H = 0, ground, tex = null, wave, speed, clock = 0, flights = [], tilt = 0, turn = 0, wantTilt = 0, wantTurn = 0, queue = [], dirty = true, shapeKey = "", bump = 0, lastAspect = 0;

  function build(aspect) {
    plan = layout(chips, aspect); lastAspect = aspect; dirty = false;
    const [w, h] = plan.grid;
    if (w !== W || h !== H) { W = w; H = h; ground = new Float32Array(W * H * 4); wave = new Float32Array(W * H); speed = new Float32Array(W * H); tex = null; }
    chips.forEach((chip, i) => { [chip.x, chip.z] = plan.spots[i]; });
  }
  const drop = (x, z, force, r = 2) => {
    for (let j = max(1, floor(z - r)); j <= min(H - 2, z + r); j++) for (let i = max(1, floor(x - r)); i <= min(W - 2, x + r); i++) speed[j * W + i] += force * max(0, 1 - hypot(i - x, j - z) / r);
  };

  function simulate(step) {
    clock += step;
    const t = clock;
    bump += step;
    while (bump > 1 / 60) {
      bump -= 1 / 60;
      for (let j = 1; j < H - 1; j++) for (let i = 1, k = j * W + 1; i < W - 1; i++, k++) speed[k] = (speed[k] + .16 * (wave[k - 1] + wave[k + 1] + wave[k - W] + wave[k + W] - 4 * wave[k])) * .982;
      for (let k = 0; k < wave.length; k++) wave[k] = (wave[k] + speed[k]) * .996;
    }
    for (let j = 0, k = 0, o = 0; j < H; j++) for (let i = 0; i < W; i++, k++, o += 4) {
      const bend = 2.2 * sin(j * .07 + t * .21) + 1.6 * sin(i * .05 - t * .17);
      const a = i * .16 + j * .07 + bend + t * .55, b = j * .23 - i * .05 + bend * .7 - t * .4;
      const rise = wave[k], crest = .5 + .5 * sin(a) * cos(b);
      ground[o] = max(.02, .4 + crest * .9 + rise * 1.6);
      const ring = max(0, abs(rise) - .05) * 1.1;
      ground[o + 2] = ring > .05 ? min(.95, ring) : i % 3 === 0 && j % 3 === 0 ? -.16 - crest * .3 : 0; ground[o + 3] = clamp(rise * 2 - .1);
    }
    for (const chip of chips) {
      const { n, plan: base, order } = chip, near = 1 - exp(-step * 2.2);
      chip.load += (chip.want.load - chip.load) * near; chip.fill += (chip.want.fill - chip.fill) * near; chip.live += (chip.want.live - chip.live) * near; chip.glow += ((chip.hover ? 1 : 0) - chip.glow) * (1 - exp(-step * 10));
      const x0 = round(chip.x - n / 2), z0 = round(chip.z - n / 2);
      for (let b = -1; b <= n; b++) for (let a = -1; a <= n; a++) {
        const x = x0 + a, z = z0 + b; if (x < 0 || z < 0 || x >= W || z >= H) continue;
        const k = z * W + x, o = k * 4;
        if (a < 0 || b < 0 || a === n || b === n) { ground[o] = .1; ground[o + 2] = .02; ground[o + 3] = 0; continue; }
        const at = b * n + a, p = base[at], lit = clamp((chip.fill - order[at]) * 14 + .5) * (chip.fill > .004 ? 1 : 0);
        const beat = .5 + .5 * sin(a * .42 + sin(b * .3 + t * .8) * 1.2 + t * 1.5 + chip.seed) * cos(b * .38 - t * 1.1 + chip.seed * 2);
        const work = lit * chip.load * beat;
        ground[o] = 2.4 + p * 5.2 * (.3 + .7 * chip.live) + work * 1.7 + wave[k] * .8;
        ground[o + 2] = clamp((.12 + .5 * chip.live) * (.35 + .95 * p) + lit * (.3 + .55 * beat * chip.load) + chip.glow * .14 + max(0, wave[k]) * .4);
        ground[o + 3] = clamp(lit * 1.2 + max(0, wave[k]));
      }
    }
    const stack = (x, z, size, height, light, heat) => {
      for (let j = round(z - size / 2); j < round(z + size / 2); j++) for (let i = round(x - size / 2); i < round(x + size / 2); i++) {
        if (i < 0 || j < 0 || i >= W || j >= H) continue;
        const o = (j * W + i) * 4; if (ground[o] > height) continue;
        ground[o] = height; ground[o + 2] = light; ground[o + 3] = heat;
      }
    };
    if (plan.queue) queue.forEach((job, i) => {
      const [x, z] = plan.queue(i); job.x = x; job.z = z;
      stack(x, z, 3, 1.2 + sqrt(job.size) * .55, .62, 0);
    });
    flights = flights.filter(f => {
      f.t += step / f.time;
      const e = ease(clamp(f.t)), x = mix(f.from[0], f.to[0], e), z = mix(f.from[1], f.to[1], e);
      if (f.t >= 1) { drop(f.to[0], f.to[1], f.force, 3.5); f.done?.(); return false; }
      stack(x, z, 3, 2.2 + 5 * sin(PI * e), 1, f.heat);
      if (step) drop(x, z, .05, 2);
      return true;
    });
  }

  const basis = () => {
    const look = plan.look, out = [plan.eye[0] - look[0], plan.eye[1] - look[1], plan.eye[2] - look[2]];
    const r = hypot(out[0], out[2]), far = hypot(r, out[1]), yaw = Math.atan2(out[0], out[2]) + turn, pitch = clamp(Math.atan2(out[1], r) + tilt, .12, 1.45);
    const eye = [look[0] + far * cos(pitch) * sin(yaw), look[1] + far * sin(pitch), look[2] + far * cos(pitch) * cos(yaw)];
    const ahead = [(look[0] - eye[0]) / far, (look[1] - eye[1]) / far, (look[2] - eye[2]) / far], len = hypot(ahead[0], ahead[2]);
    const right = [-ahead[2] / len, 0, ahead[0] / len];
    const up = [right[1] * ahead[2] - right[2] * ahead[1], right[2] * ahead[0] - right[0] * ahead[2], right[0] * ahead[1] - right[1] * ahead[0]];
    return { eye, ahead, right, up };
  };

  const art = createGlyphs(canvas, {
    scene: SCENE, font: colors.font, ink: colors.ink, accent: colors.accent, cell: (w, dpr) => dpr > 1.4 ? [w < 700 ? 3.5 : 4, w < 700 ? 5.5 : 6] : [4, 6],
    tick({ gl, at, bind, step, aspect }) {
      if (dirty || abs(aspect - lastAspect) > .01) build(aspect);
      tilt += (wantTilt - tilt) * (1 - exp(-step * 6)); turn += (wantTurn - turn) * (1 - exp(-step * 6));
      simulate(step);
      if (!tex) { tex = gl.createTexture(); gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_2D, tex); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST); }
      bind(2, tex, at("ground"));
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA32F, W, H, 0, gl.RGBA, gl.FLOAT, ground);
      const { eye, ahead, right, up } = basis();
      gl.uniform2i(at("grid"), W, H); gl.uniform3fv(at("eye"), eye); gl.uniform3fv(at("ahead"), ahead); gl.uniform3fv(at("right"), right); gl.uniform3fv(at("up"), up);
      gl.uniform1f(at("lens"), plan.lens); gl.uniform1f(at("wide"), aspect); gl.uniform2fv(at("shift"), plan.shift || [0, 0]); gl.uniform1f(at("high"), 13); gl.uniform1f(at("fade"), 1); gl.uniform1f(at("reach"), plan.reach); gl.uniform1f(at("clock"), clock);
      if (onPlace) {
        const project = (x, y, z) => {
          const v = [x - eye[0], y - eye[1], z - eye[2]], dot = b => v[0] * b[0] + v[1] * b[1] + v[2] * b[2], deep = dot(ahead);
          return [(.5 + .5 * dot(right) * plan.lens / deep / aspect) * canvas.clientWidth, (.5 - .5 * dot(up) * plan.lens / deep) * canvas.clientHeight];
        };
        onPlace(chips.map(c => ({ id: c.id, at: project(c.x, 0, c.z + c.n / 2 + 1), top: project(c.x, 8, c.z - c.n / 2), back: c.z < max(...chips.map(o => o.z)) - 1 })), plan.queue && project(...(([x, z]) => [x, 0, z])(plan.queue(0))));
      }
    },
  });
  if (!art) return null;
  canvas.addEventListener("webglcontextrestored", () => { tex = null; });

  return {
    ...art,
    /* list: [{id, model, n, load, fill, live}] with load, fill and live in 0..1 */
    set(list) {
      const key = list.map(c => [c.id, c.model, c.n].join()).join("|");
      if (key !== shapeKey) {
        const old = new Map(chips.map(c => [c.id, c]));
        chips = list.map(c => old.get(c.id)?.n === c.n && old.get(c.id).model === c.model ? old.get(c.id) : { id: c.id, model: c.model, n: c.n, seed: hash(c.id) % 628 / 100, ...floorplan(c.model, c.n), load: 0, fill: 0, live: 0, glow: 0 });
        shapeKey = key; dirty = true;
      }
      list.forEach((c, i) => { chips[i].want = { load: c.load, fill: c.fill, live: c.live }; if (calm.matches) Object.assign(chips[i], chips[i].want); });
      art.wake();
    },
    line(jobs) { const old = new Map(queue.map(j => [j.id, j])); queue = jobs.map(j => ({ ...old.get(j.id), ...j })); art.wake(); },
    send(job, id) { if (calm.matches) return; const chip = chips.find(c => c.id === id), from = queue.find(j => j.id === job); if (chip && plan?.queue) flights.push({ from: from?.x != null ? [from.x, from.z] : plan.queue(0), to: [chip.x, chip.z], t: 0, time: 1.6, heat: 1, force: 1.1 }); },
    recall(id) { if (calm.matches) return; const chip = chips.find(c => c.id === id); if (chip && plan?.queue) { drop(chip.x, chip.z, -.9, 4); flights.push({ from: [chip.x, chip.z], to: plan.queue(0), t: 0, time: 1.6, heat: 0, force: .4 }); } },
    splash(id) { if (calm.matches) return; const chip = chips.find(c => c.id === id); if (chip && plan) drop(chip.x, chip.z, .7, chip.n / 2); },
    hover(id) { for (const c of chips) c.hover = c.id === id; },
    aim(x, y) { wantTurn = x; wantTilt = y; art.wake(); },
  };
}
