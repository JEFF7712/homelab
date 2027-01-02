// Figures and charts the pages share. Bars, spans and lanes explain a mark in a tooltip beside it. Line charts
// read out in their heading, because one pointer reads several lines at once.
import { dur, el, explained, when } from "/core.js";
import { point } from "/tips.js";
import { arrive, marker, play, rescale, still } from "/motion.js";

const NS = "http://www.w3.org/2000/svg";
const svg = (tag, props, ...kids) => { const node = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(props)) node.setAttribute(k, v); node.append(...kids); return node; };
const clamp = (v, low, high) => Math.max(low, Math.min(high, v));

// A row of figures, each a name or [name, tooltip]. Values update in place.
export function figures(names) {
  const cells = names.map(name => ({ value: el("b"), note: el("small"), name: Array.isArray(name) ? explained(...name) : name }));
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  return {
    node: el("dl", { class: "figures" }, cells.map(c => el("div", null, el("dt", null, c.name), el("dd", null, c.value, c.note)))),
    set(rows) { rows.forEach(([value, note], i) => { put(cells[i].value, String(value)); put(cells[i].note, note || ""); }); },
  };
}

export function choice(label, options, value, pick) {
  const box = el("div", { class: "tabs", role: "group", "aria-label": label }, options.map(([key, text]) => el("button", { type: "button", "aria-pressed": String(key === value), onclick: event => {
    for (const tab of box.children) tab.setAttribute("aria-pressed", String(tab === event.currentTarget)); pick(key);
  } }, text)));
  underline(box);
  return box;
}
export const underline = box => marker(box, () => box.querySelector("[aria-pressed=true]"), tab => Math.round(tab.offsetTop + tab.offsetHeight / 2) + 13);

// One bar per day or hour. name(i) labels a bar, text(i) is what it reads out.
// With each, every bar has its name under it. top fixes the scale.
export function bars({ each = false, top } = {}) {
  const chart = el("div", { class: "hist hours" }), axis = el("div", { class: "axis" + (each ? " each" : "") }), readout = el("span", { class: "dim end" });
  let drawn = "";
  return {
    chart, axis, readout,
    set(values, name, text, rest) {
      const sig = values.join() + rest;
      if (sig === drawn || (drawn && chart.matches(":hover"))) return;
      drawn = sig;
      const peak = top || Math.max(...values, 1e-9);
      // Each bar sets out from the height the chart had at that point before.
      const base = chart.getBoundingClientRect(), was = still() ? [] : [...chart.children].map(bar => Math.max(0, (base.bottom - bar.firstChild.getBoundingClientRect().top) / base.height));
      readout.textContent = rest;
      chart.replaceChildren(...values.map((v, i) => el("div", { tabindex: "0", role: "img", "aria-label": text(i), "data-tip": text(i) }, el("i", { style: { "--v": v / peak, "--c": "var(--line)" } }))));
      if (was.length) [...chart.children].forEach((bar, i, all) => { const old = was[Math.round(i * (was.length - 1) / Math.max(1, all.length - 1))]; if (Math.abs(old - values[i] / peak) > .01) play(bar.firstChild, { transform: [old, values[i] / peak].map(v => `translateY(min(${100 * (1 - v)}%,100% - 2px))`) }, "settle"); });
      else arrive(chart);
      axis.replaceChildren(...(each ? values.map((_, i) => i) : [0, .33, .66, 1].map(f => Math.round(f * (values.length - 1)))).map(i => el("span", null, name(i))));
    },
  };
}
export const bucketName = report => i => {
  const at = new Date((report.first + i * report.bucket_seconds) * 1000);
  return report.hours === 24 ? at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }) : at.toLocaleDateString([], { month: "short", day: "numeric" });
};

// Axis ends in as few characters as the span allows.
const tick = (at, span) => new Date(at * 1000).toLocaleString([], span < 900 ? { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false } : span < 43200 ? { hour: "2-digit", minute: "2-digit", hour12: false } : span < 172800 ? { weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false } : { month: "short", day: "numeric" });

/* Line charts over one shared axis. specs: {label, read(point), show(value), top(peak)}.
   A hole in the readings stays a hole in the line. */
export function lines(specs, { cls = "", x = point => point.time, name = when, ends = tick } = {}) {
  let data = null, held = null;
  const plots = specs.map(spec => {
    const line = svg("path", { class: "ln" }), area = svg("path", { class: "ar" });
    const value = el("span", { class: "end" }), high = el("span", { class: "high" }), none = el("span", { class: "none" }, "no readings"), cursor = el("i", { class: "cur", hidden: true });
    const box = el("div", { class: "plot", tabindex: "0", role: "img" }, svg("svg", { viewBox: "0 0 1000 100", preserveAspectRatio: "none", "aria-hidden": "true" }, area, line), high, none, cursor);
    const from = el("span"), to = el("span");
    return { ...spec, line, area, value, high, none, cursor, box, from, to, node: el("figure", null, el("div", { class: "head" }, el("figcaption", { class: "dim" }, spec.label), value), box, el("div", { class: "axis" }, from, to)) };
  });
  const place = point => clamp((x(point) - data.start) / Math.max(1e-9, data.end - data.start), 0, 1);

  function read() {
    const point = held == null ? null : data?.points[held];
    for (const p of plots) {
      const v = point ? p.read(point) : p.last;
      p.cursor.hidden = !point;
      if (point) p.cursor.style.left = 100 * place(point) + "%";
      const text = v == null ? "no reading" : p.show(v) + (point ? ", " + name(x(point)) : "");
      if (p.value.textContent !== text) p.value.textContent = text;
    }
  }
  function aim(event) {
    if (!data?.points.length) return;
    const box = event.currentTarget.getBoundingClientRect(), at = data.start + (event.clientX - box.left) / box.width * (data.end - data.start);
    held = data.points.reduce((best, point, i) => Math.abs(x(point) - at) < Math.abs(x(data.points[best]) - at) ? i : best, 0);
    read();
  }
  const leave = () => { held = null; read(); };
  for (const { box } of plots) {
    box.addEventListener("pointermove", aim); box.addEventListener("pointerdown", aim); box.addEventListener("pointerleave", leave); box.addEventListener("blur", leave);
    box.addEventListener("keydown", event => {
      const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!step || !data?.points.length) return;
      event.preventDefault(); held = clamp((held ?? data.points.length) + step, 0, data.points.length - 1); read();
    });
  }
  return {
    node: el("div", { class: "plots " + cls }, plots.map(p => p.node)),
    // {start, end, step, points}: points further apart than two steps are not joined.
    set(next) {
      const before = held == null ? null : x(data.points[held]), old = data;
      data = next;
      // Another period with the same end: the axis stretches or shrinks around it.
      const near = old?.step && data.step && Math.abs(old.end - data.end) < .1 * Math.min(old.end - old.start, data.end - data.start) && rescale(old, data);
      if (before != null) { held = data.points.findIndex(point => x(point) >= before); if (held < 0) held = null; }
      for (const p of plots) {
        const known = data.points.filter(point => p.read(point) != null), values = known.map(p.read), peak = Math.max(...values, 0), top = p.top?.(peak) || peak || 1;
        let line = "", area = "", last = null, start = 0;
        const close = () => { if (last) area += ` L${last.at} 100 L${start} 100 Z`; };
        for (const point of known) {
          const at = +(1000 * place(point)).toFixed(1), y = +(100 - 97 * clamp(p.read(point) / top, 0, 1)).toFixed(1);
          const joined = last && (!data.step || x(point) - last.x <= data.step * 2);
          if (!joined) { close(); start = at; }
          line += `${joined ? " L" : " M"}${at} ${y}${joined ? "" : " h.1"}`; area += `${joined ? " L" : " M"}${at} ${y}`;
          last = { at, x: x(point) };
        }
        close();
        if (near && known.length && p.last != null) {
          const art = p.line.parentNode, tall = top / p.top1, ghosts = near.next[0] < 1 ? [p.area, p.line].map(path => art.appendChild(path.cloneNode())) : [];
          const on = ([s, o], k) => `translate(${1000 * o}px,${100 - 100 * k}px) scale(${s},${k})`, rest = "translate(0px,0px) scale(1,1)";
          art.style.overflow = "hidden";
          for (const path of ghosts) play(path, { transform: [rest, on(near.old, 1 / tall)], opacity: [1, 0] }, "settle").onfinish = () => path.remove();
          for (const path of [p.area, p.line]) play(path, { transform: [on(near.next, tall), rest] }, "settle").onfinish = () => { art.style.overflow = ""; };
        } else if (known.length && !old) arrive(p.line.parentNode);
        p.top1 = top;
        p.line.setAttribute("d", line); p.area.setAttribute("d", area);
        p.last = values.at(-1) ?? null; p.none.hidden = known.length > 0; p.high.hidden = !known.length; p.high.textContent = p.show(top);
        p.from.textContent = known.length ? ends(data.start, data.end - data.start) : ""; p.to.textContent = known.length ? ends(data.end, data.end - data.start) : "";
        p.box.setAttribute("aria-label", known.length ? `${p.label}: latest ${p.show(p.last)}, highest ${p.show(peak)}` : p.label + ": no readings");
      }
      read();
    },
  };
}

const GIB = 1024;
export const sensors = gib => lines([
  { label: "Load", read: p => p.utilization_pct, show: v => Math.round(v) + "%", top: () => 100 },
  { label: "VRAM", read: p => p.used_vram_mib == null ? null : p.used_vram_mib / GIB, show: v => +v.toFixed(1) + " GB", top: peak => Math.max(gib || 0, peak) },
  { label: "Temperature", read: p => p.temperature_c, show: v => Math.round(v) + " °C", top: () => 100 },
  { label: "Power", read: p => p.power_w, show: v => Math.round(v) + " W", top: peak => Math.ceil(peak / 50) * 50 || 50 },
]);
export const hasReadings = report => report.points.some(p => [p.utilization_pct, p.used_vram_mib, p.temperature_c, p.power_w].some(v => v != null));

const KINDS = { queued: "#2e2e2d", starting: "var(--dim)", running: "var(--accent)", uploading: "var(--ink)" };
// What happened when, as one bar. spans: {kind, from, to, text}.
export function timeline() {
  const bar = el("div", { class: "spans" }), keys = el("span", { class: "row" }), from = el("span"), to = el("span");
  let drawn = "";
  return {
    node: el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Timeline"), keys), bar, el("div", { class: "axis" }, from, to)),
    set(spans, live) {
      const list = spans.filter(s => s.to > s.from), sig = list.map(s => s.kind).join();
      if (!list.length) return;
      if (sig !== drawn) {
        drawn = sig;
        bar.replaceChildren(...list.map(s => el("i", { tabindex: "0", role: "img", style: { background: KINDS[s.kind] } })));
        keys.replaceChildren(...Object.keys(KINDS).filter(kind => list.some(s => s.kind === kind)).map(kind => el("span", { class: "key", style: { "--c": KINDS[kind] } }, kind)));
      }
      list.forEach((s, i) => { bar.children[i].style.flexGrow = s.to - s.from; bar.children[i].setAttribute("aria-label", s.text); if (bar.children[i].dataset.tip !== s.text) bar.children[i].dataset.tip = s.text; });
      from.textContent = when(list[0].from); to.textContent = live ? "now" : when(list.at(-1).to);
    },
  };
}

const STROKES = [["var(--accent)", ""], ["var(--ink)", ""], ["var(--dim)", "7 4"], ["var(--ink)", "1.5 4"]];
/* Several runs on one plot, told apart by color and dash. The legend names each
   and reads out its value under the pointer, or its last. */
export function overlay({ name, show }) {
  const legend = el("div", { class: "row runs" }), art = svg("svg", { viewBox: "0 0 1000 100", preserveAspectRatio: "none", "aria-hidden": "true" });
  const high = el("span", { class: "high" }), cursor = el("i", { class: "cur", hidden: true }), from = el("span"), at = el("span", { role: "status" }), to = el("span");
  const box = el("div", { class: "plot tall", tabindex: "0", role: "img", "aria-label": "Loss by step" }, art, high, cursor);
  let series = [], scaled = null, low = 0, span = 1, held = null, entries = [];
  const nearest = (points, x) => points.reduce((best, p) => Math.abs(p.x - x) < Math.abs(best.x - x) ? p : best, points[0]);
  function read() {
    cursor.hidden = held == null; if (held != null) cursor.style.left = 100 * (held - low) / span + "%";
    at.textContent = held == null ? "" : name(held);
    series.forEach((s, i) => { const p = held == null ? s.points.at(-1) : s.points.length && held <= s.points.at(-1).x ? nearest(s.points, held) : null; entries[i].textContent = p ? show(p.y) : s.points.length ? "ended" : "no loss logged"; });
  }
  const aim = event => { const r = box.getBoundingClientRect(); held = low + clamp((event.clientX - r.left) / r.width, 0, 1) * span; read(); }, leave = () => { held = null; read(); };
  box.addEventListener("pointermove", aim); box.addEventListener("pointerdown", aim); box.addEventListener("pointerleave", leave); box.addEventListener("blur", leave);
  box.addEventListener("keydown", event => { const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key]; if (step) { event.preventDefault(); held = clamp((held ?? low + span) + step * span / 50, low, low + span); read(); } });
  return {
    legend, node: el("div", null, box, el("div", { class: "axis" }, from, at, to)),
    set(next, log) {
      if (next.map(s => s.id).join() !== series.map(s => s.id).join()) {
        entries = next.map(() => el("span", { class: "dim" }));
        legend.replaceChildren(...next.map((s, i) => el("span", { class: "run-key" }, svg("svg", { width: 22, height: 8, "aria-hidden": "true" }, svg("path", { d: "M0 4H22", style: `stroke:${STROKES[i][0]}`, "stroke-dasharray": STROKES[i][1] })), el("a", { href: "#/jobs/" + s.id }, s.id), entries[i])));
      }
      series = next;
      const all = series.flatMap(s => s.points), floor = Math.min(...all.filter(p => p.y > 0).map(p => p.y)), scale = y => log ? Math.log10(Math.max(y, floor)) : y;
      if (!all.length) return read();
      low = Math.min(...all.map(p => p.x)); span = Math.max(...all.map(p => p.x)) - low || 1;
      const peak = Math.max(...all.map(p => p.y)), top = scale(peak), base = log && Number.isFinite(floor) ? scale(floor) : 0;
      // Switching the scale bends each line into its new shape, where the browser can.
      const was = scaled != null && scaled !== log ? [...art.children].reverse().map(path => path.getAttribute("d")) : []; scaled = log;
      art.replaceChildren(...series.map((s, i) => svg("path", { class: "ln", style: `stroke:${STROKES[i][0]}`, "stroke-dasharray": STROKES[i][1],
        d: s.points.map((p, n) => `${n ? "L" : "M"}${(1000 * (p.x - low) / span).toFixed(1)} ${(99 - 97 * (scale(p.y) - base) / (top - base || 1)).toFixed(2)}`).join(" ") })).reverse());
      if (CSS.supports("d", "path('M0 0')")) [...art.children].reverse().forEach((path, i) => { if (was[i]) play(path, { d: [was[i], path.getAttribute("d")].map(d => `path("${d}")`) }, "settle"); });
      high.textContent = show(peak) + (log ? `, down to ${show(floor)}` : ""); from.textContent = name(low); to.textContent = name(low + span);
      read();
    },
  };
}

const HOLD = { running: "var(--accent)", yours: "var(--ink)", others: "#4b4b49", reserved: "" };
const clockTime = at => new Date(at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
// Arrow keys move through the marks inside one focused lane. items: {text, job}, one per mark.
function walk(marks, items, label, say) {
  let at = null;
  return el("div", { class: "lane", tabindex: items.length ? "0" : null, role: "img", "aria-label": label, onblur: () => { marks[at]?.classList.remove("at"); at = null; say(null); },
    onkeydown: event => {
      const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (event.key === "Enter" && items[at]?.job) location.hash = "#/jobs/" + items[at].job;
      if (!step || !items.length) return;
      event.preventDefault(); marks[at]?.classList.remove("at");
      at = clamp((at ?? (step < 0 ? items.length : -1)) + step, 0, items.length - 1); marks[at].classList.add("at"); say(items[at], marks[at]);
    } }, el("div", { class: "strip" }, marks));
}
// One lane per card: who held it, when, and what is booked. Runs: {machine, person, job, start, end, outcome}.
export function lanes(me) {
  const box = el("div", { class: "lanes" }), readout = el("span", { class: "sr", role: "status" }), axis = el("div", { class: "axis" });
  const keys = el("span", { class: "row keys" }, Object.keys(HOLD).map(kind => el("span", { class: "key " + kind, style: HOLD[kind] ? { "--c": HOLD[kind] } : {} }, kind)));
  let drawn = "", range = null, strips = new Map();
  // What the arrow keys reach is also announced.
  const say = (run, mark) => { readout.textContent = run ? run.text : ""; point(mark); };
  function lane(card, runs, place, first, end) {
    const bars = runs.map(run => {
      const a = Math.max(run.start, first), b = Math.min(run.end, end), kind = run.outcome === "reserved" ? "reserved" : run.outcome === "running" ? "running" : run.person === me ? "yours" : "others";
      return el(run.job ? "a" : "i", { class: [kind, run.outcome === "interrupted" && "cut"].filter(Boolean).join(" "), href: run.job ? "#/jobs/" + run.job : null, tabindex: run.job ? "-1" : null, "aria-hidden": "true",
        style: { ...(kind === "running" ? { right: 100 - place(b) + "%" } : { left: place(a) + "%" }), width: Math.max(0, place(b) - place(a)) + "%", "--c": HOLD[kind] }, "data-tip": run.text });
    });
    const track = walk(bars, runs, `${card.name}: ${runs.length ? runs.length + " jobs or reservations, arrow keys read them" : "not used"}`, say);
    return [card.present ? el("a", { href: "#/machines/" + card.name, class: "clip" }, card.name) : el("span", { class: "dim clip", "data-tip": card.name + " is no longer in the pool." }, card.name, el("small", null, " left the pool")), track];
  }
  return {
    node: box, axis, readout, keys,
    set(report, reservations, text) {
      const ahead = reservations.filter(r => r.starts < report.end + (report.end - report.start) / 4 && r.ends > report.start);
      const first = report.start, end = ahead.some(r => r.ends > report.end) ? report.end + (report.end - report.start) / 4 : report.end;
      const sig = [Math.floor(report.end / 30), first < end, report.runs.length, ahead.map(r => r.id)].join();
      if (sig === drawn || (drawn && (box.matches(":hover") || box.contains(document.activeElement)))) return;
      drawn = sig;
      const place = at => 100 * (at - first) / (end - first), booked = ahead.map(r => ({ machine: r.machine, person: r.member, job: null, start: r.starts, end: r.ends, outcome: "reserved" }));
      const runs = [...report.runs, ...booked].map(run => ({ ...run, text: text(run) }));
      const near = range && rescale(range, { start: first, end }), old = strips, on = ([s, o]) => `translateX(${100 * o}%) scaleX(${s})`;
      range = { start: first, end }; strips = new Map();
      box.replaceChildren(...report.machines.flatMap(card => {
        const made = lane(card, runs.filter(r => r.machine === card.name), place, first, end), track = made[1], ghost = near?.next[0] < 1 && old.get(card.name);
        strips.set(card.name, track.firstChild);
        if (ghost) { ghost.inert = true; ghost.classList.add("zoom"); track.append(ghost); }
        return made;
      }));
      if (near) for (const [name, strip] of strips) {
        strip.classList.add("zoom");
        play(strip, { transform: [on(near.next), "none"] }, "settle").onfinish = () => strip.classList.remove("zoom");
        const ghost = strip.nextSibling;
        if (ghost) play(ghost, { transform: ["none", on(near.old)], opacity: [1, 0] }, "settle").onfinish = () => ghost.remove();
      } else if (!old.size) arrive(box);
      box.style.setProperty("--now", end > report.end ? (place(report.end) / 100).toFixed(4) : 1);
      const long = end - first > 2 * 86400, mark = at => long ? new Date(at * 1000).toLocaleDateString([], { weekday: "short", day: "numeric" }) : clockTime(at);
      if (box.children[1]) axis.style.setProperty("--names", box.children[1].offsetLeft - box.offsetLeft - 24 + "px");
      axis.replaceChildren(...(end > report.end ? [0, .25, .5, .75, 1] : [0, .25, .5, .75]).map(f => el("span", null, mark(first + f * (end - first)))), ...(end > report.end ? [] : [el("span", null, "now")]));
    },
  };
}

const GROUND = { online: "online", paused: "paused or reserved", offline: "offline" };
/* One card's last seven days, a lane per day: when it was reachable, and the runs on top.
   activity: {state, start, end}. runs: {person, job, start, end, outcome}. */
export function week(me) {
  const box = el("div", { class: "lanes week" }), readout = el("span", { class: "sr", role: "status" }), axis = el("div", { class: "axis" }, ["00:00", "06:00", "12:00", "18:00", "24:00"].map(t => el("span", null, t)));
  const shades = { ...HOLD, online: "#1c1c1b" }, kinds = ["running", "yours", "others", "online", "paused", "offline"];
  const keys = el("span", { class: "row keys" }, kinds.map(kind => el("span", { class: "key " + kind, style: shades[kind] ? { "--c": shades[kind] } : {} }, kind)));
  const say = (item, mark) => { readout.textContent = item ? item.text : ""; point(mark); };
  let drawn = "";
  return {
    node: box, axis, readout, keys,
    set(activity, runs, end, text) {
      const sig = [Math.floor(end / 300), runs.length, runs.at(-1)?.outcome].join();
      if (sig === drawn || (drawn && (box.matches(":hover") || box.contains(document.activeElement)))) return;
      const ground = [];
      for (const span of activity) {
        const kind = span.state === "paused" || span.state === "offline" ? span.state : "online", last = ground.at(-1);
        if (last?.kind === kind && last.end === span.start) last.end = span.end; else ground.push({ kind, start: span.start, end: span.end });
      }
      const first = !drawn; drawn = sig;
      box.replaceChildren(...[6, 5, 4, 3, 2, 1, 0].flatMap(back => {
        const day = new Date(end * 1000); day.setHours(0, 0, 0, 0); day.setDate(day.getDate() - back);
        // Midnight to midnight, which is not 24 hours when the clocks change.
        const from = day / 1000, to = new Date(day).setDate(day.getDate() + 1) / 1000, name = day.toLocaleDateString([], { weekday: "short", day: "numeric" });
        const inside = list => list.filter(x => x.start < to && x.end > from).map(x => ({ ...x, a: Math.max(x.start, from), b: Math.min(x.end, to) }));
        const items = [...inside(ground).map(g => ({ ...g, text: `${GROUND[g.kind]}, ${clockTime(g.a)} to ${g.b === to ? "24:00" : clockTime(g.b)}, ${dur(g.b - g.a)}` })),
          ...inside(runs).map(r => ({ ...r, kind: r.outcome === "running" ? "running" : r.person === me ? "yours" : "others", text: text(r) }))];
        const marks = items.map(x => el(x.job ? "a" : "i", { class: [x.kind, x.kind in GROUND && "ground", x.outcome === "interrupted" && "cut"].filter(Boolean).join(" "), href: x.job ? "#/jobs/" + x.job : null, tabindex: x.job ? "-1" : null, "aria-hidden": "true", "data-tip": x.text,
          style: { left: 100 * (x.a - from) / (to - from) + "%", width: 100 * (x.b - x.a) / (to - from) + "%", ...(shades[x.kind] && { "--c": shades[x.kind] }) } }));
        const held = items.filter(x => !(x.kind in GROUND)), track = walk(marks, items, `${name}: ${held.length} runs, ${dur(held.reduce((n, x) => n + x.b - x.a, 0))} in use`, say);
        if (!back) track.style.setProperty("--now", (end - from) / (to - from));
        return [el("span", { class: back ? "dim" : "" }, back ? name : "today"), el("span", { class: "dim sum" }, held.length ? dur(held.reduce((n, x) => n + x.b - x.a, 0)) : ""), track];
      }));
      if (first) arrive(box);
      const lane = box.children[2];
      axis.style.setProperty("--names", lane.offsetLeft - box.offsetLeft - 24 + "px");
      axis.style.setProperty("--sums", box.offsetLeft + box.offsetWidth - lane.offsetLeft - lane.offsetWidth + "px");
    },
  };
}
