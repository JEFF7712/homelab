import { ago, api, ask, button, credits, dur, el, exact, factList, field, flops, gauge, gpuName, moment, now, refresh, round, say, shape, showState, state, stateCell, table, when } from "/core.js";
import { createPool, solo } from "/pool3d.js";
import { bars, bucketName, choice, figures, hasReadings, lanes, sensors, week } from "/charts.js";
import { bare, jobLink, machineLink, memberLink } from "/overview.js";
import { TIPS } from "/tips.js";

const vram = m => {
  const t = m.telemetry;
  return t.gpu_total_mib && t.free_vram_mib != null ? `${((t.gpu_total_mib - t.free_vram_mib) / 1024).toFixed(1)} / ${m.gpu_gib} GB` : m.gpu_gib + " GB";
};

function history(points, total) {
  const max = Math.max(1, total, ...points.map(p => p.busy + p.idle));
  const hour = p => new Date(p.time * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  const bars = points.map(p => {
    const text = p.samples ? `${hour(p)}: ${p.busy} busy, ${p.idle} idle` : `${hour(p)}: no readings`;
    return el("div", { class: p.samples ? "" : "gap", tabindex: "0", role: "img", "aria-label": text, "data-tip": text },
      el("i", { style: { height: 100 * p.busy / max + "%", "--c": "var(--accent)" } }), el("i", { style: { height: 100 * p.idle / max + "%", "--c": "#2e2e2d" } }));
  });
  return el("section", { class: "sec" },
    el("div", { class: "head" }, el("h2", null, "Last 24 hours"), el("span", { class: "key", style: { "--c": "var(--accent)" } }, "busy"), el("span", { class: "key", style: { "--c": "#2e2e2d" } }, "idle"), el("span", { class: "dim end" }, "average cards per hour")),
    el("div", { class: "hist" }, bars),
    el("div", { class: "axis" }, [0, 6, 12, 18, 23].map(i => points[i] && el("span", null, hour(points[i])))));
}

function ledger(rows) {
  const days = [...new Set(rows.map(r => r.day))].sort();
  const names = [...new Set(rows.map(r => r.machine))].sort();
  const num = h => ({ h, cls: "num" });
  const label = day => new Date(day + "T00:00Z").toLocaleDateString([], { weekday: "short", day: "numeric", timeZone: "UTC" });
  const grid = table(["machine", ...days.map(day => num(label(day))), num("hours"), { ...num("credits"), tip: TIPS.credits }], { empty: "No lending this week.", label: "Lending", cls: "tiles" });
  grid.render(names.map(name => {
    const own = rows.filter(r => r.machine === name);
    const sum = key => own.reduce((n, r) => n + r[key], 0);
    return { key: name, cells: [machineLink(name), ...days.map(day => {
      const r = own.find(x => x.day === day);
      return r ? { sig: day, make: () => el("span", { class: "dim", "data-tip": r.hours.toFixed(1) + " hours" }, credits(r.credits)) } : "";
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

const reach = { hours: 24 };
const clockOf = at => new Date(at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
function planner() {
  const chart = lanes(state.data.me.name), fault = el("p", { class: "note", hidden: true });
  // Room for the lanes, so the page below doesn't jump when they load.
  chart.node.style.minHeight = state.data.machines.length * 30 - 6 + "px";
  let report = null, booked = [], serial = 0, dead = false, held = "";
  const text = r => `${r.outcome === "reserved" ? "reserved for " + r.person : r.person}${r.job ? ", " + r.job : ""}, ${reach.hours > 24 || r.start < now() - 86400 ? when(r.start) : clockOf(r.start)} to ${r.outcome === "running" ? "now" : clockOf(r.end)}, ${dur(r.end - r.start)}${["running", "reserved", null].includes(r.outcome) ? "" : ", " + r.outcome}`;
  const draw = () => { if (report) chart.set(report, booked, text); };
  async function load() {
    const mine = ++serial;
    try { const next = await api("GET", "schedule?hours=" + reach.hours); if (!dead && mine === serial) { report = next; fault.hidden = true; draw(); } }
    catch (error) { if (!dead && mine === serial) { fault.hidden = false; fault.textContent = "The schedule didn’t load: " + error.message; } }
  }
  load();
  const timer = setInterval(() => { if (!document.hidden) load(); }, 30000);
  return {
    node: el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Schedule"), chart.keys, chart.readout, choice("Schedule period", [[6, "6h"], [24, "24h"], [168, "7d"]], reach.hours, hours => { reach.hours = hours; load(); })), fault, chart.node, chart.axis),
    book(rows) { booked = rows; draw(); },
    // A job that starts, moves or ends changes a lane.
    update(data) { const sig = data.machines.map(m => m.name + m.job).join(); if (held && sig !== held) load(); held = sig; },
    destroy() { dead = true; clearInterval(timer); },
  };
}

function list(root) {
  const grid = table(["machine", bare("state"), bare("gpu"), { h: "vram", cls: "num", tip: TIPS.vram }, { h: "load", cls: "num" }, { h: "temp", cls: "num" }, { h: "credits/h", cls: "num", tip: TIPS.price }, "owner", "job", { h: "note", cls: "wrap", bare: true }], { empty: "No machines yet. Run gpu-pool lend on a PC with an NVIDIA GPU to add one.", label: "Machines" });
  const hour = now() - now() % 3600, chart = el("div", null, history([...Array(24)].map((_, i) => ({ time: hour - (23 - i) * 3600, samples: 0, busy: 0, idle: 0 })), 1));
  const past = table(["machine", { h: "online", cls: "num" }, { h: "idle", cls: "num", tip: TIPS.idle }, { h: "idle at this hour", cls: "num", tip: TIPS.sameHour }, { h: "energy", cls: "num" }, { h: "cost", cls: "num" }], { empty: "No readings yet.", label: "Availability" });
  const earned = el("div");
  const rate = el("input", { type: "number", min: "0", step: "any", placeholder: "price per kWh", "aria-label": "Price per kWh in your currency", style: { width: "160px" } });
  const books = bookings(load), plan = planner();
  let report = null, dead = false;
  root.append(el("div", { class: "head" }, el("h1", null, "Machines"), el("a", { class: "end", href: "#/setup" }, "Lend a GPU")), grid.node, plan.node, chart, books.node,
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
      books.render(report.reservations); plan.book(report.reservations); costs();
      earned.replaceChildren(ledger(report.contributions));
    } catch (error) { if (!dead) say(error.message, "bad"); }
  }
  load();
  const timer = setInterval(() => { if (!document.hidden) load(); }, 60000);
  return {
    update(data) {
      plan.update(data);
      grid.render(data.machines.map(m => ({ key: m.name, cells: [machineLink(m.name), stateCell(m.state), gpuName(m.gpu), vram(m), m.telemetry.utilization_pct != null ? Math.round(m.telemetry.utilization_pct) + "%" : "",
        m.telemetry.temperature_c != null ? Math.round(m.telemetry.temperature_c) + " °C" : "", m.credits_per_hour.toFixed(1), memberLink(m.owner), m.job ? jobLink(m.job) : "", m.state === "offline" ? moment(m.last_seen, "seen ") : m.note] })));
    },
    destroy() { dead = true; clearInterval(timer); plan.destroy(); },
  };
}

const span = { hours: 24 }, spell = { hours: 168 };
const LENGTHS = ["under 1m", "1 to 10m", "10 to 60m", "1 to 6h", "over 6h"];
const portion = (part, whole) => { const pct = whole ? 100 * part / whole : 0; return pct > 0 && pct < 1 ? "<1%" : Math.round(pct) + "%"; };
// How often the card was free at each hour of the day, null where nothing was sampled.
function freeHours(activity) {
  const free = Array(24).fill(0), all = Array(24).fill(0);
  for (const s of activity) for (let at = s.start; at < s.end; at += 300) { const hour = new Date(at * 1000).getHours(); all[hour]++; if (s.state === "free") free[hour]++; }
  return all.map((n, i) => n ? free[i] / n : null);
}
/* Rows that open in place, each with a line saying what is inside. What is open
   stays open on the next machine and after a reload. onopen runs once a row's
   contents have a size, which charts need. */
const OPEN = "gpu-machine-open", unfolded = new Set(JSON.parse(sessionStorage.getItem(OPEN) || "[]"));
function folds(onopen) {
  const rows = new Map(), box = el("div", { class: "folds" });
  const every = () => [...rows.values()].every(({ node }) => node.hidden || node.open);
  const all = el("button", { type: "button", class: "end", onclick: () => { const open = !every(); for (const { node } of rows.values()) if (!node.hidden) node.open = open; } });
  const label = () => { all.textContent = every() ? "Close all" : "Open all"; };
  return {
    node: el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "More"), all), box),
    add(key, title, ...inside) {
      const about = el("span", { class: "dim clip" }), node = el("details", { open: unfolded.has(key) }, el("summary", null, el("b", null, title), about), el("div", null, inside));
      node.addEventListener("toggle", () => {
        node.open ? unfolded.add(key) : unfolded.delete(key);
        sessionStorage.setItem(OPEN, JSON.stringify([...unfolded])); label();
        if (node.open) onopen(key);
      });
      rows.set(key, { node, about }); box.append(node); label();
    },
    isOpen: key => rows.get(key).node.open,
    tell(key, text) { const { about } = rows.get(key); if (about.textContent !== text) about.textContent = text; },
    show(key, shown) { const { node } = rows.get(key); if (node.hidden === shown) { node.hidden = !shown; label(); } },
  };
}
const spent = (activity, test) => activity.reduce((n, s) => n + (test(s.state) ? s.end - s.start : 0), 0);

function detail(root, name) {
  const find = () => state.data.machines.find(m => m.name === name);
  const first = find();
  if (!first) { root.append(el("h1", null, name), el("p", { class: "note" }, "No machine has this name. "), el("a", { href: "#/machines" }, "See all machines")); return; }
  const me = state.data.me.name;
  const tag = el("span"), lately = el("span", { class: "dim" }), facts = el("dl", { class: "facts" }), list = factList(facts), specs = el("dl", { class: "facts" }), parts = factList(specs), canvas = el("canvas", { role: "img", "aria-label": `${gpuName(first.gpu)} drawn in text characters` }), art = el("div", { class: "art" }, canvas);
  const actions = el("div", { class: "row end acts" }, el("a", { href: "#/run/" + name }, "Run a job here"));
  if ((first.mine || state.data.me.admin) && !state.data.me.agent && first.kind === "helper") actions.append(button("Remove machine", async () => {
    if (!await ask(`Remove ${name} from the pool? Its key is revoked now and any job on it goes back to the queue.`, "Remove machine")) return;
    await api("DELETE", "machines/" + name); say("Removed " + name); await refresh(); location.hash = "#/machines";
  }));
  const num = (h, tip) => ({ h, cls: "num", tip }), section = (title, extra, ...rest) => el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, title), extra), rest);
  const numbers = figures(["GPU hours", "Jobs", ["Typical job", TIPS.typical], ["Compute", TIPS.compute], ["Earned", TIPS.credits], ["Online", TIPS.online]]);
  const fault = el("p", { class: "note", hidden: true }), days = week(me), use = bars(), free = bars({ top: 1 }), lengths = bars({ each: true });
  const people = table(["member", num("GPU hours"), num("share"), num("credits", TIPS.credits), num("jobs")], { empty: "Nobody used this card in this period.", label: "Used by" });
  const rivals = table(["machine", bare("gpu"), num("speed", TIPS.tflops), num("vram"), num("credits/h", TIPS.price), bare("state")], { label: "Cards in the pool" });
  const log = table(["job", "member", "started", num("time"), "result", num("earned", TIPS.credits)], { empty: "No runs in the last 7 days.", label: "Latest runs" });
  const booked = table(["for", "from", "until"], { label: "Reservations" });
  const more = el("button", { type: "button", style: { "margin-top": "16px" }, onclick: () => { shown = Infinity; draw(); } });
  const quiet = el("p", { class: "void" }, "Loading readings."), readings = sensors(first.gpu_gib);
  let serial = 0, turnNo = 0, dead = false, report = null, shown = 10, asOf = now();
  readings.node.hidden = true; more.hidden = true;
  days.node.style.minHeight = 7 * 30 - 6 + "px";

  async function load() {
    if (!fold.isOpen("sensors")) return;
    const ticket = ++serial, end = Date.now() / 1000;
    try {
      const report = await api("GET", `machines/${encodeURIComponent(name)}/sensors?start=${end - span.hours * 3600}`);
      if (dead || ticket !== serial) return;
      const some = hasReadings(report);
      quiet.hidden = some; readings.node.hidden = !some;
      quiet.textContent = find()?.telemetry.utilization_pct != null ? "No readings are stored for this period yet."
        : first.mine && first.kind === "helper" ? "This machine doesn’t share its load, VRAM, temperature or power. Lend it with gpu-pool lend --telemetry to chart them here." : "This machine doesn’t share its load, VRAM, temperature or power.";
      readings.set(report);
    } catch (error) { if (!dead && ticket === serial) { quiet.hidden = false; quiet.textContent = "Readings didn’t load: " + error.message; } }
  }
  async function tally() {
    const ticket = ++turnNo;
    try {
      const next = await api("GET", `machines/${encodeURIComponent(name)}/stats?hours=${spell.hours}`);
      if (!dead && ticket === turnNo) { report = next; asOf = now(); fault.hidden = true; draw(); }
    } catch (error) { if (!dead && ticket === turnNo) { fault.hidden = false; fault.textContent = "Usage didn’t load: " + error.message; } }
  }
  async function reserve() {
    try {
      const rows = (await api("GET", "capacity")).reservations.filter(r => r.machine === name);
      if (dead) return;
      fold.show("books", rows.length > 0);
      if (rows.length) fold.tell("books", `${rows[0].member}, ${when(rows[0].starts)}${rows.length > 1 ? `, and ${rows.length - 1} more` : ""}`);
      booked.render(rows.map(r => ({ key: r.id, cells: [memberLink(r.member), when(r.starts), when(r.ends)] })));
    } catch { /* The machines page reports this one. */ }
  }

  const told = r => `${r.person}${r.job ? ", " + r.job : ""}, ${when(r.start)} to ${r.outcome === "running" ? "now" : clockOf(r.end)}, ${dur(r.end - r.start)}${r.outcome === "running" ? "" : ", " + r.outcome}`;
  function charts() {
    const { used, activity } = report, chance = freeHours(activity), best = chance.reduce((top, v, i) => (v ?? -1) > (chance[top] ?? -1) ? i : top, 0);
    const clock = i => String(i).padStart(2, "0") + ":00", flat = chance.every(v => v == null || Math.abs(v - chance[best]) < .05);
    fold.tell("charts", !activity.length ? "not sampled yet" : flat ? "free much the same all day" : "most often free at " + clock(best));
    if (!fold.isOpen("charts")) return;
    const label = bucketName(report), unit = report.hours === 24 ? "hour" : "day";
    use.set(used.trend, label, i => `${label(i)}: ${round(used.trend[i])} GPU hours`, `peak ${round(Math.max(...used.trend, 0))} per ${unit}`);
    free.set(chance.map(v => v || 0), clock, i => chance[i] == null ? `${clock(i)}: not sampled yet` : `${clock(i)} to ${clock((i + 1) % 24)}: free ${portion(chance[i], 1)} of the time`, !activity.length ? "not sampled yet" : flat ? "much the same all day" : `most often at ${clock(best)}`);
    const count = report.lengths.reduce((a, b) => a + b, 0);
    lengths.set(report.lengths, i => LENGTHS[i], i => `${LENGTHS[i]}: ${report.lengths[i]} ${report.lengths[i] === 1 ? "run" : "runs"}`, count + (count === 1 ? " run" : " runs"));
  }
  function draw() {
    const m = find();
    if (!m || !report) return;
    const { used, others, activity } = report, ended = report.done + report.failed, sampled = spent(activity, () => true);
    numbers.set([
      [round(used.gpu_hours), portion(used.gpu_hours, report.hours) + " of the time"],
      [used.jobs.toLocaleString(), [ended && portion(report.done, ended) + " succeeded", report.interrupted && report.interrupted + " interrupted"].filter(Boolean).join(", ") || "none finished"],
      [report.median_seconds == null ? "none" : dur(report.median_seconds), report.longest_seconds == null ? "" : "longest " + dur(report.longest_seconds)],
      [flops(used.pflop) || "0", m.gflops ? "at measured speed" : "card not measured"],
      [credits(others.credits), others.jobs ? `${round(others.gpu_hours)} hours for ${others.people} ${others.people === 1 ? "other" : "others"}` : "no work for others"],
      [sampled ? portion(spent(activity, s => s !== "offline"), sampled) : "unknown", "last 7 days"],
    ]);
    days.set(activity, report.runs, asOf, told);
    const top = report.people[0], latest = report.runs.at(-1);
    fold.tell("people", top ? report.people.length === 1 ? "only " + top.name : `${report.people.length} members, mostly ${top.name}` : "nobody in this period");
    fold.tell("runs", latest ? `${report.runs.length} in 7 days, ${latest.outcome === "running" ? "one running now" : "last ended " + ago(latest.end)}` : "none in 7 days");
    charts();
    people.render(report.people.map(p => ({ key: p.name, cls: p.name === me ? "me" : "", cells: [memberLink(p.name), round(p.gpu_hours),
      { sig: [p.gpu_hours, used.gpu_hours].join(), make: () => gauge(p.gpu_hours / Math.max(used.gpu_hours, 1e-9), portion(p.gpu_hours, used.gpu_hours), "--ink") }, p.name === m.owner ? "free" : credits(p.credits), p.jobs] })));
    const runs = [...report.runs].reverse();
    log.render(runs.slice(0, shown).map(r => ({ key: r.person + r.start, cells: [r.job ? jobLink(r.job) : { sig: "private", make: () => el("span", { class: "dim", "data-tip": "Finished jobs of other people stay private." }, "private") }, memberLink(r.person), when(r.start), dur((r.outcome === "running" ? now() : r.end) - r.start), stateCell(r.outcome), r.credits ? credits(r.credits) : ""] })));
    more.hidden = runs.length <= shown; more.textContent = `Show all ${runs.length}`;
  }

  const fold = folds(key => { if (key === "sensors") load(); else if (key === "charts" && report) charts(); });
  fold.add("runs", "Latest runs", log.node, more);
  fold.add("people", "Used by", people.node);
  fold.add("charts", "Patterns", el("div", { class: "cols" }, section("GPU hours", use.readout, use.chart, use.axis), section("Job length", lengths.readout, lengths.chart, lengths.axis)), section("Free by hour of day, last 7 days", free.readout, free.chart, free.axis));
  fold.add("sensors", "Sensors", el("div", { class: "head" }, choice("Sensor period", [[1, "1h"], [24, "24h"], [168, "7d"]], span.hours, hours => { span.hours = hours; load(); })), quiet, readings.node);
  fold.add("books", "Reservations", booked.node);
  fold.add("rivals", "Next to the other cards", rivals.node);
  fold.add("specs", "Hardware and setup", specs);
  fold.show("books", false);
  root.append(el("div", { class: "head" }, el("h1", null, name), tag, lately, actions),
    el("div", { class: "hero" }, facts, art),
    section("Usage", el("div", { class: "end" }, choice("Usage period", [[24, "24h"], [168, "7d"], [720, "30d"]], spell.hours, hours => { spell.hours = hours; tally(); })), fault, numbers.node),
    section("Last 7 days", days.keys, days.node, days.axis, days.readout),
    fold.node);
  load(); tally(); reserve();
  const timers = [setInterval(() => { if (!document.hidden) load(); }, 20000), setInterval(() => { if (!document.hidden) { tally(); reserve(); } }, 60000)];
  const gpu = createPool(canvas, { layout: solo() });
  let turn = 0, tilt = 0, held = null, doing = null;
  art.onpointerdown = event => { held = [event.clientX, event.clientY]; art.setPointerCapture(event.pointerId); };
  art.onpointermove = event => {
    if (!held) return;
    turn -= (event.clientX - held[0]) * .008; if (event.pointerType === "mouse") tilt = Math.max(-.45, Math.min(.6, tilt + (event.clientY - held[1]) * .005));
    held = [event.clientX, event.clientY]; gpu?.aim(turn, tilt);
  };
  art.onpointerup = art.onpointercancel = () => { held = null; };
  return {
    update(data) {
      const m = find();
      if (!m) { location.hash = "#/machines"; return; }
      showState(tag, m.state);
      gpu?.set([{ ...shape(m, data.jobs), n: Math.round(14 + Math.sqrt(m.gpu_gib) * 1.8) }]);
      const job = data.jobs.find(j => j.id === m.job), t = m.telemetry, last = report?.activity.at(-1);
      // Samples are five minutes apart, so a run that ended since then counts too.
      const since = m.state === "free" && last?.state === "free" ? Math.max(last.start, report.runs.at(-1)?.end || 0) : m.state === "offline" ? m.last_seen : null;
      lately.textContent = job?.running_at ? `${job.owner}, for ${dur(now() - job.running_at)}` : since ? "for " + dur(now() - since) : "";
      list([
        ["GPU", gpuName(m.gpu)], ["Owner", { href: "#/people/" + m.owner, text: m.owner }], ["Job", m.job && { href: "#/jobs/" + m.job, text: m.job }], ["Note", m.note],
        ["VRAM", vram(m)], ["Load", t.utilization_pct != null && Math.round(t.utilization_pct) + "%"],
        ["Speed", m.gflops ? Math.round(m.gflops).toLocaleString() + " GFLOP/s" : "not measured", TIPS.tflops, m.gflops && "Measured " + exact(m.measured)], ["Price", m.credits_per_hour + " credits an hour", TIPS.price],
      ]);
      parts([
        ["Kind", m.profile], ["RAM for jobs", m.memory_gib > 0 && m.memory_gib + " GB"], ["Driver", m.driver], ["Compute", m.compute_capability, TIPS.cuda],
        ["Speed measured", m.gflops && ago(m.measured), null, exact(m.measured)], ["Last seen", ago(m.last_seen), null, exact(m.last_seen)], ["Helper", m.version && "version " + m.version],
      ]);
      fold.tell("specs", [m.profile, m.driver && "driver " + m.driver, m.memory_gib > 0 && m.memory_gib + " GB RAM for jobs"].filter(Boolean).join(", "));
      fold.tell("sensors", [t.temperature_c != null && Math.round(t.temperature_c) + " °C", t.power_w != null && Math.round(t.power_w) + " W"].filter(Boolean).join(", ") || (m.state === "offline" ? "offline" : "not shared"));
      const quick = data.machines.filter(x => x.gflops > m.gflops).length + 1, known = data.machines.filter(x => x.gflops).length;
      fold.tell("rivals", m.gflops && known > 1 ? `${quick === 1 ? "fastest" : "number " + quick} of ${known} measured` : m.gflops ? "the only one measured" : "speed not measured");
      const fast = Math.max(...data.machines.map(x => x.gflops || 0), 1), big = Math.max(...data.machines.map(x => x.gpu_gib), 1);
      const scale = (v, top, text) => ({ sig: [v, top].join(), make: () => gauge(v / top, text, "--ink") });
      rivals.render([...data.machines].sort((a, b) => (b.gflops || 0) - (a.gflops || 0) || b.gpu_gib - a.gpu_gib).map(x => ({ key: x.name, cls: x.name === name ? "me" : "", cells: [x.name === name ? x.name : machineLink(x.name), gpuName(x.gpu),
        x.gflops ? scale(x.gflops, fast, Math.round(x.gflops).toLocaleString() + " GFLOP/s") : "not measured", scale(x.gpu_gib, big, x.gpu_gib + " GB"), x.credits_per_hour.toFixed(1), stateCell(x.state)] })));
      // A job that starts, moves or ends changes the figures.
      if (doing !== null && doing !== (m.job || "")) tally();
      doing = m.job || "";
    },
    destroy() { dead = true; timers.forEach(clearInterval); gpu?.destroy(); },
  };
}

export default { mount: (root, [name]) => name ? detail(root, name) : list(root) };
