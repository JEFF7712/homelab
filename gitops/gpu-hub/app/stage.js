// The overview hero: queue, scheduler and every machine, wired together on one
// character grid. Packets move only when two consecutive payloads differ.
import { gpuName, pace, jobState, palette } from "/core.js";
import { animate } from "/gpu3d.js";

const LINE = 0, FAINT = 1, DIM = 2, INK = 3, USED = 4, HOT = 5, OK = 6, BAD = 7;
// Glyphs 0-94 are ASCII. Wires are direction masks painted as rectangles, so
// they join whatever the system font does.
const THIN = 96, THICK = 112, FULL = 128, EMPTY = 129, DOT = 130, DEG = 131, MORE = 132, COUNT = 133;
const U = 1, R = 2, D = 4, L = 8, H = R + L, V = U + D;
const QUEUE = 27, CORE = 19, SPEED = 95, CW = 7, CH = 14;
const RANK = { high: 0, normal: 1, low: 2 };
const RIM = [" .-\"\"\"-. ", "/       \\", "|       |", "\\       /", " '-...-' "];
const { floor, min, max, round, abs, ceil } = Math;
const clamp = (x, a, b) => max(a, min(b, x)), wrap = x => x - floor(x);
const cut = (text, n) => n < 1 ? "" : text.length > n ? text.slice(0, n - 1) + "\u2026" : text;
const active = job => job?.state === "starting" || job?.state === "running";
const toneOf = job => job?.state === "done" ? OK : job?.state === "failed" ? BAD : DIM;

export function createStage(canvas, { onPick } = {}) {
  const ctx = canvas.getContext("2d", { alpha: false }), { calm, on, wake, idle, destroy } = animate(canvas, rebuild, render);
  const items = new Map(), holds = new Map(), lit = new Map(), spin = new Map();
  let dpr, pw, ph, atlas, ground, cols = 0, rows, code, drawn, wires, place, hits = [], flights = [];
  let data, jobs = new Map(), machines = [], waiting = [], recent = [], counts = [];
  let coreUntil = 0, coreJob, hover = null, width;

  function prepare() {
    const p = palette();
    width = canvas.clientWidth;
    dpr = min(2, devicePixelRatio || 1); pw = round(CW * dpr); ph = round(CH * dpr);
    cols = floor(width * dpr / pw); ground = p.bg; place = null;
    atlas = document.createElement("canvas");
    const tones = [p.line, p.faint, p.dim, p.ink, p.used, p.hot, p.lentInk, p.bad], t = max(1, round(dpr));
    atlas.width = COUNT * pw; atlas.height = tones.length * ph;
    const pen = atlas.getContext("2d", { alpha: false });
    pen.fillStyle = ground; pen.fillRect(0, 0, atlas.width, atlas.height);
    pen.font = "100px " + p.font;
    pen.font = min(12.4 * dpr, pw / pen.measureText("M").width * 103) + "px " + p.font; pen.textAlign = "center";
    tones.forEach((tone, row) => {
      const y = row * ph, box = (g, a, b, w, h) => pen.fillRect(g * pw + a, y + b, w, h);
      pen.fillStyle = tone;
      for (let g = 1; g < COUNT; g++) {
        const text = g < 95 ? String.fromCharCode(32 + g) : { [DEG]: "\u00b0", [MORE]: "\u2026" }[g];
        if (text) { pen.save(); pen.beginPath(); pen.rect(g * pw, y, pw, ph); pen.clip(); pen.fillText(text, (g + .5) * pw, y + ph * .75); pen.restore(); }
        else if (g > THIN && g < FULL) {
          const m = g & 15, s = g > THICK ? t * 3 : t, x0 = (pw - s) >> 1, y0 = (ph - s) >> 1;
          if (m & U) box(g, x0, 0, s, y0 + s);
          if (m & D) box(g, x0, y0, s, ph - y0);
          if (m & L) box(g, 0, y0, x0 + s, s);
          if (m & R) box(g, x0, y0, pw - x0, s);
        }
      }
      box(FULL, 0, round(ph * .22), pw - t, round(ph * .56)); box(EMPTY, 0, ph >> 1, pw - t, t); box(DOT, pw >> 1, ph >> 1, t, t);
    });
  }

  const put = (x, y, glyph, tone) => { if (x >= 0 && y >= 0 && x < cols && y < rows) code[y * cols + x] = tone * COUNT + glyph; };
  const glyphOf = c => c === 0x2026 ? MORE : c === 0xb0 ? DEG : c > 31 && c < 127 ? c - 32 : 31;
  const write = (x, y, text, tone) => { for (let i = 0; i < text.length; i++) put(x + i, y, glyphOf(text.charCodeAt(i)), tone); };
  const right = (x, y, text, tone) => write(x - text.length, y, text, tone);
  const fill = (x, y, w, h, glyph, tone) => { for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) put(x + i, y + j, glyph, tone); };
  function box(x, y, w, h, tone, inside = 0) {
    const a = x + w - 1, b = y + h - 1;
    fill(x, y, w, h, inside, LINE);
    fill(x, y, w, 1, THIN + H, tone); fill(x, b, w, 1, THIN + H, tone); fill(x, y, 1, h, THIN + V, tone); fill(a, y, 1, h, THIN + V, tone);
    put(x, y, THIN + R + D, tone); put(a, y, THIN + L + D, tone); put(x, b, THIN + R + U, tone); put(a, b, THIN + L + U, tone);
  }

  function route(...points) {
    let [x, y] = points[0];
    const cells = [y * cols + x];
    for (const [nx, ny] of points) while (x !== nx || y !== ny) {
      if (x !== nx) x += Math.sign(nx - x); else y += Math.sign(ny - y);
      cells.push(y * cols + x);
    }
    return cells;
  }
  const joins = (cells, k) => {
    let mask = 0;
    for (const next of [cells[k - 1], cells[k + 1]]) if (next >= 0) mask |= next === cells[k] - 1 ? L : next === cells[k] + 1 ? R : next < cells[k] ? U : D;
    return mask & (mask - 1) ? mask : mask & H ? H : V; // ends run straight on
  };
  const wire = cells => { cells.forEach((cell, k) => { wires[cell] |= joins(cells, k); }); return cells; };

  function layout() {
    const n = machines.length, wide = cols >= 112, q = { y: 2 }, core = { x: 0, y: 7, w: CORE, h: 4 };
    const step = n > 8 ? 1 : 2, room = cols - QUEUE - CORE - 12 - step * ceil(n / 2);
    const perRow = wide ? clamp(ceil(n / (n > 8 ? 6 : 4)), 1, clamp(floor((room + 4) / 40), 1, 3)) : cols >= 84 && n > 1 ? 2 : 1;
    const pitch = 9 + max(1, perRow - 1), stack = ceil(n / perRow) * pitch, gap = wide ? 4 : 5;
    const cards = machines.map((m, i) => ({ col: i % perRow, y: floor(i / perRow) * pitch + pitch - 9 }));
    const spread = (x0, w) => { for (const c of cards) { c.w = w; c.x = x0 + c.col * (w + gap); } };
    if (wide) {
      core.h = max(11, n + 4); rows = max(27, stack, core.h + 2); core.y = (rows - core.h) >> 1;
      q.slots = min(6, floor((rows - 9) / 3)); q.out = rows - 5;
      for (const c of cards) { c.y += (rows - stack) >> 1; c.entry = c.col ? c.y - c.col : c.y + 4; }
      // Ports follow target height and lanes nest, so no two traces ever cross.
      const mid = core.y + (core.h >> 1), space = n <= (core.h - 3) / 2 ? 2 : 1;
      const order = [...cards].sort((a, b) => a.entry - b.entry);
      order.forEach((c, k) => { c.port = mid + (k - ((n - 1) >> 1)) * space; });
      let deep = 0;
      for (const side of [order.filter(c => c.entry < c.port), order.filter(c => c.entry > c.port).reverse()])
        side.forEach((c, k) => { deep = max(deep, c.lane = 2 + k * step); });
      const left = QUEUE + 7 + CORE + deep + 5, w = min(56, floor((cols - left + gap) / perRow) - gap), x0 = cols - (w + gap) * perRow + gap;
      spread(x0, w);
      core.x = QUEUE + 7 + floor((x0 - left) / 3);
      wires = new Uint8Array(cols * rows);
      const cx = core.x + CORE, bus = core.x - 3;
      for (const c of cards) {
        const lane = cx + (c.lane || 2);
        c.path = wire(route([cx, c.port], [lane, c.port], [lane, c.entry], [c.x - (c.col ? 2 : 1), c.entry], [c.x - (c.col ? 2 : 1), c.y + 4], [c.x - 1, c.y + 4]));
      }
      q.in = mid; q.at = slot => [0, 2 + slot * 3];
      q.path = slot => { const y = 3 + min(slot, q.slots) * 3; return route([QUEUE, y], [bus, y], [bus, mid], [core.x - 1, mid]); };
      q.exit = wire(route([core.x + 4, core.y + core.h], [core.x + 4, q.out], [13, q.out]));
    } else {
      q.slots = max(1, floor((cols + 1) / (QUEUE + 1)));
      core.w = min(cols, max(36, q.slots * (QUEUE + 1) - 1));
      rows = 12 + max(pitch, stack);
      spread(4, min(56, floor((cols - 4 + gap) / perRow) - gap));
      wires = new Uint8Array(cols * rows);
      for (const c of cards) {
        c.y += 12;
        c.path = wire(c.col ? route([1, 11], [1, c.y - 1], [c.x - 3, c.y - 1], [c.x - 3, c.y + 4], [c.x - 1, c.y + 4]) : route([1, 11], [1, c.y + 4], [c.x - 1, c.y + 4]));
      }
      q.at = slot => [slot * (QUEUE + 1), 2]; q.exit = [];
      q.path = slot => { const x = min(slot, q.slots - 1) * (QUEUE + 1) + 2; return route([x, 5], [x, 6]); };
    }
    place = { wide, q, core, cards };
    code = new Uint16Array(cols * rows); drawn = new Uint16Array(cols * rows);
    canvas.style.height = rows * ph / dpr + "px"; canvas.width = round(width * dpr); canvas.height = rows * ph;
    ctx.fillStyle = ground; ctx.fillRect(0, 0, canvas.width, canvas.height);
    flights = []; holds.clear();
  }

  function update(next) {
    const names = () => machines.map(m => m.name).join(), old = names(), before = jobs, t = performance.now();
    const quiet = !data || calm.matches || idle();
    data = next; machines = next.machines; jobs = new Map(next.jobs.map(j => [j.id, j]));
    waiting = next.jobs.filter(j => j.state === "queued").sort((a, b) => RANK[a.priority] - RANK[b.priority] || a.created - b.created);
    recent = next.jobs.filter(j => j.finished).sort((a, b) => b.finished - a.finished).slice(0, 3);
    counts = [[waiting.length, "waiting"], [next.jobs.filter(active).length, "running"], [machines.filter(m => m.state === "free").length, "free"]];
    canvas.setAttribute("aria-label", `${waiting.length} queued. ` + (machines.map(m => `${m.name} ${m.state}` + (m.job ? `, job ${m.job}` : "")).join("; ") || "No machines yet") + ".");
    if (!cols) prepare();
    if (!cols) return;
    if (!place || old !== names()) layout();
    const { q, cards, wide } = place, inner = Array(wide ? 14 : 4).fill(-1);
    const card = name => cards[machines.findIndex(m => m.name === name)], home = job => [...card(job.machine).path].reverse().concat(inner);
    let at = t + 60;
    const fly = (job, tone, cells) => {
      const done = at + cells.length / SPEED * 1000;
      flights.push({ job, tone, cells, at }); at += 260;
      return done;
    };
    if (!quiet) {
      const went = [], back = [], start = next.jobs.filter(job => active(job) && !active(before.get(job.id)) && card(job.machine));
      for (const was of before.values()) {
        if (!active(was) || !card(was.machine)) continue;
        const job = jobs.get(was.id);
        if (job?.state === "queued") back.push(was);
        else if (!active(job)) went.push(was);
        else if (job.interruptions > was.interruptions || job.machine !== was.machine) { back.push(was); if (card(job.machine)) start.push(job); }
      }
      for (const was of went) { const tone = toneOf(jobs.get(was.id)); lit.set(was.machine, { at, tone }); fly(was, tone, home(was).concat(q.exit)); }
      for (const was of back) {
        const job = jobs.get(was.id), slot = max(0, waiting.indexOf(job));
        const born = fly(was, BAD, home(was).concat(q.path(slot).reverse()));
        if (job.state === "queued") items.set(job.id, { job, slot, born });
      }
      for (const job of start) {
        const item = items.get(job.id);
        if (item) item.leave = at;
        const done = fly(job, HOT, q.path(item ? item.slot : q.slots).concat(inner, card(job.machine).path));
        holds.set(job.machine, done); lit.set(job.machine, { at: done, tone: HOT });
      }
    }
    for (const [id, item] of items) {
      const job = jobs.get(id);
      if (job?.state === "queued") item.leave = item.gone = 0;
      else if (quiet) items.delete(id);
      else if (!item.leave) item.gone ||= t;
    }
    waiting.forEach((job, slot) => {
      const item = items.get(job.id);
      if (!item) items.set(job.id, { job, slot, born: quiet ? 0 : at });
      else { if (item.slot !== slot) { item.from = item.slot; item.moved = at; item.slot = slot; } item.job = job; }
    });
    wake();
  }

  const over = (type, id) => id && hover?.type === type && hover.id === id;
  const hit = (type, id, x, y, w, h) => hits.push({ type, id, x, y, w, h });

  function drawQueue(t) {
    const { q, wide } = place, extra = waiting.length - q.slots;
    write(0, 0, "queue", INK); write(6, 0, String(waiting.length), DIM);
    if (extra > 0) right(QUEUE, 0, `+${extra} more`, DIM);
    if (!items.size) write(0, 3, "queue empty", FAINT);
    for (const [id, item] of items) {
      if (item.leave && item.leave < t || item.gone && t - item.gone > 900) { items.delete(id); continue; }
      if (item.born > t || item.slot >= q.slots) continue;
      const { job } = item, { owner, priority } = item.job, hot = over("job", id), end = item.gone ? jobs.get(id)?.state || "gone" : "";
      const slide = item.born ? clamp(1 - (t - item.born) / 260, 0, 1) : 0, k = item.moved ? clamp(1 - (t - item.moved) / 240, 0, 1) : 0;
      let [x, y] = q.at(item.slot);
      if (k) { const [fx, fy] = q.at(min(item.from, q.slots)); x += round((fx - x) * k); y += round((fy - y) * k); }
      x -= round(slide * slide * QUEUE);
      const tone = end ? toneOf(jobs.get(id)) : hot ? INK : priority === "low" ? LINE : FAINT, word = end || (priority === "normal" ? "" : priority);
      const edge = x + QUEUE - 2 - (word ? word.length + 1 : 0);
      box(x, y, QUEUE, 3, tone);
      if (!end && !slide) put(wide ? x + QUEUE - 1 : x + 2, wide ? y + 1 : y + 2, THIN + R + D + (wide ? U : L), tone);
      right(edge, y + 1, id, DIM); right(x + QUEUE - 2, y + 1, word, !end && priority === "high" ? HOT : DIM);
      write(x + 2, y + 1, cut(owner, edge - id.length - x - 3), end || priority === "low" && !hot ? DIM : INK);
      if (!end) hit("job", job.id, x, y, QUEUE, 3);
    }
    if (!wide) return;
    write(0, q.out, "your results", DIM);
    if (!recent.length) write(0, q.out + 2, "nothing yet", FAINT);
    recent.forEach((job, i) => {
      const y = q.out + 2 + i, hot = over("job", job.id);
      write(0, y, cut(job.owner, 9), hot ? INK : DIM); write(10, y, job.id, hot ? INK : FAINT); right(QUEUE, y, job.state, toneOf(job));
      hit("job", job.id, 0, y, QUEUE, 1);
    });
  }

  function drawWires(t) {
    const { q, cards } = place, trace = (cells, tone) => { for (const cell of cells) code[cell] = tone * COUNT + THIN + wires[cell]; };
    // The queue side is rewired every frame because packets come and go.
    const base = wires, used = min(q.slots, max(0, ...[...items.values()].filter(i => !i.gone && i.born <= t).map(i => i.slot + 1)));
    wires = wires.slice();
    const feeds = Array.from({ length: used }, (_, slot) => wire(q.path(slot)));
    for (const path of feeds) trace(path, FAINT);
    trace(q.exit, LINE);
    wires = base;
    const rank = m => over("machine", m.name) || over("job", m.job) ? 2 : m.state === "busy" && !(holds.get(m.name) > t) ? 1 : 0;
    machines.map((m, i) => [rank(m), m, cards[i].path]).sort((a, b) => a[0] - b[0]).forEach(([r, m, path]) => {
      const load = pace(m);
      trace(path, [LINE, FAINT, INK][r]);
      if (m.state === "offline") path.forEach((cell, k) => { if (k % 2) code[cell] = 0; });
      if (m.state === "busy" && r && load && !calm.matches)
        path.forEach((cell, k) => { if (wrap((k - spin.get(m.name) * 9) / 22) < .09) code[cell] = USED * COUNT + THIN + wires[cell]; });
    });
  }

  function drawCore(t) {
    const { core: { x, y, w, h }, wide, cards, q } = place, on = coreUntil > t, tone = on ? HOT : DIM;
    box(x, y, w, h, tone);
    if (!wide) {
      write(2, y + 1, "scheduler", INK);
      if (on) write(13, y + 1, cut(`${coreJob.owner} ${coreJob.id}`, w - 15), HOT);
      write(2, y + 2, cut(counts.map(c => c.join(" ")).join("  "), w - 4), DIM);
      if (cards.length) put(1, y + 3, THIN + H + D, tone);
      return;
    }
    for (let i = 2; i < w - 2; i += 2) {
      put(x + i, y, THIN + H + U, tone); put(x + i, y + h - 1, THIN + H + D, tone);
      put(x + i, y - 1, THIN + D, LINE); if (i !== 4) put(x + i, y + h, THIN + U, LINE);
    }
    put(x, q.in, THIN + V + L, tone);
    for (const c of cards) put(x + w - 1, c.port, THIN + V + R, tone);
    const top = y + ((h - 7) >> 1);
    write(x + 5, top, "scheduler", INK);
    counts.forEach(([n, word], i) => { right(x + 6, top + 2 + i, String(n), n ? INK : FAINT); write(x + 7, top + 2 + i, word, DIM); });
    if (on) { write(x + 2, top + 6, cut(coreJob.owner, 6), HOT); right(x + w - 2, top + 6, coreJob.id, HOT); }
  }

  function fan(x, y, turn, ring, blade) {
    fill(x - 4, y - 1, 9, 3, 0, 0);
    RIM.forEach((text, j) => { for (let i = 0; i < 9; i++) if (text[i] !== " ") write(x - 4 + i, y - 2 + j, text[i], ring); });
    for (let j = -1; j < 2; j++) for (let i = -3; i < 4; i++) {
      const a = Math.atan2(j * 2, i), p = wrap(a / 6.2832 * 5 + Math.hypot(i / 2, j) * .3 - turn);
      if (!j && abs(i) < 2) write(x + i, y, "(o)"[i + 1], ring);
      else if (p < .5) write(x + i, y + j, "-\\|/"[(round(a / .7854) + 8) % 4], blade);
      else if (p < .7) put(x + i, y + j, DOT, blade);
    }
  }

  function drawCard(m, c, t) {
    const { x, y } = c, sensors = m.telemetry || {}, held = holds.get(m.name) > t, job = jobs.get(m.job), gib = m.gpu_gib || 8;
    const state = held ? "starting" : m.state, busy = state === "busy", off = state === "offline", end = x + c.w, a = y + 1, foot = y + 8;
    const hot = over("machine", m.name) || over("job", m.job), load = pace(m), turn = spin.get(m.name) || 0;
    const w = clamp(round(c.w * (.5 + gib / 48)), min(33, c.w), c.w), body = hot ? INK : off ? LINE : busy ? DIM : FAINT, part = off ? LINE : busy ? HOT : FAINT;
    const word = busy && sensors.utilization_pct == null ? "running" : busy ? round(load * 100) + "%" + (sensors.temperature_c == null ? "" : ` ${round(sensors.temperature_c)}\u00b0C`) : cut(state, 17);
    const room = c.w - word.length - 1, name = cut(m.name, min(20, room));
    write(x, y, name, hot ? HOT : off ? FAINT : INK); write(x + name.length + 1, y, cut(gpuName(m.gpu), room - name.length - 1), off ? FAINT : DIM);
    right(end, y, word, busy || held ? HOT : state === "free" ? OK : off ? FAINT : DIM);

    if (m.profile === "laptop") {
      const s = x + 4, b = w - 8, bars = b - 6;
      fill(x, a + 3, 4, 1, THIN + H, hot ? INK : busy ? FAINT : LINE);
      box(s, a, b, 5, body); put(s, a + 3, THIN + V + L, body);
      write(s + 3, a + 1, "gpu", body);
      for (let k = 0; k < bars; k++) put(s + 3 + k, a + 2, k < load * bars ? FULL : EMPTY, k < load * bars ? part : body);
      for (let k = 1; k < b - 1; k++) { if (k & 1) put(s + k, a + 4, 7, part); if (k % 3) put(s + k, a + 5, 29, body); }
      write(s - 1, a + 5, "/", body); write(s + b, a + 5, "\\", body); write(s - 2, a + 6, "/" + "_".repeat(b + 2) + "\\", body);
    } else {
      const flat = m.profile === "server", top = a + flat, low = a + 6 - flat;
      box(x + 1, top, w - 1, low - top + 1, body, flat ? 0 : DOT);
      if (flat) {
        for (let j = top + 1; j < low; j++) {
          // Heat drifts along the fins while the card works.
          for (let k = 8; k < w; k++) put(x + k, j, 29, busy && load && wrap(k * .045 - turn * .55 + j * .31) < load * .6 ? HOT : body);
          write(x + 3, j, "::", part);
        }
        for (const k of [7, floor(w / 2) + 3]) { fill(x + k, top, 1, 5, THIN + V, body); put(x + k, top, THIN + H + D, body); put(x + k, low, THIN + H + U, body); }
      } else {
        const fans = w > 43 ? 3 : 2;
        for (let f = 0; f < fans; f++) fan(round(x + 2 + (w - 4) / fans * (f + .5)), a + 3, f & 1 ? -turn : turn, body, part);
        fill(x + w - 9, a, 5, 1, 3, body);
      }
      for (let k = 6; k < w * .55; k++) if (k !== 10) put(x + k, a + 6, 2, body);
      fill(x, a, 1, 7, THICK + V, body); put(x, a + 3, THICK + V + L, body);
    }
    // Work that docks or leaves sweeps the card once.
    const glow = lit.get(m.name), edge = glow ? floor((t - glow.at) / 420 * w) : -1;
    if (edge >= 0) for (let j = a; j < a + 7; j++) for (let k = edge; k < min(w, edge + 5); k++) {
      const cell = j * cols + x + k, g = code[cell] % COUNT;
      if (g) code[cell] = glow.tone * COUNT + g;
    }

    const total = sensors.gpu_total_mib, share = total ? 1 - sensors.free_vram_mib / total : 0, n = clamp(floor(c.w * .28), 8, 14), full = share > .02 ? clamp(round(share * n), 1, n) : 0;
    fill(x, foot, n, 1, EMPTY, off ? LINE : FAINT); fill(x, foot, full, 1, FULL, busy ? USED : FAINT);
    const memory = total ? `${round(share * total / 1024)}/${gib}G` : gib + "G", space = c.w - n - memory.length - 3;
    write(x + n + 1, foot, memory, off ? FAINT : DIM);
    if (busy && job) {
      const tail = jobState(job) === "uploading" ? "uploading" : job.id;
      right(end, foot, tail, DIM); right(end - tail.length - 1, foot, cut(job.owner, space - tail.length - 1), INK);
    } else if (!held) right(end, foot, cut(m.note || "", space), off ? FAINT : DIM);
    hit("machine", m.name, x, y, c.w, 9);
  }

  function drawFlights(t) {
    flights = flights.filter(({ cells, job, tone, at }) => {
      const head = (t - at) / 1000 * SPEED, tail = head - 9;
      for (let k = max(0, ceil(tail)); k <= min(head, cells.length - 1); k++)
        if (cells[k] < 0) { coreUntil = t + 320; coreJob = job; }
        else code[cells[k]] = tone * COUNT + (k > head - 1 ? FULL : THICK + joins(cells, k));
      return tail < cells.length;
    });
  }

  function render(step) {
    if (!place) return;
    const t = performance.now();
    hits = [];
    for (const m of machines) {
      const rate = calm.matches || m.state === "offline" || m.state === "paused" ? 0 : pace(m);
      spin.set(m.name, (spin.get(m.name) || 0) + step * rate * 2.6);
    }
    code.fill(0);
    drawWires(t); drawQueue(t); machines.forEach((m, i) => drawCard(m, place.cards[i], t)); drawFlights(t); drawCore(t);
    if (!machines.length) write(place.wide ? place.core.x + CORE + 5 : 1, place.wide ? rows >> 1 : 13, "no machines yet", FAINT);
    for (let i = 0; i < code.length; i++) if (code[i] !== drawn[i]) {
      const v = drawn[i] = code[i], g = v % COUNT, c = i % cols;
      ctx.drawImage(atlas, g * pw, (v - g) / COUNT * ph, pw, ph, c * pw, (i - c) / cols * ph, pw, ph);
    }
    return !calm.matches;
  }
  function rebuild(force) {
    if (!force && canvas.clientWidth === width) return;
    prepare();
    if (data) update(data);
  }

  const point = next => { hover = next; canvas.style.cursor = next ? "pointer" : ""; if (calm.matches) wake(); };
  const find = event => {
    const area = canvas.getBoundingClientRect(), x = (event.clientX - area.left) * dpr / pw, y = (event.clientY - area.top) * dpr / ph;
    return hits.find(h => x >= h.x && x < h.x + h.w && y >= h.y && y < h.y + h.h) || null;
  };
  on(canvas, "pointermove", event => point(find(event))); on(canvas, "pointerleave", () => point(null));
  on(canvas, "click", event => { const h = find(event); if (h) onPick?.({ type: h.type, id: h.id }); });

  return { update, destroy };
}
