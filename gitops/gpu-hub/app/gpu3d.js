// A graphics card raycast into text. Cells take 2x3 samples, edges get the
// glyph whose measured ink fits best.
import { palette } from "/core.js";

const GLYPHS = " .:-=+*#%@,;'`\"^~_/\\|()<>[]{}!LJT", STEPS = 6, GOLD = 2, HOT = 4, TAU = Math.PI * 2;
const { abs, floor, min, max, round, sin, cos, sqrt, atan2 } = Math;
const fract = x => x - floor(x), clamp = (x, a, b) => x < a ? a : x > b ? b : x;

// Shaders return luminance 0..1, plus GOLD or HOT as a tint, or below 0 for a hole.
function model(kind, live, tall) {
  const quads = [], X = [1, 0, 0], Y = [0, 1, 0], B = [-1, 0, 0], F = [0, 0, 1], K = [0, 0, -1];
  const quad = (c, u, v, hu, hv, sh, rim = .6) => quads.push({
    c, u, v, hu, hv, rim, sh: typeof sh === "number" ? () => sh : sh,
    n: [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]],
  });
  function box(x, y, z, a, b, c, { all = .12, front = all, back = all, right = all, left = all, top = all, bottom = all }) {
    quad([x, y, z + c], X, Y, a, b, front); quad([x, y, z - c], B, Y, a, b, back);
    quad([x + a, y, z], K, Y, c, b, right); quad([x - a, y, z], F, Y, c, b, left);
    quad([x, y + b, z], X, K, a, c, top); quad([x, y - b, z], X, F, a, c, bottom);
  }
  // Repeats stay below the sampling rate to avoid moire.
  const comb = (x, per) => fract(x * min(per, live.res / 4));
  const line = d => abs(d) < .7 / live.res;
  const glow = () => live.load > .02 ? HOT + .3 + .6 * live.load : 0;

  if (kind === "laptop") {
    const W = 1.24, slots = s => comb(s, 11) < .5 ? 0 : glow() || .35;
    const deck = (s, t) => {
      if (t > .64) return abs(s) < W - .12 && t < .78 ? slots(s) : .1;
      const row = (t + .2) * 6.2, pad = max(abs(s) - .4, abs(t + .52) - .22);
      if (row > 0 && row < 5 && abs(s) < W - .12)
        return fract(row) < .36 || (row > 1 || abs(s) > .5) && fract((s + W) * 5.4 + floor(row) * .3) < .3 ? 0 : .62;
      return line(pad) ? .7 : .1;
    };
    const screen = (s, t) => {
      const x = (s + W - .2) / (2 * W - .4);
      return x < 0 || x > 1 || t < -.6 || t > x - .5 || fract(x * min(24, live.res / 2)) < .3 ? .02 : x < live.load ? HOT + .85 : .3;
    };
    box(0, -.55, .1, W, .07, .84, { top: deck, back: slots });
    const up = [0, .955, -.296], lid = (x, z, ...rest) => quad([x, .285, z - .97], ...rest);
    lid(0, .03, X, up, W, .78, screen);
    lid(0, -.03, B, up, W, .78, (s, t) => abs(s) + abs(t) < .14 ? .95 : .12);
    lid(W, 0, K, up, .03, .78, .5); lid(-W, 0, F, up, .03, .78, .5);
    return { quads, fit: [1.72, 1.34], lift: -.2 };
  }

  const server = kind === "server", pair = tall && !server, L = pair ? 1.06 : 1.5, H = server ? .52 : .64, Z = server ? .2 : .25;
  const ports = (s, t) => {
    const a = abs(s - .1);
    return a > .08 || abs(t - .12) > .42 ? .3 : a < .05 && comb(t, 4) < .6 ? 0 : .9;
  };
  box(-L - .03, .02, 0, .025, H + .12, Z + .05, { left: ports, all: .45 });
  const fingers = s => abs(s + .525) < .035 ? -1 : comb(s, 16) < .6 ? GOLD + .9 : 0;
  quad([.2 - L * .43, -H - .06, .07 - Z], X, Y, .68, .1, fingers, 0);
  quad([.2 - L * .43, -H - .06, .03 - Z], B, Y, .68, .1, s => fingers(-s), 0);
  const back = (s, t) => {
    const x = abs(s + .1 * L), y = abs(t), r = max(x, y);
    if (s > L * .3 && s < L - .15 && y < H - .15) return comb(s - t * .6, 6) < .5 ? 0 : .5;
    return line(r - .28) || r < .28 && line(x - y) ? .6 : .1;
  };
  box(L - .5, H + .04, -.03, .2, .05, .1, { top: s => comb(s, 12) < .5 ? 0 : .7, all: .4 });

  if (server) {
    const fin = t => t * min(9, live.res / 5);
    const front = (s, t) => {
      const rim = max(abs(t) - H + .09, s - L + .1, -.98 - s);
      return line(rim) ? .7 : rim > 0 ? .12 : -1;
    };
    const sink = (s, t) => {
      const f = fract(fin(t)), on = live.load * .6, flow = fract(s * .5 - live.flow + floor(fin(t)) * .37);
      return f > .75 ? .75 : f > .5 ? .3 : flow < on ? HOT + .2 + .75 * flow / on : 0;
    };
    const open = (s, t) => abs(s) > .15 ? .5 : fract(fin(t)) > .5 ? .7 : glow();
    box(0, 0, 0, L, H, Z, { front, right: open, back, all: (s, t) => abs(t) < .04 ? 0 : .14 });
    quad([0, 0, Z - .09], X, Y, L, H, sink, 0);
    return { quads, fit: [1.66, .84], lift: 0 };
  }

  const P = .97, R = .43, near = pair ? s => s < 0 ? s + .5 : s - .5 : s => s < -.485 ? s + P : s > .485 ? s - P : s;
  const front = (s, t) => {
    const x = near(s), r = sqrt(x * x + t * t), y = abs(t), k = y - .27 - (.485 - abs(x)) * .9;
    if (r < R) return r > .13 ? -1 : r > .09 ? .85 : .1;
    if (r < R + .06) return fract(.25 - atan2(t, x) / TAU) < live.load ? HOT + .95 : .55;
    return line(k) && y < H - .07 ? .6 : line(abs(x) - .485) && y < .27 ? .5 : k > 0 ? .2 : .07;
  };
  const fan = (s, t) => {
    const x = near(s), r = sqrt(x * x + t * t), p = fract(atan2(t, x) / TAU * 7 + r * 2.3 - live.spin);
    return r > R ? .05 : p < .78 ? (.95 - p * 1.05) * (.55 + r) : 0;
  };
  const top = (s, t) => {
    const k = (s + L - .3) / L;
    if (t > 0) return t > .2 ? .3 : comb(s, 11) < .5 ? .6 : 0;
    return abs(t + .12) < .05 && k > 0 && k < 1 ? k < live.load ? HOT + .9 : .3 : .1;
  };
  box(0, 0, 0, L, H, Z, { front, back, top });
  quad([0, 0, Z - .13], X, Y, L, H, fan, 0);
  return { quads, fit: [pair ? 1.2 : 1.66, .9], lift: 0 };
}

// Canvas lifecycle, shared with stage.js. draw() returns true to keep going.
export function animate(canvas, resize, draw) {
  const calm = matchMedia("(prefers-reduced-motion: reduce)"), stop = new AbortController();
  const on = (target, name, run) => target.addEventListener(name, run, { signal: stop.signal });
  let raf = 0, last = 0, seen = true, fresh = true;
  const queue = () => { raf ||= requestAnimationFrame(frame); }, wake = () => { fresh = true; queue(); };
  const idle = () => !seen || document.hidden;
  function frame(at) {
    raf = 0;
    if (idle()) return;
    if (!fresh && at - last < 31) return queue();
    const step = min(.1, (at - last) / 1000);
    last = at; fresh = false;
    if (draw(step)) queue();
  }
  const size = new ResizeObserver(() => { resize(); wake(); });
  const view = new IntersectionObserver(list => { seen = list.at(-1).isIntersecting; if (seen) wake(); });
  size.observe(canvas); view.observe(canvas);
  on(document, "themechange", () => { resize(true); wake(); });
  on(document, "visibilitychange", wake); on(calm, "change", wake);
  return { calm, on, wake, idle, destroy() { cancelAnimationFrame(raf); raf = -1; size.disconnect(); view.disconnect(); stop.abort(); } };
}

export function createGpu(canvas, options) {
  const ctx = canvas.getContext("2d", { alpha: false }), { calm, on, wake, destroy } = animate(canvas, measure, frame);
  const live = { load: 0, time: 0, spin: 0, flow: 0, res: 40 }, drag = { yaw: 0, pitch: 0, vy: 0 };
  const YAW = -.52, off = () => now.state === "offline" || now.state === "paused", still = () => calm.matches || now.spin === false || off();
  let now = { load: 0, ...options }, body, atlas, shapes, match, depth, lum, drawn;
  let cw, ch, cols = 0, rows, turn = YAW;

  function measure() {
    const p = palette(), w = canvas.clientWidth, h = canvas.clientHeight, dpr = min(2, devicePixelRatio || 1);
    if (!(cols = w * h)) return;
    body = model(now.kind, live, w < h * 1.3);
    canvas.width = round(w * dpr); canvas.height = round(h * dpr);
    cw = round(clamp(sqrt(w * h) / 150, dpr > 1 ? 4.2 : 4.8, 7) * dpr);
    ctx.font = "100px " + p.font;
    const size = cw / ctx.measureText("M").width * 100, n = GLYPHS.length, inks = [p.line, p.faint, p.dim, p.ink, p.used, p.hot];
    ch = round(size * 1.16);
    cols = floor(canvas.width / cw); rows = floor(canvas.height / ch);
    atlas = document.createElement("canvas");
    atlas.width = n * cw; atlas.height = 6 * ch;
    const pen = atlas.getContext("2d", { alpha: false });
    pen.fillStyle = p.bg; pen.fillRect(0, 0, n * cw, 6 * ch);
    pen.font = size + "px " + p.font; pen.textAlign = "center";
    for (let i = 0; i < n * 6; i++) {
      const x = i % n * cw, y = floor(i / n) * ch;
      pen.save(); pen.beginPath(); pen.rect(x, y, cw, ch); pen.clip();
      pen.fillStyle = inks[y / ch]; pen.fillText(GLYPHS[i % n], x + cw / 2, y + ch * .78); pen.restore();
    }
    const px = pen.getImageData(0, 3 * ch, n * cw, ch).data;
    shapes = new Float32Array(n * 6);
    for (let y = 0; y < ch; y++) for (let x = 0; x < n * cw; x++)
      shapes[floor(x / cw) * 6 + floor(y * 3 / ch) * 2 + floor(x % cw * 2 / cw)] += abs(px[(y * n * cw + x) * 4] - px[0]);
    const full = max(...shapes) * .85 || 1;
    shapes = shapes.map(v => min(1, v / full));
    match = new Uint8Array(STEPS ** 6).fill(255);
    depth = new Float32Array(cols * rows * 6); lum = new Float32Array(depth.length);
    drawn = new Int16Array(cols * rows);
    ctx.fillStyle = p.bg; ctx.fillRect(0, 0, canvas.width, canvas.height);
  }

  function glyph(key) {
    let best = 0, low = 99;
    for (let g = 0; g < GLYPHS.length; g++) {
      let gap = 0;
      for (let i = 5, rest = key; i >= 0; i--, rest = floor(rest / STEPS)) gap += (rest % STEPS / (STEPS - 1) - shapes[g * 6 + i]) ** 2;
      if (gap < low) { low = gap; best = g; }
    }
    return match[key] = best;
  }

  function cast() {
    depth.fill(0); lum.fill(-1);
    // Lingers on the front
    const yaw = turn - .78 * sin(turn - YAW) + drag.yaw, pitch = clamp(.34 + .1 * sin(live.time * .31) + drag.pitch, -1.4, 1.4);
    const a = cos(yaw), b = sin(yaw), c = cos(pitch), d = sin(pitch), far = 6.2, W = cols * 2, T = rows * 3;
    const rot = ([x, y, z]) => { const k = z * a - x * b; return [x * a + z * b, y * c - k * d, y * d + k * c]; };
    const dot = (p, q) => p[0] * q[0] + p[1] * q[1] + p[2] * q[2];
    const scale = min(canvas.width / body.fit[0], canvas.height / body.fit[1]) * .465 * far, sx = cw / 2 / scale, sy = ch / 3 / scale;
    live.res = 1 / sx / far;
    for (const { c: mid, u, v: w, n, hu, hv, sh, rim } of body.quads) {
      const C = rot(mid), U = rot(u), V = rot(w), N = rot(n);
      C[1] += body.lift; C[2] -= far;
      const plane = dot(N, C);
      if (plane > -1e-3) continue;
      let x0 = W, x1 = 0, y0 = T, y1 = 0;
      for (let i = 0; i < 4; i++) {
        const s = i & 1 ? hu : -hu, t = i & 2 ? hv : -hv, z = -(C[2] + U[2] * s + V[2] * t);
        const x = (C[0] + U[0] * s + V[0] * t) / z / sx + W / 2, y = T / 2 - (C[1] + U[1] * s + V[1] * t) / z / sy;
        x0 = min(x0, x); x1 = max(x1, x); y0 = min(y0, y); y1 = max(y1, y);
      }
      x0 = max(0, floor(x0)); x1 = min(W, x1); y0 = max(0, floor(y0)); y1 = min(T, y1);
      const cu = dot(C, U), cv = dot(C, V), eu = hu - 1.1 / live.res, ev = hv - 1.1 / live.res;
      const lit = .5 + .75 * max(0, dot(N, [-.38, .62, .68]));
      for (let y = y0; y < y1; y++) {
        const dy = (T / 2 - y - .5) * sy;
        for (let x = x0, at = y * W + x0; x < x1; x++, at++) {
          const dx = (x + .5 - W / 2) * sx, near = (N[0] * dx + N[1] * dy - N[2]) / plane;
          if (near <= depth[at]) continue;
          const s = (dx * U[0] + dy * U[1] - U[2]) / near - cu, t = (dx * V[0] + dy * V[1] - V[2]) / near - cv;
          if (s > hu || s < -hu || t > hv || t < -hv) continue;
          let v = sh(s, t);
          if (v < 0) continue;
          if (v < GOLD) {
            if (rim && (s > eu || s < -eu || t > ev || t < -ev)) v += rim;
            v = min(1, v * lit);
          }
          depth[at] = near; lum[at] = v;
        }
      }
    }
  }

  const v = new Float32Array(6);
  function paint() {
    const W = cols * 2, left = (canvas.width - cols * cw) >> 1, top = (canvas.height - rows * ch) >> 1;
    const dim = now.state === "offline" ? 2 : now.state === "paused" ? 1 : 0;
    for (let cell = 0; cell < cols * rows; cell++) {
      const c = cell % cols, r = (cell - c) / cols, at = r * 3 * W + c * 2;
      let peak = 0, low = 1, sum = 0, hot = 0, gold = 0, key = 0, g = 0;
      for (let i = 0; i < 6; i++) {
        let l = max(0, lum[at + (i >> 1) * W + (i & 1)]);
        if (l >= HOT) { hot++; l -= HOT; } else if (l >= GOLD) { gold++; l -= GOLD; }
        v[i] = l; sum += l; if (l > peak) peak = l; if (l < low) low = l;
      }
      if (peak - low < .3) g = min(9, Math.ceil(sum * 1.5));
      else {
        const gain = (peak < .7 ? .85 / peak : 1.15) * (STEPS - 1);
        for (let i = 0; i < 6; i++) key = key * STEPS + min(STEPS - 1, round(v[i] * gain));
        g = match[key] === 255 ? glyph(key) : match[key];
      }
      const tone = hot > 1 ? 5 : gold > 1 ? 4 : peak < .2 ? 1 : peak < .6 ? 2 : 3;
      const code = g && (dim ? max(0, min(tone, 3) - dim) : tone) * 64 + g;
      if (drawn[cell] === code) continue;
      drawn[cell] = code;
      ctx.drawImage(atlas, (code & 63) * cw, (code >> 6) * ch, cw, ch, left + c * cw, top + r * ch, cw, ch);
    }
  }

  function frame(step) {
    const aim = off() ? 0 : clamp(now.load || 0, 0, 1);
    live.load = still() ? aim : live.load + (aim - live.load) * min(1, step * 2.5);
    if (!still()) {
      live.time += step; turn += step * .3;
      live.flow += step * (.12 + live.load * .4); live.spin += step * (live.load > .02 ? 1.2 + live.load * 7.5 : .25);
    }
    drag.vy *= Math.exp(-step * (drag.on ? 12 : 2.2));
    if (!drag.on) {
      drag.yaw += drag.vy * step;
      const ease = calm.matches ? 1 : step * .9;
      drag.yaw += (round(drag.yaw / TAU) * TAU - drag.yaw) * ease; drag.pitch -= drag.pitch * ease;
    }
    if (cols) { cast(); paint(); }
    return !still() || drag.on || abs(sin(drag.yaw / 2)) + abs(drag.pitch) + abs(drag.vy) > .002;
  }

  on(canvas, "pointerdown", event => { drag.on = true; canvas.setPointerCapture(event.pointerId); canvas.style.cursor = "grabbing"; wake(); });
  on(canvas, "pointermove", event => {
    if (!drag.on) return;
    const k = 4.5 / canvas.clientWidth, dx = event.movementX * k;
    drag.yaw += dx; drag.vy = clamp(drag.vy * .6 + dx * 24, -6, 6); drag.pitch = clamp(drag.pitch + event.movementY * k, -1.5, 1.1);
  });
  let last = scrollY;
  on(window, "scroll", () => {
    if (!still()) drag.vy = clamp(drag.vy + (scrollY - last) * .02, -6, 6);
    last = scrollY; wake();
  });
  for (const name of ["pointerup", "pointercancel"]) on(canvas, name, () => { drag.on = false; canvas.style.cursor = "grab"; wake(); });
  canvas.style.cursor = "grab"; canvas.style.touchAction = "pan-y";
  return {
    set(next) {
      const { kind } = now;
      now = { ...now, ...next };
      if (now.kind !== kind) measure();
      wake();
    },
    destroy,
  };
}
