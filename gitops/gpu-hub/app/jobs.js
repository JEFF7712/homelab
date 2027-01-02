import { $, ago, api, ask, blocker, button, bytes, credits, dur, el, exact, factList, gpuName, jobState, moment, now, refresh, round, say, starts, showState, stateCell, state, table, watchQueue, when } from "/core.js";
import { choice, figures, hasReadings, lines, sensors, timeline, underline } from "/charts.js";
import { MOST, compare, envText, limit, lossReader, plain, shellText, stepName, thin } from "/compare.js";
import { brief } from "/agents.js";
import { arrive } from "/motion.js";
import { bare, jobLink, machineLink, memberLink, since } from "/overview.js";
import { TIPS } from "/tips.js";
import { copier } from "/transfer.js";

const groups = {
  all: () => true,
  active: job => !job.finished,
  done: job => job.state === "done",
  failed: job => job.state === "failed",
  canceled: job => job.state === "canceled",
};
const filters = { group: "all", text: "", mine: false, agents: false, priority: "", sort: "time", up: false };
const picked = new Set();
const RANK = { running: 0, starting: 1, queued: 2, done: 3, failed: 4, canceled: 5 };
const spent = job => (job.finished || now()) - (job.running_at || job.created);
// Each reads a job as something to compare. Text goes up first, amounts go down first.
const ORDERS = { job: j => j.id, state: j => RANK[j.state], owner: j => j.owner, machine: j => j.machine || "~", priority: j => ({ low: 0, normal: 1, high: 2 })[j.priority], time: j => j.created, length: spent };
const AMOUNTS = ["priority", "time", "length"];

function list(root) {
  const senderOf = job => job.agent ? { sig: job.owner + job.agent.label, make: () => el("span", null, el("a", { href: "#/people/" + job.owner }, job.owner), el("span", { class: "dim" }, " by "), el("a", { href: "#/agents", "data-tip": "Sent by your agent " + job.agent.label + "." }, job.agent.label)) } : memberLink(job.owner);
  const count = el("span", { class: "dim" });
  const col = (h, tip) => ({ h, tip, sort: h, bare: h !== "job" }), order = key => { filters.up = filters.sort === key ? !filters.up : !AMOUNTS.includes(key); filters.sort = key; sorter.value = key; draw(); };
  const grid = table([col("job"), col("state"), col("owner"), col("machine"), col("priority", TIPS.priority), { h: "submitted", sort: "time", cls: "num", bare: true }, { h: "time", sort: "length", cls: "num", bare: true }, { h: "what", cls: "wrap", bare: true }, { h: "compare", cls: "num" }], { label: "Jobs", cls: "long", onsort: order });
  const sorter = el("select", { class: "sortby", "aria-label": "Sort by", onchange: () => { filters.sort = ""; order(sorter.value); } }, [["time", "newest first"], ["length", "longest first"], ["state", "by state"], ["owner", "by owner"], ["machine", "by machine"], ["priority", "by priority"]].map(([v, t]) => el("option", { value: v }, t)));
  sorter.value = filters.sort;
  const side = el("div", { class: "row versus-go", hidden: true }, el("button", { type: "button", class: "main", onclick: () => { const ids = [...picked]; picked.clear(); location.hash = "#/jobs/compare/" + ids.join("/"); } }), button("Clear", () => { picked.clear(); draw(); }, "link"));
  const ahead = watchQueue(draw);
  const tabs = el("div", { class: "tabs", role: "group", "aria-label": "State" }, Object.keys(groups).map(name =>
    el("button", { type: "button", onclick: () => { filters.group = name; draw(); } }, name)));
  underline(tabs);
  const search = el("input", { type: "search", "aria-label": "Search jobs", placeholder: "id, owner, machine, image", value: filters.text, oninput: () => { filters.text = search.value; draw(); } });
  const priority = el("select", { "aria-label": "Priority", onchange: () => { filters.priority = priority.value; draw(); } },
    [["", "any priority"], ["low", "low"], ["normal", "normal"], ["high", "high"]].map(([v, t]) => el("option", { value: v }, t)));
  priority.value = filters.priority;
  const mine = el("input", { type: "checkbox", onchange: () => { filters.mine = mine.checked; draw(); } });
  mine.checked = filters.mine;
  const agents = el("input", { type: "checkbox", onchange: () => { filters.agents = agents.checked; draw(); } });
  agents.checked = filters.agents;
  root.append(
    el("div", { class: "head" }, el("h1", null, "Jobs"), count, el("a", { class: "main end", href: "#/run" }, "Run a job")),
    el("div", { class: "row filters" }, tabs, search, priority, sorter, el("label", { class: "check" }, mine, "Only mine"), el("label", { class: "check" }, agents, "From agents"), side),
    grid.node,
  );
  function pick(job) {
    const on = picked.has(job.id), full = !on && picked.size >= MOST;
    return !job.mine ? "" : { sig: [on, full].join(), make: () => el("input", { type: "checkbox", checked: on, disabled: full, "aria-label": "Compare " + job.id, onchange: event => { event.target.checked ? picked.add(job.id) : picked.delete(job.id); draw(); } }) };
  }
  function about(job) {
    const entry = job.state === "queued" && ahead.entries.get(job.id), image = job.image?.split("@")[0].replace(/^docker\.io\/(library\/)?/, "") || "";
    const text = [image, entry ? `${blocker(entry)}${entry.starts_in == null ? "" : ", likely start: " + starts(entry)}` : job.reason].filter(Boolean).join(". ");
    // Why each machine can’t take it yet, one on a line.
    const why = entry && job.reason ? job.reason.replaceAll("; ", "\n") : null;
    return { sig: text + "\n" + why, make: () => el("span", { class: "dim", "data-tip": why }, text) };
  }
  function draw() {
    const all = state.data.jobs;
    for (const id of picked) if (!all.some(job => job.id === id && job.mine)) picked.delete(id);
    if (side.hidden && picked.size) arrive(side, 8);
    side.hidden = !picked.size; side.firstChild.disabled = picked.size < 2;
    side.firstChild.textContent = picked.size < 2 ? "Tick another to compare" : `Compare ${picked.size} jobs`;
    const text = filters.text.trim().toLowerCase();
    const base = all.filter(job => (!filters.mine || job.mine) && (!filters.agents || job.agent) && (!filters.priority || job.priority === filters.priority)
      && (!text || [job.id, job.owner, job.agent?.label, job.machine, job.image, job.reason, job.command?.join(" ")].some(v => v?.toLowerCase().includes(text))));
    const value = ORDERS[filters.sort], way = filters.up ? 1 : -1;
    const rows = base.filter(groups[filters.group]).sort((a, b) => { const x = value(a), y = value(b); return (x < y ? -1 : x > y ? 1 : 0) * way || b.created - a.created; });
    grid.sorted(filters.sort, filters.up ? "ascending" : "descending");
    [...tabs.children].forEach(tab => {
      const name = tab.textContent.split(" ")[0];
      tab.setAttribute("aria-pressed", name === filters.group);
      tab.textContent = name + " " + base.filter(groups[name]).length;
    });
    count.textContent = "Everyone’s active jobs, and your own from the last 7 days";
    grid.render(rows.map(job => ({
      key: job.id,
      cells: [jobLink(job.id), stateCell(jobState(job)), senderOf(job), machineLink(job.machine) || (job.gpu_gib ? `needs ${job.gpu_gib} GB` : "any"), job.priority, moment(job.created), job.finished ? job.running_at ? dur(spent(job)) : "never ran" : since(job),
        about(job), pick(job)],
    })), all.length ? "No jobs match." : "No jobs yet.");
  }
  return { update(data) { ahead.update(data); draw(); }, destroy: ahead.destroy };
}

function logView(id, onText) {
  const box = el("pre", { id: "log", tabindex: "0", "aria-label": "Job log" });
  const find = el("input", { type: "search", "aria-label": "Filter log lines", placeholder: "filter lines" });
  const info = el("span", { class: "dim" });
  const MAX = 400_000;
  let text = "", read = "", tail = "", shown = "", offset = 0, busy = false, dead = false, ended = false, timer, pause;
  const visible = () => {
    const query = find.value.toLowerCase();
    if (!query) return shown.length > MAX ? shown.slice(shown.indexOf("\n", shown.length - MAX) + 1) : shown;
    return shown.split("\n").filter(line => line.toLowerCase().includes(query)).join("\n");
  };
  function draw() {
    const seen = visible();
    box.textContent = seen || (find.value ? "No lines match." : ended ? "Nothing was logged." : "Nothing logged yet.");
    info.textContent = find.value ? `${seen ? seen.split("\n").length : 0} matching lines`
      : shown.length > MAX ? "Showing the end of a long log. Save it to read everything." : "";
  }
  // Saving keeps the raw log. The page shows finished lines once, plus the one still being written.
  function add(part) {
    text += part; tail += part;
    const cut = tail.lastIndexOf("\n") + 1;
    read += plain(tail.slice(0, cut)); tail = tail.slice(cut);
    const last = tail.lastIndexOf("\r", tail.length - 2);
    if (last > 0) tail = tail.slice(last);
    shown = read + plain(tail);
  }
  async function pull() {
    if (busy || dead) return;
    busy = true;
    try {
      const pinned = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
      let part, grew = false;
      do {
        part = await api("GET", `jobs/${id}/log?offset=${offset}`);
        offset = part.offset; if (part.text) { add(part.text); onText(part.text); } grew ||= Boolean(part.text);
      } while (part.text && !dead && part.text.length > 500_000);
      if (dead) return;
      const over = ["done", "failed", "canceled"].includes(part.state);
      if (over !== ended) { ended = over; grew ||= !text; }
      if (grew || !box.textContent) { draw(); if (pinned) box.scrollTop = box.scrollHeight; }
      if (ended) clearInterval(timer);
    } catch (error) { if (!dead) info.textContent = error.message; } finally { busy = false; }
  }
  find.oninput = () => { clearTimeout(pause); pause = setTimeout(draw, 120); };
  timer = setInterval(() => { if (!document.hidden) pull(); }, 2000);
  pull();
  return {
    node: el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Log"), info, el("div", { class: "row end find" }, find, button("Save log", () => {
      const link = el("a", { download: id + ".log", href: URL.createObjectURL(new Blob([text])) });
      link.click(); setTimeout(() => URL.revokeObjectURL(link.href), 30000);
    }))), box),
    destroy() { dead = true; clearInterval(timer); clearTimeout(pause); },
  };
}

function spansOf(job, tries) {
  const spans = [], add = (kind, from, to, text) => spans.push({ kind, from, to, text: `${text}, ${dur(to - from)}` });
  let at = job.created;
  for (const a of tries) {
    add("queued", at, a.assigned, at === job.created ? "waited for a card" : "waited again");
    add("starting", a.assigned, a.started || a.ended, "started up on " + a.machine);
    if (a.started) add("running", a.started, a.ended, `ran on ${a.machine}, ${a.outcome}`);
    at = a.ended;
  }
  if (job.finished) { if (job.finished - at > 1) add("queued", at, job.finished, "waited, then " + job.state); return spans; }
  const end = now();
  if (job.state === "queued" || !(job.assigned >= at)) { if (job.state === "queued") add("queued", at, end, "waiting for a card"); return spans; }
  add("queued", at, job.assigned, tries.length ? "waited again" : "waited for a card");
  add("starting", job.assigned, job.running_at || end, "starting up on " + job.machine);
  if (job.running_at) add("running", job.running_at, end, "running on " + job.machine);
  return spans;
}

function detail(root, id) {
  const tag = el("span"), actions = el("div", { class: "row end acts" }), facts = el("dl", { class: "facts" }), command = el("pre"), list = factList(facts);
  const source = el("details", { hidden: true, style: { "margin-top": "20px" } }, el("summary", null, "Command"), command);
  const attempts = table([{ h: "try", cls: "num", tip: TIPS.attempt }, bare("machine"), bare("gpu"), bare("outcome"), { h: "ran", cls: "num" }, { h: "credits", cls: "num", tip: TIPS.credits }, { h: "reason", cls: "wrap", bare: true }, { h: "environment", cls: "wrap", bare: true }], { empty: "No finished attempts yet.", label: "Attempts" });
  const saves = table(["version", "saved", { h: "files", cls: "num" }, { h: "size", cls: "num" }, ""], { empty: "No checkpoints yet.", label: "Checkpoints" });
  const own = el("div"), numbers = figures(["Ran", "Waited", ["Cost", TIPS.credits], "Average load", ["Peak VRAM", TIPS.peak], ["Loss", "The last training loss printed in the job’s log, read in this browser."]]), story = timeline();
  const readings = sensors(0), quiet = el("p", { class: "void" }), pick = el("div", { class: "end" }), usage = el("section", { class: "sec", hidden: true }, el("div", { class: "head" }, el("h2", null, "On the card"), pick), quiet, readings.node);
  const curve = lines([{ label: "Training loss, read from the log", read: p => p.loss, show: v => v === 0 || v >= .001 ? String(+v.toPrecision(4)) : v.toExponential(2) }], { cls: "one", x: p => p.step, name: stepName, ends: stepName });
  const learning = el("section", { class: "sec", hidden: true }, curve.node);
  const everything = `gpu-pool get jobs/${id} ./${id}`, results = el("p", { class: "dim", hidden: true, style: { "margin-top": "20px" } }, "Get every result file: ", el("code", null, everything), " ", Object.assign(copier(() => everything), { className: "link" }));
  // Keeps its place until it is filled in. Other people's jobs have none.
  story.node.style.visibility = "hidden"; story.node.hidden = state.data.jobs.find(j => j.id === id)?.mine === false;
  root.append(el("div", { class: "head" }, el("h1", null, id), tag, actions), numbers.node, story.node,
    el("section", { class: "sec job" }, el("div", null, facts, source, results), el("div", null, usage, learning)), own);
  let full = null, wanted = null, log = null, last = "", fetching = false, dead = false, lost = false, warned = false, summary = null, tries = [], chosen = null, card = null, loss = null, measured = 0, ticket = 0, runs = "";
  const readLoss = lossReader(), ahead = watchQueue(draw);

  // Every stretch the job spent on a card, oldest first.
  function stretches(job) {
    const list = tries.filter(a => a.started).map(a => ({ key: a.attempt, machine: a.machine, start: a.started, end: a.ended }));
    if (!job.finished && job.running_at && job.machine) list.push({ key: "now", machine: job.machine, start: job.running_at, end: null });
    return list;
  }
  async function measure(job) {
    const list = stretches(job), run = list.find(r => r.key === chosen) || list.at(-1);
    const sig = list.map(r => r.key + r.machine).join();
    if (sig !== runs) { runs = sig; pick.replaceChildren(...(list.length > 1 ? [choice("Attempt", list.slice(-5).map(r => [r.key, r.key === "now" ? "now" : "try " + r.key]), run.key, key => { chosen = key; measured = 0; measure(current()); })] : [])); }
    usage.hidden = !run;
    if (!run || Date.now() - measured < 15000) return;
    measured = run.end ? Infinity : Date.now();
    const mine = ++ticket, end = run.end || now();
    const note = text => { card = null; quiet.textContent = text; quiet.hidden = false; readings.node.hidden = true; draw(); };
    if (end < now() - 7 * 86400) return note("Sensor readings are kept for 7 days.");
    try {
      const report = await api("GET", `machines/${encodeURIComponent(run.machine)}/sensors?start=${Math.min(run.start, end - 30)}&end=${end}`);
      if (dead || mine !== ticket) return;
      if (!hasReadings(report)) return note(end - run.start < 60 && !run.end ? "The first readings take up to a minute." : `${run.machine} shared no sensor readings during this run.`);
      quiet.hidden = true; readings.node.hidden = false; readings.set(report);
      const read = key => report.points.map(p => p[key]).filter(v => v != null), loads = read("utilization_pct"), held = read("used_vram_mib");
      card = { load: loads.length ? loads.reduce((a, b) => a + b, 0) / loads.length : null, vram: held.length ? Math.max(...held) / 1024 : null };
      draw();
    } catch (error) { if (!dead && mine === ticket) note(error.status === 404 ? `${run.machine} is no longer in the pool.` : "Readings didn’t load: " + error.message); }
  }
  function learn(text) {
    const points = readLoss(text);
    if (!points || points.length < 2) return;
    loss = points; learning.hidden = false;
    curve.set({ start: points[0].step, end: points.at(-1).step, step: 0, points: thin(points) });
    draw();
  }
  const current = () => ({ ...full, ...state.data.jobs.find(j => j.id === id) });
  function totals(job) {
    const live = !job.finished && job.running_at, on = live && state.data.machines.find(m => m.name === job.machine), free = on && on.owner === job.owner;
    const ran = tries.reduce((n, a) => n + (a.started ? a.ended - a.started : 0), 0) + (live ? now() - job.running_at : 0);
    const lent = !on && tries.length > 0 && tries.every(a => a.lender === job.owner);
    const spent = tries.reduce((n, a) => n + (a.lender === job.owner ? 0 : a.credits || 0), 0) + (on && !free ? on.credits_per_hour * (now() - job.running_at) / 3600 : 0);
    const spans = full ? spansOf(job, tries) : [], waited = full ? spans.filter(s => s.kind === "queued").reduce((n, s) => n + s.to - s.from, 0) : job.state === "queued" ? now() - job.created : null;
    const hidden = job.mine === false, entry = job.state === "queued" ? ahead.entries.get(id) : null;
    numbers.set([
      [ran ? dur(ran) : job.finished && !full ? "n/a" : "not yet", job.max_hours ? `limit ${limit(job.max_hours)} a try` : ""],
      [waited == null ? "n/a" : dur(waited), entry ? "starts in: " + starts(entry) : job.interruptions ? "interruptions included" : "before a card"],
      [hidden && !on ? "n/a" : free || lent ? "free" : credits(spent), lent ? "on its owner’s card" : on ? free ? "on its owner’s card" : `${round(on.credits_per_hour)} credits an hour` : "credits"],
      [card?.load == null ? "n/a" : Math.round(card.load) + "%", card?.load == null ? "no readings" : "over this try"],
      [card?.vram == null ? "n/a" : round(card.vram) + " GB", job.gpu_gib ? `asked for ${job.gpu_gib} GB` : "no minimum asked"],
      loss ? [String(+loss.at(-1).loss.toPrecision(4)), `lowest ${+loss.reduce((low, p) => Math.min(low, p.loss), Infinity).toPrecision(4)}`] : ["n/a", hidden ? "log is private" : "none in the log"],
    ]);
    if (spans.length) { story.node.hidden = false; story.node.style.visibility = ""; story.set(spans, !job.finished); }
    return entry;
  }

  async function load() {
    if (fetching) return;
    fetching = true;
    const before = current(), at = before.state && mark(before);
    try {
      const [job, attempted, points, settings] = await Promise.all([api("GET", "jobs/" + id), api("GET", `jobs/${id}/attempts`), api("GET", `jobs/${id}/checkpoints`), wanted || api("GET", `jobs/${id}/settings`)]);
      if (dead) return;
      full = job; tries = attempted; wanted = settings; warned = false; last = at || mark(current());
      if (!log) {
        log = logView(id, learn);
        own.append(log.node, el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Attempts")), attempts.node),
          el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Checkpoints")), saves.node));
      }
      attempts.render(attempted.map(a => ({ key: a.attempt, cells: [a.attempt, machineLink(a.machine), gpuName(a.gpu), stateCell(a.outcome), dur(a.ended - (a.started || a.assigned)), a.lender === job.owner ? "free" : a.credits ? credits(a.credits) : "", a.reason,
        { sig: "env", make: () => el("details", null, el("summary", null, "driver " + (a.driver || "unknown")), el("dl", { class: "facts" },
          [["VRAM", a.gpu_gib && a.gpu_gib + " GB"], ["Compute", a.compute_capability], ["Backend", a.backend], ["Helper", a.helper_version], ["Image digest", a.image_digest], ["Image ID", a.image_id]]
            .flatMap(([k, v]) => [el("dt", null, k), el("dd", null, v || "unknown")]))) }] })));
      const open = job.finished || job.state === "queued";
      saves.render(points.map(c => ({ key: c.generation, cells: [c.generation, moment(c.created), c.files, bytes(c.bytes), c.generation === "previous" && open ? { sig: "restore", make: () => button("Restore", async () => {
        if (!await ask("Restore the previous checkpoint? It replaces the current results.", "Restore it")) return;
        await api("POST", `jobs/${id}/checkpoints`, { generation: "previous" }); say("Checkpoint restored"); await load();
      }) } : ""] })));
      draw();
    } catch (error) {
      if (dead) return;
      if ([403, 404].includes(error.status) && !state.data.jobs.some(j => j.id === id)) { lost = true; facts.replaceChildren(el("dt", null, "Not found"), el("dd", null, "This job isn’t yours, or it’s older than the pool keeps.")); }
      // The next poll tries again.
      else if (!warned) { warned = true; say("The job didn’t load fully: " + error.message, "bad"); }
    } finally { fetching = false; }
  }

  const mark = job => [jobState(job), job.interruptions, job.machine].join();
  function draw() {
    const job = current(), listed = state.data.jobs.find(j => j.id === id);
    if (listed) summary = listed;
    else if (summary?.mine === false && !full && !dead) {
      dead = true;
      root.replaceChildren(el("h1", null, id), el("p", { class: "note" }, "This job has ended. Only its owner can see the result. "), el("a", { href: "#/jobs" }, "All jobs"));
      return;
    }
    if (dead) return;
    if (!job.state) { if (!lost) load(); return; }
    const entry = totals(job);
    const label = jobState(job);
    showState(tag, label);
    const rows = [
      ["Owner", { href: "#/people/" + job.owner, text: job.owner }],
      ["Sent by", job.agent && { href: "#/agents", text: job.agent.label }],
      ["Machine", job.machine && { href: "#/machines/" + job.machine, text: job.machine }],
      ["Image", job.image],
      ["Asked for", [job.gpu_gib ? job.gpu_gib + " GB VRAM" : "any GPU", full && `${full.memory_gib} GB RAM`, full && `${full.cpus} CPUs`, full && `up to ${limit(full.max_hours)}`, job.priority + " priority"].filter(Boolean).join(", "), TIPS.priority],
      ["Runs on", wanted?.machine && !job.machine && `only ${wanted.machine}`],
      ["Card limits", wanted && [wanted.gpu_name, wanted.min_compute && "CUDA compute " + wanted.min_compute + " or newer", wanted.min_driver && "driver " + wanted.min_driver + " or newer", wanted.fastest && "fastest card first", wanted.prefer_idle && "a free card before its own"].filter(Boolean).join(", ")],
      ["Inputs", wanted?.inputs?.join(", ")],
      ["Environment", wanted && envText(wanted)],
      ["Runs after", wanted?.after && { href: "#/jobs/" + wanted.after, text: wanted.after }, TIPS.after],
      ["Submitted", when(job.created), null, exact(job.created)],
      ["Likely start", entry && starts(entry), TIPS.likely],
      ["Waiting for", entry && blocker(entry)],
      ["Place in line", entry && `${entry.place} of ${ahead.entries.size}`, TIPS.place],
      ["Interrupted", job.interruptions ? job.interruptions + (job.interruptions === 1 ? " time" : " times") : "", TIPS.interrupted],
      ["Exit status", job.finished && job.exit_code != null ? String(job.exit_code) : ""],
      ["Note", job.reason],
    ];
    list(rows);
    if (job.command?.length) {
      source.hidden = false;
      command.textContent = shellText(job.command);
    }
    const sig = [job.finished, job.mine, Boolean(full)].join();
    if (actions.dataset.sig !== sig) {
      actions.dataset.sig = sig;
      actions.replaceChildren(...[
        full && el("a", { href: "#/files/jobs/" + id }, "Results"),
        full && el("a", { href: "#/run/job/" + id }, "Edit and run"),
        full && copier(() => brief(current()), "Copy for an agent"),
        full && !state.data.me.agent && el("a", { href: "#/automate/" + id }, "Schedule"),
        full && job.finished && button("Run again", async () => { const made = await api("POST", `jobs/${id}/rerun`, {}); say("Submitted " + made.id); await refresh(); location.hash = "#/jobs/" + made.id; }),
        !job.finished && (job.mine || state.data.me.admin) && button("Cancel job", async () => {
          if (await ask(`Cancel ${id}? Anything after its last checkpoint is lost.`, "Cancel job", "Keep running")) { await api("DELETE", "jobs/" + id); say("Canceling " + id); await refresh(); }
        }),
      ].filter(Boolean));
    }
    document.title = `${label} · ${id} · ${$("brand").textContent}`;
    results.hidden = !(full && job.finished && tries.length);
    if (job.mine !== false && !fetching && mark(job) !== last) { if (!job.finished) chosen = null; measured = 0; load(); }
    measure(job);
  }
  // The hub shares only the summary of other people's jobs.
  if (state.data.jobs.find(j => j.id === id)?.mine !== false) load();
  return { update(data) { ahead.update(data); draw(); }, destroy() { dead = true; ahead.destroy(); log?.destroy(); } };
}

export default { mount: (root, [id, ...rest]) => id === "agents" ? (filters.agents = true, filters.group = "all", list(root)) : id === "compare" ? compare(root, rest) : id ? detail(root, id) : list(root) };
