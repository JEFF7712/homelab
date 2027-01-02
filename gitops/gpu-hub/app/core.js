// Session, API client, DOM helpers. Server text only ever reaches the page as text nodes.
const STORE = "gpu-pool-key";
export const $ = id => document.getElementById(id);
export const state = { key: localStorage.getItem(STORE) || "", data: null, prev: null, at: 0, error: "" };

const listeners = new Set();
export function subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); }
const emit = () => listeners.forEach(fn => fn(state));

export function setKey(key) {
  state.key = key; state.data = state.prev = null; state.error = "";
  serial++;
  if (key) localStorage.setItem(STORE, key); else localStorage.removeItem(STORE);
}

export async function api(method, path, body) {
  const response = await fetch("/api/" + path, {
    method,
    headers: { ...(state.key && { Authorization: "Bearer " + state.key }), ...(body !== undefined && { "Content-Type": "application/json" }) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const value = await response.json().catch(() => ({}));
  if (!response.ok) throw Object.assign(new Error(value.error || "The hub answered " + response.status), { status: response.status });
  return value;
}

let serial = 0;
export async function refresh() {
  if (!state.key) return;
  const mine = ++serial;
  try {
    const data = await api("GET", "status");
    if (mine !== serial) return;
    state.prev = state.data; state.data = data; state.at = Date.now(); state.error = "";
  } catch (error) {
    if (mine !== serial) return;
    state.error = error.status === 401 ? "unauthorized" : error.message;
  }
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
  $("said").className = kind; $("said").textContent = text; $("said").title = text;
  clearTimeout(say.timer);
  say.timer = setTimeout(() => { $("said").textContent = ""; }, kind === "bad" ? 12000 : 6000);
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
   A cell is text, or {sig, make}: make() builds a node and runs again only when
   sig changes, so focus and hover survive live updates. */
export function table(cols, { empty = "Nothing here yet.", label = "", cls = "" } = {}) {
  const spec = cols.map(col => typeof col === "string" ? { h: col } : col);
  const body = el("tbody", { role: "rowgroup" });
  const grid = el("table", { role: "table" }, el("thead", { role: "rowgroup" }, el("tr", { role: "row" }, spec.map(c => el("th", { class: c.cls, scope: "col", role: "columnheader" }, c.h)))), body);
  const box = el("div", { class: "tbl " + cls, tabindex: "0", role: "region", "aria-label": label || spec[0].h }, grid);
  const none = el("p", { class: "void", hidden: true }, empty);
  const known = new Map();
  return {
    node: el("div", null, box, none),
    render(rows, message) {
      box.hidden = !rows.length; none.hidden = rows.length > 0;
      if (message) none.textContent = message;
      const live = new Set(rows.map(row => row.key));
      for (const [key, row] of known) if (!live.has(key)) { row.node.remove(); known.delete(key); }
      rows.forEach((row, index) => {
        let old = known.get(row.key);
        if (!old) {
          const cells = spec.map((c, i) => el("td", { class: c.cls, role: "cell", "data-h": !c.bare && (i || c.cls === "num") && c.h || null }));
          old = { node: el("tr", { role: "row" }, cells), cells, sigs: [] };
          known.set(row.key, old);
        }
        row.cells.forEach((cell, i) => {
          const rich = cell !== null && typeof cell === "object";
          const sig = rich ? cell.sig : String(cell ?? "");
          if (old.sigs[i] === sig) return;
          old.sigs[i] = sig;
          old.cells[i].replaceChildren(rich ? cell.make() : sig);
        });
        if (body.children[index] !== old.node) body.insertBefore(old.node, body.children[index] || null);
      });
    },
  };
}

export const field = (label, control, cls = "") => el("label", { class: cls }, el("span", null, label), control);
export const stateCell = value => ({ sig: "s:" + value, make: () => stateTag(value) });
export const stateTag = value => el("span", { class: "st " + value.split(" ")[0] }, value);
export function meter(value, color = "--used") {
  return el("div", { class: "meter", "aria-hidden": "true" }, el("i", { style: { "--v": Math.max(0, Math.min(1, value || 0)), "--c": `var(${color})` } }));
}

export const jobState = job => job.delivery === "uploading" ? "uploading" : job.state;
export const now = () => Date.now() / 1000;
export function dur(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return s + "s";
  if (s < 3600) return Math.floor(s / 60) + "m " + String(s % 60).padStart(2, "0") + "s";
  if (s < 172800) return Math.floor(s / 3600) + "h " + String(Math.floor(s % 3600 / 60)).padStart(2, "0") + "m";
  return Math.round(s / 86400) + "d";
}
export const ago = at => at ? dur(now() - at) + " ago" : "never";
export const when = at => new Date(at * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
export const credits = n => n > 0 && n < .1 ? "<0.1" : n.toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
export function bytes(n) {
  const units = ["B", "KiB", "MiB", "GiB"];
  let i = 0;
  while (n >= 1024 && i < 3) { n /= 1024; i++; }
  return (i ? n.toFixed(1) : n) + " " + units[i];
}
// Motion only. Lenders can keep sensors private, so a busy card without a
// reading moves at a nominal pace. Never print this as a measurement.
export const pace = m => (m.telemetry?.utilization_pct ?? (m.state === "busy" ? 50 : 0)) / 100;
export const gpuName = name => (name || "GPU").replace(/^NVIDIA /, "").replace(/^GeForce /, "").replace(/ Laptop GPU$/, " laptop");
export const quote = text => /^[\w@%+=:,./-]+$/.test(text) ? String(text) : "'" + String(text).replaceAll("'", "'\\''") + "'";

// Colors for canvas work. Re-read on the document's "themechange" event.
export function palette() {
  const css = getComputedStyle(document.documentElement);
  return Object.fromEntries(["bg", "raise", "ink", "dim", "faint", "line", "used", "hot", "lent", "lent-ink", "bad", "font"]
    .map(name => [name.replace("-i", "I"), css.getPropertyValue("--" + name).trim()]));
}
