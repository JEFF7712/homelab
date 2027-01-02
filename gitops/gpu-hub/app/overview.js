import { ago, api, credits, dur, el, flops, gauge, gpuName, jobState, now, round, shape, stateCell, table, trend } from "/core.js";
import { createPool, surface } from "/pool3d.js";

const active = job => !job.finished;
export const bare = h => ({ h, bare: true });
export const jobLink = id => ({ sig: id, make: () => el("a", { href: "#/jobs/" + id }, id) });
export const machineLink = name => name ? { sig: name, make: () => el("a", { href: "#/machines/" + name }, name) } : "";
export const since = job => job.finished ? ago(job.finished) : job.running_at ? dur(now() - job.running_at) : job.state === "queued" ? dur(now() - job.created) + " waiting" : "starting";

const num = (h, sort, tip) => ({ h, sort, tip, cls: "num" });
const sum = (list, read) => list.reduce((total, item) => total + (read(item) || 0), 0);

// A row of figures: {label, value, note}. Values update in place.
function figures(names) {
  const cells = names.map(name => ({ value: el("b"), note: el("small"), name }));
  return {
    node: el("dl", { class: "figures" }, cells.map(c => el("div", null, el("dt", null, c.name), el("dd", null, c.value, c.note)))),
    set(rows) { rows.forEach(([value, note], i) => { cells[i].value.textContent = value; cells[i].note.textContent = note || ""; }); },
  };
}

const choice = (label, options, value, pick) => {
  const box = el("div", { class: "tabs", role: "group", "aria-label": label }, options.map(([key, text]) => el("button", { type: "button", "aria-pressed": String(key === value), onclick: event => {
    for (const tab of box.children) tab.setAttribute("aria-pressed", String(tab === event.currentTarget)); pick(key);
  } }, text)));
  return box;
};

const view = { hours: 168, side: "used", sort: "gpu_hours" };
const PERIOD = { 24: "last 24 hours", 168: "last 7 days", 720: "last 30 days" };
const COMPUTE = "The card's measured speed times the time it was held: the most the work could have been";

function usage() {
  const totals = figures(["GPU hours", "Compute", "VRAM hours", "Jobs", "Median wait", "Cards busy"]);
  const shared = [num("GPU hours", "gpu_hours"), num("compute", "pflop", COMPUTE), num("VRAM hours", "vram_gb_hours", "Gigabytes of VRAM times hours"), num("credits", "credits"), num("jobs", "jobs")];
  const grids = Object.fromEntries([["used", num("median wait", "wait")], ["lent", num("people helped", "people")]].map(([side, last]) =>
    [side, table([{ h: "#", cls: "no" }, bare("member"), ...shared, last, { h: "trend", cls: "num late" }], { empty: side === "used" ? "No GPU time used in this period." : "Nobody lent a GPU in this period.", label: "Leaderboard, " + side, cls: "ranks", onsort: key => { view.sort = key; draw(); } })]));
  const chart = el("div", { class: "hist hours" }), axis = el("div", { class: "axis" }), readout = el("span", { class: "dim end", role: "status" });
  const fault = el("p", { class: "note", hidden: true });
  let report = null, data = null, dead = false, serial = 0, bars = "";
  const period = el("span", { class: "dim" });
  const load = async () => {
    const mine = ++serial;
    try { const next = await api("GET", "stats?hours=" + view.hours); if (!dead && mine === serial) { report = next; fault.hidden = true; draw(); } }
    catch (error) { if (!dead && mine === serial) { fault.textContent = "Usage didn\u2019t load: " + error.message; fault.hidden = false; } }
  };
  function draw() {
    for (const side of ["used", "lent"]) grids[side].node.hidden = side !== view.side;
    if (!report || !data) return;
    const { pool, people, hours } = report, side = view.side, key = side === "used" && view.sort === "people" ? "gpu_hours" : side === "lent" && view.sort === "wait" ? "gpu_hours" : view.sort;
    period.textContent = PERIOD[hours];
    const ended = pool.done + pool.failed;
    totals.set([[round(pool.gpu_hours), `${round(pool.gpu_hours / hours)} cards on average`], [flops(pool.pflop) || "0", pool.pflop ? "at measured speed" : "no card measured"], [round(pool.vram_gb_hours / 1000, 2) + " TB\u00b7h", `${credits(pool.credits)} credits`],
      [pool.jobs.toLocaleString(), ended ? `${Math.round(100 * pool.done / ended)}% succeeded` : "none finished"], [pool.wait_seconds == null ? "none" : dur(pool.wait_seconds), "before a card"],
      [pool.busy_pct == null ? "n/a" : Math.round(pool.busy_pct) + "%", pool.busy_pct == null ? "kept for 7 days" : pool.kwh ? round(pool.kwh) + " kWh" : "of online time"]]);
    const value = p => key === "wait" ? p.wait_seconds ?? -1 : p[side][key];
    const rows = people.filter(p => p[side].gpu_hours > 0).sort((a, b) => value(b) - value(a) || a.name.localeCompare(b.name));
    const top = Math.max(...rows.map(p => p[side].gpu_hours), 1e-9);
    grids[side].sorted(key);
    grids[side].render(rows.map((p, i) => {
      const s = p[side], running = data.jobs.filter(j => j.owner === p.name && active(j) && j.state !== "queued").length, cards = data.machines.filter(m => m.owner === p.name);
      const about = [p.name === data.me.name && "you", side === "used" ? running && running + " running" : cards.map(m => gpuName(m.gpu)).join(", ")].filter(Boolean).join(", ");
      return { key: p.name, cls: p.name === data.me.name ? "me" : "", cells: [i + 1, { sig: about, make: () => el("span", null, p.name, about && el("span", { class: "dim" }, " " + about)) },
        { sig: [s.gpu_hours, top].join(), make: () => gauge(s.gpu_hours / top, round(s.gpu_hours), i ? "--ink" : "--accent") }, flops(s.pflop) || "not measured", round(s.vram_gb_hours, 0), credits(s.credits), s.jobs,
        side === "used" ? p.wait_seconds == null ? "" : dur(p.wait_seconds) : s.people, { sig: s.trend.join(), make: () => trend(s.trend) }] };
    }));
    const sig = pool.trend.join() + hours;
    if (sig !== bars && !chart.matches(":hover")) {
      bars = sig;
      const peak = Math.max(...pool.trend, 1e-9), at = i => new Date((report.first + i * report.bucket_seconds) * 1000);
      const name = i => hours === 24 ? at(i).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }) : at(i).toLocaleDateString([], { month: "short", day: "numeric" });
      const rest = `peak ${round(peak)} per ${hours === 24 ? "hour" : "day"}`;
      readout.textContent = rest;
      chart.replaceChildren(...pool.trend.map((v, i) => { const text = `${name(i)}: ${round(v)} GPU hours`, show = () => { readout.textContent = text; }; return el("div", { tabindex: "0", role: "img", "aria-label": text, onmouseenter: show, onfocus: show, onmouseleave: () => { readout.textContent = rest; } }, el("i", { style: { height: 100 * v / peak + "%", "--c": "var(--line)" } })); }));
      axis.replaceChildren(...[0, .33, .66, 1].map(f => el("span", null, name(Math.round(f * (pool.trend.length - 1))))));
    }
  }
  load();
  const timer = setInterval(() => { if (!document.hidden) load(); }, 60000);
  return {
    node: el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Usage"), period, el("div", { class: "end" }, choice("Period", [[24, "24h"], [168, "7d"], [720, "30d"]], view.hours, hours => { view.hours = hours; load(); }))), fault, totals.node),
    board: el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Leaderboard"), el("div", { class: "end" }, choice("Rank by", [["used", "Most used"], ["lent", "Most lent"]], view.side, side => { view.side = side; draw(); }))), grids.used.node, grids.lent.node,
      el("p", { class: "note" }, "Used includes work on your own card. Lent counts only work for other people. Compute is the card\u2019s measured speed times the time it was held.")),
    chart: el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "GPU hours"), readout), chart, axis),
    render(next, ended) { data = next; draw(); if (ended) load(); },
    destroy() { dead = true; clearInterval(timer); },
  };
}

const caption = (m, job) => m.state === "busy" ? job?.owner || "busy" : m.state;
const reading = (value, unit) => Number.isFinite(value) ? Math.round(value) + unit : "";

export default {
  mount(root) {
    const detail = el("span", { class: "dim" }), canvas = el("canvas", { role: "img", "aria-label": "Every GPU in the pool as a chip on a surface. Orange is VRAM held by a pool job. The same facts are in the tables." });
    const present = figures(["GPUs free", "VRAM free", "Running", "Queued", "Average load", "Speed in use"]);
    const tags = new Map(), line = el("span", { class: "tag line" }, el("b", null, "queue"), el("span")), map = el("aside", { class: "map" }, canvas, line);
    const machines = table(["machine", bare("state"), bare("gpu"), { h: "job", bare: true }, { h: "load", cls: "num" }, { h: "vram, GB", cls: "num" }, { h: "temp", cls: "num late" }, { h: "power", cls: "num late" }, { h: "TFLOPS", cls: "num", tip: "Measured with a matrix multiplication benchmark" }], { empty: "No machines yet. Run gpu-pool lend on a PC with an NVIDIA GPU to add one.", label: "Machines" });
    const queue = table(["job", bare("owner"), { h: "needs", bare: true }, bare("priority"), { h: "waiting", cls: "num" }], { empty: "Nothing is waiting.", label: "Queue" });
    const stats = usage();
    const title = (text, ...end) => el("div", { class: "head" }, el("h2", null, text), ...end);
    root.className = "desk";
    root.append(
      el("div", { class: "now" }, el("div", { class: "head" }, el("h1", null, "Pool"), detail, el("a", { class: "main end", href: "#/run" }, "Run a job")), present.node),
      map,
      el("div", { class: "rest" },
        el("section", { class: "sec" }, title("Machines", el("a", { class: "end dim", href: "#/machines" }, "History and reservations")), machines.node),
        stats.node, stats.board,
        el("div", { class: "cols" }, el("section", { class: "sec" }, title("Queue", el("a", { class: "end dim", href: "#/jobs" }, "All jobs")), queue.node), stats.chart)));
    const put = (node, [x, y], rise) => { const to = `translate(${Math.round(x)}px,${Math.round(y)}px) translate(-50%,${rise ? -100 : 0}%)`; if (node.style.transform !== to) node.style.transform = to; };
    const pool = createPool(canvas, { layout: surface, onPlace(spots, queue) {
      for (const spot of spots) { const tag = tags.get(spot.id); if (tag) put(tag.node, spot.back ? spot.top : spot.at, spot.back); }
      if (queue) put(line, queue);
    } });
    map.hidden = !pool;
    // Pointing at a machine in the table lights it on the map.
    machines.node.addEventListener("pointerover", event => pool?.hover(event.target.closest("tbody tr")?.querySelector("a")?.textContent));
    machines.node.addEventListener("pointerleave", () => pool?.hover(null));
    return {
      update(data, prev) {
        const free = data.machines.filter(m => m.state === "free"), live = data.jobs.filter(active), online = data.machines.filter(m => m.state !== "offline");
        const waiting = live.filter(j => j.state === "queued").sort((a, b) => a.created - b.created), running = live.filter(j => j.state !== "queued");
        const loads = online.map(m => m.telemetry?.utilization_pct).filter(Number.isFinite), watts = sum(online, m => m.telemetry?.power_w);
        const fast = list => sum(list, m => m.gflops) / 1000, busy = data.machines.filter(m => m.state === "busy");
        detail.textContent = data.machines.length === online.length ? "every machine is online" : `${data.machines.length - online.length} offline`;
        present.set([[`${free.length} / ${data.machines.length}`, `${online.length} online`], [sum(free, m => m.gpu_gib) + " GB", `of ${sum(online, m => m.gpu_gib)} GB online`],
          [String(running.length), (n => n === 1 ? "1 person" : n + " people")(new Set(running.map(j => j.owner)).size)], [String(waiting.length), waiting.length ? "longest " + dur(now() - waiting[0].created) : "no wait"],
          [loads.length ? Math.round(sum(loads, v => v) / loads.length) + "%" : "n/a", loads.length ? `${watts ? Math.round(watts) + " W, " : ""}${loads.length} reporting` : "no readings shared"],
          fast(online) ? [busy.length && !fast(busy) ? "n/a" : round(fast(busy)) + " TFLOPS", `of ${round(fast(online))} online`] : ["n/a", "no card measured"]]);
        for (const [name, tag] of tags) if (!data.machines.some(m => m.name === name)) { tag.node.remove(); tags.delete(name); }
        for (const m of data.machines) {
          if (!tags.has(m.name)) {
            const state = el("span"), node = el("a", { class: "tag", href: "#/machines/" + m.name, tabindex: "-1", onmouseenter: () => pool.hover(m.name), onmouseleave: () => pool.hover(null) }, el("b", null, m.name), state);
            tags.set(m.name, { node, state }); map.append(node);
          }
          const tag = tags.get(m.name);
          tag.state.textContent = caption(m, data.jobs.find(j => j.id === m.job));
          tag.node.classList.toggle("busy", m.state === "busy"); tag.node.classList.toggle("off", !["busy", "free"].includes(m.state));
        }
        pool?.set(data.machines.map(m => ({ ...shape(m, data.jobs), n: Math.round(10.5 + Math.sqrt(m.gpu_gib) * 1.4) })));
        let ended = false;
        if (prev) for (const job of data.jobs) {
          const old = prev.jobs.find(j => j.id === job.id);
          if (job.machine && !job.finished && (old ? old.state === "queued" && job.state !== "queued" : true)) pool?.send(job.id, job.machine);
          else if (old?.machine && job.state === "queued" && old.state !== "queued") pool?.recall(old.machine);
          else if (old?.machine && job.finished && !old.finished) pool?.splash(old.machine);
        }
        // Other people's jobs leave the list when they end.
        if (prev) ended = prev.jobs.some(old => old.machine && !old.finished && !live.some(j => j.id === old.id && j.machine === old.machine));
        pool?.line(waiting.slice(0, 8).map(j => ({ id: j.id, size: j.gpu_gib || 4 })));
        line.hidden = !pool || !waiting.length; line.lastChild.textContent = `${waiting.length} waiting`;
        const rank = { busy: 0, free: 1, offline: 3 };
        machines.render([...data.machines].sort((a, b) => (rank[a.state] ?? 2) - (rank[b.state] ?? 2) || b.gpu_gib - a.gpu_gib || a.name.localeCompare(b.name)).map(m => {
          const t = m.telemetry || {}, job = data.jobs.find(j => j.id === m.job), load = m.state === "offline" ? null : t.utilization_pct;
          const held = m.state !== "offline" && t.gpu_total_mib && t.free_vram_mib != null ? (t.gpu_total_mib - t.free_vram_mib) / 1024 : null, color = m.state === "busy" ? "--accent" : "--faint";
          return { key: m.name, cells: [machineLink(m.name), stateCell(m.state), gpuName(m.gpu),
            job ? { sig: [job.id, job.owner, since(job)].join(), make: () => el("span", null, el("a", { href: "#/jobs/" + job.id }, job.owner), " " + since(job)) } : m.state === "offline" ? "seen " + ago(m.last_seen) : m.note || "",
            Number.isFinite(load) ? { sig: load + color, make: () => gauge(load / 100, Math.round(load) + "%", color) } : "", held != null ? { sig: [held, color].join(), make: () => gauge(held / m.gpu_gib, `${round(held)} / ${m.gpu_gib}`, color) } : String(m.gpu_gib),
            m.state === "offline" ? "" : reading(t.temperature_c, " \u00b0C"), m.state === "offline" ? "" : reading(t.power_w, " W"), m.gflops ? round(m.gflops / 1000) : "no test"] };
        }));
        queue.render(waiting.map(job => ({ key: job.id, cells: [jobLink(job.id), job.owner, job.gpu_gib ? job.gpu_gib + " GB" : "any card", job.priority, dur(now() - job.created)] })));
        stats.render(data, ended);
      },
      destroy() { stats.destroy(); pool?.destroy(); },
    };
  },
};
