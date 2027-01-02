// Session, API client, DOM helpers. Server text only ever reaches the page as text nodes.
import { arrive, level, retell, rows as track } from "/motion.js";
import { STATES } from "/tips.js";

export const STORE = "gpu-pool-key";
export const $ = id => document.getElementById(id);
export const state = { key: localStorage.getItem(STORE) || "", data: null, prev: null, at: 0, error: "" };

const listeners = new Set();
export function subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); }
const emit = () => listeners.forEach(fn => fn(state));

export function setKey(key) {
  state.key = key; state.data = state.prev = null; state.error = "";
  serial++; pending = 0;
  if (key) localStorage.setItem(STORE, key); else localStorage.removeItem(STORE);
}

export async function api(method, path, body, signal) {
  const response = await fetch("/api/" + path, {
    method, signal,
    headers: { ...(state.key && { Authorization: "Bearer " + state.key }), ...(body !== undefined && { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const value = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(value.error || "The hub answered " + response.status), { status: response.status });
  return value;
}

let serial = 0, pending = 0;
// A poll waits for the request before it, so a slow hub still gets to answer.
export const poll = () => pending ? null : refresh();
export async function refresh() {
  if (!state.key) return;
  const mine = pending = ++serial;
  try {
    const data = await api("GET", "status", undefined, AbortSignal.timeout(20000));
    if (mine !== serial) return;
    state.prev = state.data; state.data = data; state.at = Date.now(); state.error = "";
  } catch (error) {
    if (mine !== serial) return;
    state.error = error.status === 401 ? "unauthorized" : error.status ? error.message : error.name === "TimeoutError" ? "The hub took too long to answer." : "The hub can’t be reached.";
  } finally { if (pending === mine) pending = 0; }
  emit();
}

export function el(tag, props, ...kids) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name === "class") node.className = value;
    else if (name === "style") for (const [k, v] of Object.entries(value)) node.style.setProperty(k, v);
    else if (name in node && typeof value !== "string") node[name] = value;
    else node.setAttribute(name, value === true ? "" : value);
  }
  node.append(...kids.flat().filter(kid => kid != null && kid !== false));
  return node;
}

export function say(text, kind = "") {
  $("said").className = kind; $("said").textContent = text;
  if (text) arrive($("said"), 8);
  clearTimeout(say.timer);
  say.timer = setTimeout(() => { $("said").classList.add("gone"); say.timer = setTimeout(() => { $("said").textContent = ""; }, 200); }, kind === "bad" ? 12000 : 6000);
}

// A button that runs an async action once at a time and reports failure.
export function button(label, run, cls = "") {
  const node = el("button", { type: "button", class: cls }, label);
  node.addEventListener("click", async () => {
    const held = document.activeElement === node;
    node.disabled = true;
    try { await run(node); } catch (error) { say(error.message, "bad"); } finally { node.disabled = false; if (held && document.activeElement === document.body) node.focus({ preventScroll: true }); }
  });
  return node;
}

export function ask(text, verb, no = "Keep it") {
  const box = $("ask");
  $("ask-text").textContent = text; $("ask-yes").textContent = verb; $("ask-no").textContent = no;
  return new Promise(resolve => {
    let answer = false;
    $("ask-yes").onclick = () => { answer = true; box.close(); };
    $("ask-no").onclick = () => box.close();
    box.onclose = () => resolve(answer);
    box.showModal();
  });
}

/* Keyed table. cols: ["name", {h:"size", cls:"num"}]. rows: {key, cells}.
   Phones show each row as a record; bare columns go without a label there and
   cls "tiles" or "long" picks another arrangement.
   A cell is text, {text, tip} for text with a tooltip, or {sig, make}: make() builds a node and runs again only when
   sig changes, so focus and hover survive live updates. A column with a sort
   key gets a header button that reports it to onsort. */
export function table(cols, { empty = "Nothing here yet.", label = "", cls = "", onsort } = {}) {
  const spec = cols.map(col => typeof col === "string" ? { h: col } : col);
  const body = el("tbody", { role: "rowgroup" });
  const grid = el("table", { role: "table" }, el("thead", { role: "rowgroup" }, el("tr", { role: "row" }, spec.map(c => el("th", { class: c.cls, scope: "col", role: "columnheader", "data-sort": c.sort }, c.sort ? el("button", { type: "button", "data-tip": c.tip, onclick: () => onsort(c.sort) }, c.h) : c.tip ? explained(c.h, c.tip) : c.h)))), body);
  const box = el("div", { class: "tbl " + cls, tabindex: "0", role: "region", "aria-label": label || spec[0].h }, grid);
  const none = el("p", { class: "void", hidden: true }, empty);
  const known = new Map(), remember = track(body);
  let born = 0;
  return {
    node: el("div", null, box, none),
    sorted(key, order = "descending") { for (const th of grid.querySelectorAll("th[data-sort]")) th.setAttribute("aria-sort", th.dataset.sort === key ? order : "none"); },
    render(rows, message) {
      box.hidden = !rows.length; none.hidden = rows.length > 0;
      if (message) none.textContent = message;
      const live = new Set(rows.map(row => row.key));
      // The order can still settle while a page loads, which is not news.
      if (!known.size) born = performance.now();
      const glide = performance.now() - born > 1000 && (known.size !== rows.length || rows.some((row, i) => body.children[i] !== known.get(row.key)?.node)) ? remember() : null;
      for (const [key, row] of known) if (!live.has(key)) { row.node.remove(); known.delete(key); }
      rows.forEach((row, index) => {
        let old = known.get(row.key);
        if (!old) {
          const cells = spec.map((c, i) => el("td", { class: c.cls, role: "cell", "data-h": !c.bare && (i || c.cls === "num") && c.h || null }));
          old = { node: el("tr", { role: "row" }, cells), cells, sigs: [] };
          known.set(row.key, old);
        }
        row.cells.forEach((cell, i) => {
          if (cell?.text != null && !cell.tip) cell = cell.text;
          if (cell?.tip) {
            // The node stays, so a tooltip on it survives the next update.
            const held = old.sigs[i] === "tip" ? old.cells[i].firstChild : el("span");
            if (held.textContent !== cell.text) held.textContent = cell.text;
            if (held.dataset.tip !== cell.tip) held.dataset.tip = cell.tip;
            if (old.sigs[i] !== "tip") { old.sigs[i] = "tip"; old.cells[i].replaceChildren(held); }
            return;
          }
          const rich = cell !== null && typeof cell === "object";
          const sig = rich ? cell.sig : String(cell ?? "");
          if (old.sigs[i] === sig) return;
          const first = old.sigs[i] === undefined, was = first ? "" : level(old.cells[i]);
          old.sigs[i] = sig;
          old.cells[i].replaceChildren(rich ? cell.make() : sig);
          if (!first && rich) retell(old.cells[i], was);
        });
        if (row.cls != null && old.node.className !== row.cls) old.node.className = row.cls;
        if (body.children[index] !== old.node) body.insertBefore(old.node, body.children[index] || null);
      });
      glide?.();
    },
  };
}

export const field = (label, control, cls = "", tip) => el("label", { class: cls }, el("span", { "data-tip": tip }, label), control);
// A term with a tooltip, reachable with the keyboard.
export const explained = (text, tip, cls) => el("span", { class: cls, "data-tip": tip, tabindex: tip && "0" }, text);
export const stateCell = value => ({ sig: "s:" + value, make: () => stateTag(value) });
export const stateTag = value => explained(value, STATES[value], "st " + value.split(" ")[0]);
/* A list of facts that only touches what changed, so focus and tooltips stay.
   rows: [name, value, tip for the name, tip for the value]. A value is text or {href, text}. */
export function factList(list) {
  const known = new Map();
  return rows => {
    const live = rows.filter(([, value]) => value);
    for (const [name, row] of known) if (!live.some(([other]) => other === name)) { row.name.remove(); row.value.remove(); known.delete(name); }
    live.forEach(([name, value, tip, more], i) => {
      let row = known.get(name);
      if (!row) known.set(name, row = { name: el("dt", null, tip ? explained(name, tip) : name), value: el("dd"), sig: "" });
      const sig = JSON.stringify([value.href, value.href ? value.text : "", Boolean(more)]);
      if (row.sig !== sig) { row.sig = sig; row.value.replaceChildren(value.href ? el("a", { href: value.href }, value.text) : el("span")); }
      const node = row.value.firstChild;
      if (!value.href && node.textContent !== value) node.textContent = value;
      if (more && node.dataset.tip !== more) node.dataset.tip = more;
      if (list.children[2 * i] !== row.name) list.insertBefore(row.name, list.children[2 * i] || null);
      if (list.children[2 * i + 1] !== row.value) list.insertBefore(row.value, list.children[2 * i + 1] || null);
    });
  };
}
// A state outside a table. It is only drawn again, and lit, when it changes.
export function showState(box, value) { const old = box.textContent; if (old === value) return; box.replaceChildren(stateTag(value)); if (old) retell(box); }
export function meter(value, color = "--ink") {
  return el("div", { class: "meter", "aria-hidden": "true" }, el("i", { style: { "--v": Math.max(0, Math.min(1, value || 0)), "--c": `var(${color})` } }));
}

export const gauge = (value, text, color) => el("span", { class: "gauge" }, meter(value, color), el("span", null, text));
export function trend(values) {
  const top = Math.max(...values, 1e-9);
  return el("span", { class: "trend", "aria-hidden": "true" }, values.map(v => el("i", { style: { height: v ? Math.max(8, 100 * v / top) + "%" : "1px" } })));
}
// Work is measured speed times time, so it arrives in PFLOP.
export function flops(pflop) {
  if (!pflop) return "";
  const [n, unit] = pflop >= 1e6 ? [pflop / 1e6, "ZFLOP"] : pflop >= 1e3 ? [pflop / 1e3, "EFLOP"] : pflop >= 1 ? [pflop, "PFLOP"] : [pflop * 1e3, "TFLOP"];
  return n.toFixed(n < 10 ? 2 : n < 100 ? 1 : 0) + " " + unit;
}
export const round = (n, digits = 1) => n.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits });

export const jobState = job => job.delivery === "uploading" ? "uploading" : job.state;
export const now = () => Date.now() / 1000;
export function dur(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return s + "s";
  if (s < 3600) return Math.floor(s / 60) + "m " + String(s % 60).padStart(2, "0") + "s";
  if (s < 172800) return Math.floor(s / 3600) + "h " + String(Math.floor(s % 3600 / 60)).padStart(2, "0") + "m";
  return Math.round(s / 86400) + "d";
}
// For estimates, which don't deserve seconds.
export const about = s => s < 20 ? "any moment" : s < 90 ? "about a minute" : s < 5400 ? `about ${Math.round(s / 60)} min` : `about ${Math.round(s / 3600)} h`;
export const ago = at => at ? dur(now() - at) + " ago" : "never";
export const when = at => new Date(at * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
export const exact = at => at ? new Date(at * 1000).toLocaleString([], { weekday: "short", year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false, timeZoneName: "short" }) : "";
// How long ago, with the exact time in a tooltip.
export const moment = (at, before = "") => ({ text: before + ago(at), tip: exact(at) });
export const credits = n => n > 0 && n < .1 ? "<0.1" : round(n, Math.abs(n) >= 1000 ? 0 : 1);
export function bytes(n) {
  const units = ["B", "KiB", "MiB", "GiB"];
  let i = 0;
  while (n >= 1024 && i < 3) { n /= 1024; i++; }
  return (i ? n.toFixed(1) : n) + " " + units[i];
}
/* The hub's forecast for the queue, asked again when the queue changes. entries
   maps a job to {place, fits, waits_for, starts_in}. */
export function watchQueue(draw) {
  let ids = "", asked = 0, dead = false;
  const watch = {
    entries: new Map(),
    update(data) {
      const now = data.jobs.filter(job => job.state === "queued").map(job => job.id).sort().join();
      if (!now || (now === ids && Date.now() - asked < 15000)) { if (!now) { ids = ""; watch.entries.clear(); } return; }
      ids = now; asked = Date.now();
      api("GET", "queue").then(list => { if (!dead) { watch.entries = new Map(list.map(item => [item.job, item])); draw(); } }, () => {});
    },
    destroy() { dead = true; },
  };
  return watch;
}
export const starts = entry => entry?.starts_in == null ? entry ? "unknown" : "" : about(entry.starts_in);
export const blocker = entry => !entry ? "" : { job: "another job has to finish first", machine: "no machine online fits it", turn: "starting next", card: entry.fits === 1 ? "one machine fits, and it’s taken" : `${entry.fits} machines fit, all taken` }[entry.waits_for] || "";

/* What a card looks like on the surface. Lit means a pool job is on it, so VRAM
   other programs hold stays dark. The amount is the reading when the lender
   shares it, otherwise what the job reserved. */
export function shape(m, jobs) {
  const t = m.telemetry || {}, job = jobs.find(j => j.id === m.job);
  const fill = m.state !== "busy" ? 0 : t.gpu_total_mib && t.free_vram_mib != null ? 1 - t.free_vram_mib / t.gpu_total_mib : (job?.gpu_gib || m.gpu_gib) / m.gpu_gib;
  return { id: m.name, model: m.gpu || "GPU", load: m.state === "busy" ? pace(m) : 0, fill, live: { free: 1, busy: 1, offline: 0 }[m.state] ?? .3 };
}
// Motion only. Lenders can keep sensors private, so a busy card without a
// reading moves at a nominal pace. Never print this as a measurement.
export const pace = m => (m.telemetry?.utilization_pct ?? (m.state === "busy" ? 50 : 0)) / 100;
export const gpuName = name => (name || "GPU").replace(/^NVIDIA /, "").replace(/^GeForce /, "").replace(/ Laptop GPU$/, " laptop");
export const quote = text => /^[\w@%+=:,./-]+$/.test(text) ? String(text) : "'" + String(text).replaceAll("'", "'\\''") + "'";

// Colors for canvas work.
export function palette() {
  const css = getComputedStyle(document.documentElement);
  return Object.fromEntries(["ink", "accent", "font"].map(name => [name, css.getPropertyValue("--" + name).trim()]));
}
