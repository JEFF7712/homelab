// Figures and charts the pages share. Every chart reads out the value under the pointer, a finger or the arrow keys.
import { el, when } from "/core.js";

const NS = "http://www.w3.org/2000/svg";
const svg = (tag, props, ...kids) => { const node = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(props)) node.setAttribute(k, v); node.append(...kids); return node; };
const clamp = (v, low, high) => Math.max(low, Math.min(high, v));

// A row of figures: {label, value, note}. Values update in place.
export function figures(names) {
  const cells = names.map(name => ({ value: el("b"), note: el("small"), name }));
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  return {
    node: el("dl", { class: "figures" }, cells.map(c => el("div", null, el("dt", null, c.name), el("dd", null, c.value, c.note)))),
    set(rows) { rows.forEach(([value, note], i) => { put(cells[i].value, String(value)); put(cells[i].note, note || ""); cells[i].note.title = note || ""; }); },
  };
}

export function choice(label, options, value, pick) {
  const box = el("div", { class: "tabs", role: "group", "aria-label": label }, options.map(([key, text]) => el("button", { type: "button", "aria-pressed": String(key === value), onclick: event => {
    for (const tab of box.children) tab.setAttribute("aria-pressed", String(tab === event.currentTarget)); pick(key);
  } }, text)));
  return box;
}

// One bar per day or hour. name(i) labels a bar, text(i) is what it reads out.
export function bars() {
  const chart = el("div", { class: "hist hours" }), axis = el("div", { class: "axis" }), readout = el("span", { class: "dim end", role: "status" });
  let drawn = "";
  return {
    chart, axis, readout,
    set(values, name, text, rest) {
      const sig = values.join() + rest;
      if (sig === drawn || (drawn && chart.matches(":hover"))) return;
      drawn = sig;
      const peak = Math.max(...values, 1e-9);
      readout.textContent = rest;
      chart.replaceChildren(...values.map((v, i) => {
        const show = () => { readout.textContent = text(i); };
        return el("div", { tabindex: "0", role: "img", "aria-label": text(i), onmouseenter: show, onfocus: show, onmouseleave: () => { readout.textContent = rest; } }, el("i", { style: { height: 100 * v / peak + "%", "--c": "var(--line)" } }));
      }));
      axis.replaceChildren(...[0, .33, .66, 1].map(f => el("span", null, name(Math.round(f * (values.length - 1))))));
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
      const before = held == null ? null : x(data.points[held]);
      data = next;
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
  const bar = el("div", { class: "spans" }), keys = el("span", { class: "row" }), readout = el("span", { class: "dim end", role: "status" }), from = el("span"), to = el("span");
  let drawn = "";
  return {
    node: el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Timeline"), keys, readout), bar, el("div", { class: "axis" }, from, to)),
    set(spans, live) {
      const list = spans.filter(s => s.to > s.from), sig = list.map(s => s.kind + s.text).join();
      if (!list.length) return;
      if (sig !== drawn) {
        drawn = sig;
        bar.replaceChildren(...list.map(s => { const show = () => { readout.textContent = s.text; }; return el("i", { tabindex: "0", role: "img", onmouseenter: show, onfocus: show, onclick: show, onmouseleave: () => { readout.textContent = ""; }, style: { background: KINDS[s.kind] } }); }));
        keys.replaceChildren(...Object.keys(KINDS).filter(kind => list.some(s => s.kind === kind)).map(kind => el("span", { class: "key", style: { "--c": KINDS[kind] } }, kind)));
      }
      list.forEach((s, i) => { bar.children[i].style.flexGrow = s.to - s.from; bar.children[i].setAttribute("aria-label", s.text); });
      from.textContent = when(list[0].from); to.textContent = live ? "now" : when(list.at(-1).to);
    },
  };
}
