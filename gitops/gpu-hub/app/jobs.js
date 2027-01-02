import { ago, api, ask, button, bytes, dur, el, gpuName, jobState, now, refresh, say, stateCell, stateTag, state, table, when } from "/core.js";
import { bare, jobLink, machineLink, since } from "/overview.js";

const groups = {
  all: () => true,
  active: job => !job.finished,
  done: job => job.state === "done",
  failed: job => job.state === "failed",
  canceled: job => job.state === "canceled",
};
const filters = { group: "all", text: "", mine: false, priority: "" };

function list(root) {
  const count = el("span", { class: "dim" });
  const grid = table(["job", bare("state"), bare("owner"), bare("machine"), bare("priority"), { h: "time", cls: "num", bare: true }, { h: "what", cls: "wrap", bare: true }], { label: "Jobs", cls: "long" });
  const tabs = el("div", { class: "tabs", role: "group", "aria-label": "State" }, Object.keys(groups).map(name =>
    el("button", { type: "button", onclick: () => { filters.group = name; draw(); } }, name)));
  const search = el("input", { type: "search", "aria-label": "Search jobs", placeholder: "id, owner, machine, image", value: filters.text, oninput: () => { filters.text = search.value; draw(); } });
  const priority = el("select", { "aria-label": "Priority", onchange: () => { filters.priority = priority.value; draw(); } },
    [["", "any priority"], ["low", "low"], ["normal", "normal"], ["high", "high"]].map(([v, t]) => el("option", { value: v }, t)));
  priority.value = filters.priority;
  const mine = el("input", { type: "checkbox", onchange: () => { filters.mine = mine.checked; draw(); } });
  mine.checked = filters.mine;
  root.append(
    el("div", { class: "head" }, el("h1", null, "Jobs"), count, el("a", { class: "main end", href: "#/run" }, "Run a job")),
    el("div", { class: "row filters" }, tabs, search, priority, el("label", { class: "check" }, mine, "Only mine")),
    grid.node,
  );
  function draw() {
    const all = state.data.jobs;
    const text = filters.text.trim().toLowerCase();
    const base = all.filter(job => (!filters.mine || job.mine) && (!filters.priority || job.priority === filters.priority)
      && (!text || [job.id, job.owner, job.machine, job.image, job.reason, job.command?.join(" ")].some(v => v?.toLowerCase().includes(text))));
    const rows = base.filter(groups[filters.group]);
    [...tabs.children].forEach(tab => {
      const name = tab.textContent.split(" ")[0];
      tab.setAttribute("aria-pressed", name === filters.group);
      tab.textContent = name + " " + base.filter(groups[name]).length;
    });
    count.textContent = "Everyone’s active jobs, and your own from the last 7 days";
    grid.render(rows.map(job => ({
      key: job.id,
      cells: [jobLink(job.id), stateCell(jobState(job)), job.owner, machineLink(job.machine) || (job.gpu_gib ? `needs ${job.gpu_gib} GB` : "any"), job.priority, since(job),
        { sig: [job.image, job.reason].join(), make: () => el("span", { class: "dim" }, job.image?.split("@")[0].replace(/^docker\.io\/(library\/)?/, "") || "", job.reason ? (job.image ? ". " : "") + job.reason : "") }],
    })), all.length ? "No jobs match." : "No jobs yet.");
  }
  return { update: draw };
}

function logView(id) {
  const box = el("pre", { id: "log", tabindex: "0", "aria-label": "Job log" });
  const find = el("input", { type: "search", "aria-label": "Filter log lines", placeholder: "filter lines" });
  const info = el("span", { class: "dim" });
  const MAX = 400_000;
  let text = "", offset = 0, busy = false, dead = false, ended = false, timer, pause;
  const visible = () => {
    const query = find.value.toLowerCase();
    if (!query) return text.length > MAX ? text.slice(text.indexOf("\n", text.length - MAX) + 1) : text;
    return text.split("\n").filter(line => line.toLowerCase().includes(query)).join("\n");
  };
  function draw() {
    const shown = visible();
    box.textContent = shown || (find.value ? "No lines match." : ended ? "Nothing was logged." : "Nothing logged yet.");
    info.textContent = find.value ? `${shown ? shown.split("\n").length : 0} matching lines`
      : text.length > MAX ? "Showing the end of a long log. Save it to read everything." : "";
  }
  async function pull() {
    if (busy || dead) return;
    busy = true;
    try {
      const pinned = box.scrollTop + box.clientHeight >= box.scrollHeight - 24;
      let part, grew = false;
      do {
        part = await api("GET", `jobs/${id}/log?offset=${offset}`);
        offset = part.offset; text += part.text; grew ||= Boolean(part.text);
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

function detail(root, id) {
  const tag = el("span"), actions = el("div", { class: "row end acts" }), facts = el("dl", { class: "facts" }), command = el("pre");
  const source = el("details", { hidden: true, style: { "margin-top": "20px" } }, el("summary", null, "Command"), command);
  const attempts = table([{ h: "try", cls: "num" }, bare("machine"), bare("gpu"), bare("outcome"), { h: "ran", cls: "num" }, { h: "reason", cls: "wrap", bare: true }, { h: "environment", cls: "wrap", bare: true }], { empty: "No finished attempts yet.", label: "Attempts" });
  const saves = table(["version", "saved", { h: "files", cls: "num" }, { h: "size", cls: "num" }, ""], { empty: "No checkpoints yet.", label: "Checkpoints" });
  const own = el("div");
  root.append(el("div", { class: "head" }, el("h1", null, id), tag, actions), facts, source, own);
  let full = null, log = null, last = "", fetching = false, dead = false;

  async function load() {
    if (fetching) return;
    fetching = true;
    try {
      const [job, tries, points] = await Promise.all([api("GET", "jobs/" + id), api("GET", `jobs/${id}/attempts`), api("GET", `jobs/${id}/checkpoints`)]);
      if (dead) return;
      full = job;
      if (!log) {
        log = logView(id);
        own.append(log.node, el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Attempts")), attempts.node),
          el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Checkpoints")), saves.node));
      }
      attempts.render(tries.map(a => ({ key: a.attempt, cells: [a.attempt, machineLink(a.machine), gpuName(a.gpu), stateCell(a.outcome), dur(a.ended - (a.started || a.assigned)), a.reason,
        { sig: "env", make: () => el("details", null, el("summary", null, "driver " + (a.driver || "unknown")), el("dl", { class: "facts" },
          [["VRAM", a.gpu_gib && a.gpu_gib + " GiB"], ["Compute", a.compute_capability], ["Backend", a.backend], ["Helper", a.helper_version], ["Image digest", a.image_digest], ["Image ID", a.image_id]]
            .flatMap(([k, v]) => [el("dt", null, k), el("dd", null, v || "unknown")]))) }] })));
      const open = job.finished || job.state === "queued";
      saves.render(points.map(c => ({ key: c.generation, cells: [c.generation, ago(c.created), c.files, bytes(c.bytes), c.generation === "previous" && open ? { sig: "restore", make: () => button("Restore", async () => {
        if (!await ask("Restore the previous checkpoint? It replaces the current results.", "Restore it")) return;
        await api("POST", `jobs/${id}/checkpoints`, { generation: "previous" }); say("Checkpoint restored"); await load();
      }) } : ""] })));
      draw();
    } catch (error) {
      if (!dead && !state.data.jobs.some(j => j.id === id)) facts.replaceChildren(el("dt", null, "Not found"), el("dd", null, "This job isn’t yours, or it’s older than the pool keeps."));
      else if (!dead && error.status !== 404) say(error.message, "bad");
    } finally { fetching = false; }
  }

  function draw() {
    const seen = state.data.jobs.find(j => j.id === id);
    const job = { ...full, ...seen };
    if (!job.state) return;
    const label = jobState(job);
    tag.replaceChildren(stateTag(label));
    const rows = [
      ["Owner", job.owner],
      ["Machine", job.machine && el("a", { href: "#/machines/" + job.machine }, job.machine)],
      ["Image", job.image],
      ["Asked for", [job.gpu_gib ? job.gpu_gib + " GB VRAM" : "any GPU", full && `${full.memory_gib} GB RAM`, full && `${full.cpus} CPUs`, full && `up to ${full.max_hours} h`, job.priority + " priority"].filter(Boolean).join(", ")],
      ["Submitted", when(job.created)],
      [job.finished ? "Ran for" : "Running for", job.running_at && dur((job.finished || now()) - job.running_at)],
      ["Interrupted", job.interruptions ? job.interruptions + (job.interruptions === 1 ? " time" : " times") : ""],
      ["Exit status", job.finished && job.exit_code != null ? String(job.exit_code) : ""],
      ["Note", job.reason],
    ].filter(([, v]) => v);
    facts.replaceChildren(...rows.flatMap(([k, v]) => [el("dt", null, k), el("dd", null, v)]));
    if (job.command?.length) {
      source.hidden = false;
      command.textContent = job.command[0] === "sh" && job.command[1] === "-c" ? job.command.slice(2).join(" ") : job.command.join(" ");
    }
    const sig = [job.finished, job.mine, Boolean(full)].join();
    if (actions.dataset.sig !== sig) {
      actions.dataset.sig = sig;
      actions.replaceChildren(...[
        full && el("a", { href: "#/files/jobs/" + id }, "Results"),
        full && job.finished && button("Run again", async () => { const made = await api("POST", `jobs/${id}/rerun`, {}); say("Submitted " + made.id); await refresh(); location.hash = "#/jobs/" + made.id; }),
        !job.finished && (job.mine || state.data.me.admin) && button("Cancel job", async () => {
          if (await ask(`Cancel ${id}? Anything after its last checkpoint is lost.`, "Cancel job", "Keep running")) { await api("DELETE", "jobs/" + id); say("Canceling " + id); await refresh(); }
        }),
      ].filter(Boolean));
    }
    const next = [label, job.interruptions, job.machine].join();
    if (job.mine !== false && next !== last) { last = next; load(); }
  }
  // The hub shares only the summary of other people's jobs.
  if (state.data.jobs.find(j => j.id === id)?.mine !== false) load();
  return { update: draw, destroy() { dead = true; log?.destroy(); } };
}

export default { mount: (root, [id]) => id ? detail(root, id) : list(root) };
