// The command palette, on Ctrl K: navigation, lookups and job control.
import { $, api, ask, bytes, credits, dur, el, gpuName, jobState, now, refresh, say, state } from "/core.js";

const past = [];
let back = 0, picked = 0, options = [];

export function startShell({ logout, pages }) {
  const input = $("cmd"), out = $("out");
  const go = hash => { location.hash = hash; };
  const jobs = test => () => state.data.jobs.filter(test).map(j => [j.id, `${jobState(j)}, ${j.owner}${j.machine ? " on " + j.machine : ""}`]);
  const machines = () => state.data.machines.map(m => [m.name, `${m.state}, ${gpuName(m.gpu)}`]);
  const need = (id, list, what) => { if (!list().some(([name]) => name === id)) throw new Error(id ? `No ${what} called ${id}` : `Name a ${what}`); };

  const commands = {
    open: { help: "show a job", args: jobs(() => true), run: id => { if (!id) throw new Error("Name a job"); go("#/jobs/" + id); } },
    cancel: { help: "stop one of your jobs", args: jobs(j => !j.finished && (j.mine || state.data.me.admin)), async run(id) {
      need(id, commands.cancel.args, "active job of yours");
      if (!await ask(`Cancel ${id}? Anything after its last checkpoint is lost.`, "Cancel job", "Keep running")) return;
      await api("DELETE", "jobs/" + id); say("Canceling " + id); refresh();
    } },
    rerun: { help: "submit a finished job again", args: jobs(j => j.finished && j.mine), async run(id) {
      need(id, commands.rerun.args, "finished job of yours");
      const made = await api("POST", `jobs/${id}/rerun`, {}); say("Submitted " + made.id); await refresh(); go("#/jobs/" + made.id);
    } },
    edit: { help: "change a job of yours and run it again", args: jobs(j => j.mine), run: id => { need(id, commands.edit.args, "job of yours"); go("#/run/job/" + id); } },
    compare: { help: "put two to four of your jobs side by side", usage: "compare ID ID", args: jobs(j => j.mine), run(...ids) { ids.forEach(id => need(id, commands.compare.args, "job of yours")); if (ids.length < 2) throw new Error("Name two to four jobs"); go("#/jobs/compare/" + ids.join("/")); } },
    gpu: { help: "show a machine", args: machines, run: name => { need(name, machines, "machine"); go("#/machines/" + name); } },
    member: { help: "show a member", args: () => state.data.people.map(p => [p.name, `balance ${credits(p.balance)}`]), run: name => { need(name, commands.member.args, "member"); go("#/people/" + name); } },
    fit: { help: "where would a job of this many GB fit?", usage: "fit 12", async run(size) {
      const gib = Number(size || 0);
      if (!Number.isInteger(gib) || gib < 0) throw new Error("Give VRAM in whole GB, like fit 12");
      const plan = await api("POST", "plan", { gpu_gib: gib });
      const wait = plan.estimated_wait_seconds;
      print(plan.machines.map(m => [m.name, `${gpuName(m.gpu)}, ${m.reason || (m.interrupts ? "would interrupt other work" : "fits now")}`]),
        wait == null ? "Not enough recent jobs to estimate a wait." : wait === 0 ? "No wait." : `About ${dur(wait)} of waiting.`);
    } },
    top: { help: "who used and lent the most this week", run() {
      const names = Object.keys({ ...state.data.week.used, ...state.data.week.lent });
      const { used, lent } = state.data.week;
      print(names.sort((a, b) => (used[b] || 0) - (used[a] || 0)).map(n => [n, `used ${credits(used[n] || 0)}, lent ${credits(lent[n] || 0)}`]));
    } },
    status: { help: "the pool in a few lines", run() {
      const { machines: m, jobs: j, me } = state.data;
      print([["cards", `${m.filter(x => x.state === "free").length} free of ${m.length}`],
        ["running", j.filter(x => ["running", "starting"].includes(x.state)).map(x => `${x.id} on ${x.machine} (${x.running_at ? dur(now() - x.running_at) : "starting"})`).join(", ") || "nothing"],
        ["queued", String(j.filter(x => x.state === "queued").length)], ["your files", `${bytes(me.used_bytes)} of ${bytes(me.quota_bytes)}`]]);
    } },
    logout: { help: "forget the key in this browser", run: () => logout() },
    help: { help: "list commands", run: () => print([...pages.map(([name]) => [name, "go to this page"]), ...Object.entries(commands).map(([name, c]) => [c.usage || name + (c.args ? " …" : ""), c.help])], "Ctrl K opens this from anywhere. Tab completes, arrow up recalls.") },
  };
  for (const [name, hash] of pages) commands[name] ||= { help: "go to this page", page: true, run: () => go("#/" + hash) };

  let printed = false;
  function print(rows, foot) {
    options = []; printed = true;
    out.replaceChildren(el("div", { class: "hint" }, rows.flatMap(([a, b]) => [el("span", { style: { color: "var(--ink)" } }, a), el("span", null, b)])), ...(foot ? [el("p", { class: "note" }, foot)] : []));
    out.hidden = false; out.scrollTop = 0;
  }
  const clear = () => { out.hidden = true; options = []; };
  const close = () => { options = []; $("shell").hidden = true; input.value = ""; before?.focus?.({ preventScroll: true }); before = null; };
  let before = null;
  const open = () => { if (!state.data || !$("shell").hidden) return; before = document.activeElement; $("shell").hidden = false; input.focus(); suggest(); };

  function suggest() {
    const words = input.value.trimStart().split(/\s+/);
    const command = commands[words[0]];
    options = !input.value.trim() ? [...pages.map(([name]) => name), "fit", "top", "status", "help"].map(name => [name, commands[name].help])
      : words.length === 1 ? Object.entries(commands).filter(([name]) => name.startsWith(words[0])).map(([name, c]) => [name, c.help])
        : words.length === 2 && command?.args ? command.args().filter(([id]) => id.startsWith(words[1])).slice(0, 12).map(([id, text]) => [words[0] + " " + id, text]) : [];
    picked = 0;
    if (options.length) draw(); else clear();
  }
  function draw() {
    out.replaceChildren(...options.map(([name, text], i) => el("button", {
      type: "button", class: "pick", tabindex: "-1", "aria-selected": String(i === picked),
      onmousedown: event => event.preventDefault(), onclick: () => { input.value = name; submit(); },
    }, el("b", null, name), el("span", { class: "clip" }, text))));
    out.hidden = false;
    out.children[picked]?.scrollIntoView({ block: "nearest" });
  }

  async function submit() {
    let line = input.value.trim();
    if (!state.data || (!line && !options.length)) return;
    const [typed] = line.split(/\s+/);
    if (options.length && (!line || !commands[typed] || line.includes(" "))) line = options[picked][0];
    const [name, ...args] = line.split(/\s+/);
    if (past.at(-1) !== line) past.push(line);
    back = past.length; input.value = ""; printed = false;
    const command = commands[name];
    if (!command) { clear(); say(`No command called ${name}. Try help.`, "bad"); return; }
    try {
      // The list goes at once when the command takes time, and with the palette when it doesn't.
      const work = command.run(...args);
      if (work) clear();
      await work;
      if (!printed) close();
    } catch (error) { clear(); say(error.message, "bad"); }
  }

  $("prompt").addEventListener("submit", event => { event.preventDefault(); submit(); });
  input.addEventListener("input", suggest);
  input.addEventListener("keydown", event => {
    const step = { ArrowUp: -1, ArrowDown: 1 }[event.key];
    if (event.key === "Tab") event.preventDefault();
    if (event.key === "Tab" && options.length) {
      const [name] = options[picked];
      input.value = name + (commands[name]?.args ? " " : ""); suggest();
    } else if (event.key === "Escape") close();
    else if (step) {
      event.preventDefault();
      if (options.length) { picked = (picked + step + options.length) % options.length; draw(); }
      else if (past.length) { back = Math.max(0, Math.min(past.length, back + step)); input.value = past[back] || ""; }
    }
  });
  $("shell").addEventListener("mousedown", event => { if (event.target === $("shell")) close(); });
  $("find").addEventListener("click", open);
  addEventListener("hashchange", close);
  addEventListener("keydown", event => {
    const typing = event.target.closest?.("input,textarea,select,dialog,[contenteditable]");
    if ((event.key === "k" && (event.ctrlKey || event.metaKey)) || (event.key === "/" && !typing)) { event.preventDefault(); open(); }
    else if (event.key === "Escape" && !typing) close();
  });
}
