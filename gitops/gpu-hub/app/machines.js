import { ago, api, ask, button, credits, el, field, gpuName, refresh, say, shape, state, stateCell, stateTag, subscribe, table, when } from "/core.js";
import { createPool, solo } from "/pool3d.js";
import { bare, jobLink, machineLink } from "/overview.js";

const SENSORS = [
  ["Utilization", "%", 100, t => t.utilization_pct],
  ["VRAM used", " GiB", 0, t => t.free_vram_mib == null || !t.gpu_total_mib ? null : (t.gpu_total_mib - t.free_vram_mib) / 1024],
  ["Temperature", " °C", 100, t => t.temperature_c],
  ["Power", " W", 0, t => t.power_w],
];
const POINTS = 90;
let series = new Map(), person = "";
subscribe(({ data, error }) => {
  if (!data || error) return;
  if (person !== data.me.name) { series = new Map(); person = data.me.name; }
  for (const m of data.machines) for (const [name, , , read] of SENSORS) {
    const value = read(m.telemetry || {}), id = m.name + "/" + name;
    if (!Number.isFinite(value)) { series.delete(id); continue; }
    const points = series.get(id) || [];
    points.push(value);
    if (points.length > POINTS) points.shift();
    series.set(id, points);
  }
});

const vram = m => {
  const t = m.telemetry;
  return t.gpu_total_mib && t.free_vram_mib != null ? `${((t.gpu_total_mib - t.free_vram_mib) / 1024).toFixed(1)} / ${m.gpu_gib} GB` : m.gpu_gib + " GB";
};

function history(points, total) {
  const max = Math.max(1, total, ...points.map(p => p.busy + p.idle));
  const hour = p => new Date(p.time * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  const readout = el("span", { class: "dim end", role: "status" }, "average cards per hour");
  const bars = points.map(p => {
    const text = p.samples ? `${hour(p)}: ${p.busy} busy, ${p.idle} idle` : `${hour(p)}: no readings`;
    const show = () => { readout.textContent = text; bars.forEach(bar => bar.classList.toggle("on", bar === node)); };
    const node = el("div", { class: p.samples ? "" : "gap", tabindex: "0", role: "img", "aria-label": text, onmouseenter: show, onfocus: show },
      el("i", { style: { height: 100 * p.busy / max + "%", "--c": "var(--accent)" } }), el("i", { style: { height: 100 * p.idle / max + "%", "--c": "#2e2e2d" } }));
    node.show = show;
    return node;
  });
  // A finger slides across the bars to read them.
  const scrub = event => { if (event.pointerType !== "mouse") document.elementFromPoint(event.clientX, event.clientY)?.closest(".hist>div")?.show?.(); };
  return el("section", { class: "sec" },
    el("div", { class: "head" }, el("h2", null, "Last 24 hours"), el("span", { class: "key", style: { "--c": "var(--accent)" } }, "busy"), el("span", { class: "key", style: { "--c": "#2e2e2d" } }, "idle"), readout),
    el("div", { class: "hist", onpointerdown: scrub, onpointermove: scrub }, bars),
    el("div", { class: "axis" }, [0, 6, 12, 18, 23].map(i => points[i] && el("span", null, hour(points[i])))));
}

function ledger(rows) {
  const days = [...new Set(rows.map(r => r.day))].sort();
  const names = [...new Set(rows.map(r => r.machine))].sort();
  const num = h => ({ h, cls: "num" });
  const label = day => new Date(day + "T00:00Z").toLocaleDateString([], { weekday: "short", day: "numeric", timeZone: "UTC" });
  const grid = table(["machine", ...days.map(day => num(label(day))), num("hours"), num("credits")], { empty: "No lending this week.", label: "Lending", cls: "tiles" });
  grid.render(names.map(name => {
    const own = rows.filter(r => r.machine === name);
    const sum = key => own.reduce((n, r) => n + r[key], 0);
    return { key: name, cells: [machineLink(name), ...days.map(day => {
      const r = own.find(x => x.day === day);
      return r ? { sig: day, make: () => el("span", { class: "dim", title: r.hours.toFixed(1) + " hours" }, credits(r.credits)) } : "";
    }), sum("hours").toFixed(1), credits(sum("credits"))] };
  }));
  return grid.node;
}

function bookings(reload) {
  const grid = table(["machine", "for", "from", "until", ""], { empty: "No reservations.", label: "Reservations" });
  const mine = state.data.me.agent ? [] : state.data.machines.filter(m => m.mine);
  const node = el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Reservations")), grid.node);
  if (mine.length) {
    const machine = el("select", null, mine.map(m => el("option", null, m.name)));
    const member = el("select", null, state.data.people.map(p => el("option", null, p.name)));
    member.value = state.data.me.name;
    const start = el("input", { type: "datetime-local", required: true });
    const minutes = el("input", { type: "number", min: "1", max: "1440", value: "60", required: true });
    const send = el("button", { class: "main" }, "Reserve");
    const form = el("form", { class: "form", style: { margin: "18px 0 8px" } }, field("Machine", machine), field("For", member), field("From, local time", start), field("Minutes", minutes), el("div", { class: "wide" }, send));
    form.onsubmit = async event => {
      event.preventDefault();
      const starts = new Date(start.value).getTime() / 1000;
      if (!await ask(`Reserve ${machine.value} for ${member.value} from ${when(starts)}? Other people’s jobs on it are interrupted then and go back to the queue.`, "Reserve", "Go back")) return;
      send.disabled = true;
      try { await api("POST", "capacity", { machine: machine.value, member: member.value, starts, ends: starts + minutes.valueAsNumber * 60 }); say("Reserved " + machine.value); await reload(); }
      catch (error) { say(error.message, "bad"); } finally { send.disabled = false; }
    };
    node.append(el("details", { style: { "margin-top": "16px" } }, el("summary", null, "Reserve one of your machines"), form));
  }
  return { node, render: rows => grid.render(rows.map(r => ({ key: r.id, cells: [machineLink(r.machine), r.member, when(r.starts), when(r.ends),
    mine.some(m => m.name === r.machine) ? { sig: "x", make: () => button("Release", async () => {
      if (await ask(`Release ${r.machine} early?`, "Release it")) { await api("DELETE", "capacity/" + r.id); await reload(); }
    }) } : ""] }))) };
}

function list(root) {
  const grid = table(["machine", bare("state"), bare("gpu"), { h: "vram", cls: "num" }, { h: "load", cls: "num" }, { h: "temp", cls: "num" }, { h: "credits/h", cls: "num" }, "owner", "job", { h: "note", cls: "wrap", bare: true }], { empty: "No machines yet. Run gpu-pool lend on a PC with an NVIDIA GPU to add one.", label: "Machines" });
  const chart = el("div");
  const past = table(["machine", { h: "online", cls: "num" }, { h: "idle", cls: "num" }, { h: "idle at this hour", cls: "num" }, { h: "energy", cls: "num" }, { h: "cost", cls: "num" }], { empty: "No readings yet.", label: "Availability" });
  const earned = el("div");
  const rate = el("input", { type: "number", min: "0", step: "any", placeholder: "price per kWh", "aria-label": "Price per kWh in your currency", style: { width: "160px" } });
  const books = bookings(load);
  let report = null, dead = false;
  root.append(el("div", { class: "head" }, el("h1", null, "Machines"), el("a", { class: "end", href: "#/setup" }, "Lend a GPU")), grid.node, chart, books.node,
    el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Work done for others"), el("span", { class: "dim end" }, "credits per UTC day, last 7 days")), earned),
    el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Availability, last 7 days"), el("span", { class: "end" }, rate)), past.node, el("p", { class: "note" }, "Sampled every five minutes. Energy covers the whole card, idle time included.")));
  function costs() {
    if (!report) return;
    const price = rate.valueAsNumber;
    past.render(report.history.map(h => ({ key: h.machine, cells: [machineLink(h.machine), h.online_pct + "%", h.idle_pct + "%", h.samples >= 288 && h.same_hour_idle_pct != null ? h.same_hour_idle_pct + "%" : "collecting",
      h.kwh == null ? "" : h.kwh.toFixed(1) + " kWh", h.kwh != null && price >= 0 ? (h.kwh * price).toFixed(2) : ""] })));
  }
  rate.oninput = costs;
  async function load() {
    try {
      const next = await api("GET", "capacity");
      if (dead) return;
      report = next;
      if (!chart.contains(document.activeElement) && !chart.matches(":hover")) {
        chart.replaceChildren(history(report.series, state.data.machines.length));
      }
      books.render(report.reservations); costs();
      earned.replaceChildren(ledger(report.contributions));
    } catch (error) { if (!dead) say(error.message, "bad"); }
  }
  load();
  const timer = setInterval(() => { if (!document.hidden) load(); }, 60000);
  return {
    update(data) {
      grid.render(data.machines.map(m => ({ key: m.name, cells: [machineLink(m.name), stateCell(m.state), gpuName(m.gpu), vram(m), m.telemetry.utilization_pct != null ? Math.round(m.telemetry.utilization_pct) + "%" : "",
        m.telemetry.temperature_c != null ? Math.round(m.telemetry.temperature_c) + " °C" : "", m.credits_per_hour.toFixed(1), m.owner, m.job ? jobLink(m.job) : "", m.state === "offline" ? "seen " + ago(m.last_seen) : m.note] })));
    },
    destroy() { dead = true; clearInterval(timer); },
  };
}

function detail(root, name) {
  const find = () => state.data.machines.find(m => m.name === name);
  const first = find();
  if (!first) { root.append(el("h1", null, name), el("p", { class: "note" }, "No machine has this name. "), el("a", { href: "#/machines" }, "See all machines")); return; }
  const tag = el("span"), facts = el("dl", { class: "facts" }), canvas = el("canvas", { role: "img", "aria-label": `${gpuName(first.gpu)} drawn in text characters` }), art = el("div", { class: "art" }, canvas);
  const charts = SENSORS.map(([label, unit, limit]) => {
    const value = el("span", { class: "end" }), bars = el("div", { class: "hist spark", "aria-hidden": "true" });
    return { label, unit, limit, value, bars, node: el("figure", null, el("div", { class: "head", style: { "margin-bottom": "6px" } }, el("figcaption", { class: "dim" }, label), value), bars) };
  });
  const actions = el("div", { class: "row end acts" }, el("a", { href: "#/run/" + name }, "Run a job here"));
  if ((first.mine || state.data.me.admin) && !state.data.me.agent && first.kind === "helper") actions.append(button("Remove machine", async () => {
    if (!await ask(`Remove ${name} from the pool? Its key is revoked now and any job on it goes back to the queue.`, "Remove machine")) return;
    await api("DELETE", "machines/" + name); say("Removed " + name); await refresh(); location.hash = "#/machines";
  }));
  const quiet = el("p", { class: "void" }, "This machine doesn’t share sensor readings."), grid = el("div", { class: "cols pair", style: { gap: "28px clamp(32px,5vw,80px)" } }, charts.map(c => c.node));
  root.append(el("div", { class: "head" }, el("h1", null, name), tag, actions),
    el("div", { class: "hero" }, facts, art),
    el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Sensors"), el("span", { class: "dim end" }, "since you opened the dashboard")), quiet, grid));
  const gpu = createPool(canvas, { layout: solo() });
  let turn = 0, tilt = 0, held = null;
  art.onpointerdown = event => { held = [event.clientX, event.clientY]; art.setPointerCapture(event.pointerId); };
  art.onpointermove = event => {
    if (!held) return;
    turn -= (event.clientX - held[0]) * .008; if (event.pointerType === "mouse") tilt = Math.max(-.45, Math.min(.6, tilt + (event.clientY - held[1]) * .005));
    held = [event.clientX, event.clientY]; gpu?.aim(turn, tilt);
  };
  art.onpointerup = art.onpointercancel = () => { held = null; };
  return {
    update() {
      const m = find();
      if (!m) { location.hash = "#/machines"; return; }
      tag.replaceChildren(stateTag(m.state));
      gpu?.set([{ ...shape(m, state.data.jobs), n: Math.round(14 + Math.sqrt(m.gpu_gib) * 1.8) }]);
      facts.replaceChildren(...[
        ["GPU", gpuName(m.gpu)], ["Owner", m.owner], ["Job", m.job && el("a", { href: "#/jobs/" + m.job }, m.job)], ["Note", m.note],
        ["VRAM", m.gpu_gib + " GB"], ["RAM for jobs", m.memory_gib + " GB"], ["Kind", m.profile],
        ["Speed", m.gflops ? Math.round(m.gflops).toLocaleString() + " GFLOP/s, measured " + ago(m.measured) : "not measured"],
        ["Price", m.credits_per_hour + " credits an hour"], ["Driver", m.driver], ["Compute", m.compute_capability], ["Last seen", ago(m.last_seen)], ["Helper", m.version && "version " + m.version],
      ].filter(([, v]) => v).flatMap(([k, v]) => [el("dt", null, k), el("dd", null, v)]));
      grid.hidden = !SENSORS.some(([label]) => series.has(name + "/" + label)); quiet.hidden = !grid.hidden;
      for (const c of charts) {
        const points = series.get(name + "/" + c.label) || [];
        const limit = c.limit || (c.label === "VRAM used" ? m.gpu_gib : Math.max(100, ...points));
        c.value.textContent = points.length ? (c.label === "VRAM used" ? points.at(-1).toFixed(1) : Math.round(points.at(-1))) + c.unit : "no reading";
        c.bars.replaceChildren(...Array.from({ length: POINTS }, (_, i) => {
          const v = points[i - POINTS + points.length];
          return el("div", null, v != null && el("i", { style: { height: Math.max(3, Math.min(100, 100 * v / limit)) + "%", "--c": "var(--accent)" } }));
        }));
      }
    },
    destroy() { gpu?.destroy(); },
  };
}

export default { mount: (root, [name]) => name ? detail(root, name) : list(root) };
