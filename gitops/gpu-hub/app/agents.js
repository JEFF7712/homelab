// The AI agents that work for a person: what each one did, its key, and how to connect another.
import { $, api, credits, el, exact, field, gauge, jobState, moment, now, refresh, round, state, stateCell, table, trend } from "/core.js";
import { choice, figures } from "/charts.js";
import { shellText } from "/compare.js";
import { jobLink, bare } from "/overview.js";
import { TIPS } from "/tips.js";
import { copier, danger, dim, form, input, num, number, opener, reveal } from "/transfer.js";

const view = { hours: 168, tool: "claude" };
const PERIOD = { 24: "last 24 hours", 168: "last 7 days", 720: "last 30 days" };
const ASKS = [
  "Train this model on the GPU pool. It needs about 12 GB of VRAM. Save checkpoints, and bring the best one back.",
  "Run this benchmark on every kind of card in the GPU pool and put the results in a table.",
  "Render frames 1 to 40 as an array on the GPU pool at low priority, then check none are missing.",
];
const step = (title, ...rest) => el("li", null, el("b", null, title), rest);
const code = text => el("div", { class: "code" }, el("pre", { tabindex: "0" }, text), copier(() => text));
const share = (part, whole) => whole ? Math.round(100 * part / whole) + "%" : "";

// What an agent needs to pick a job up. It fetches the log itself, so nothing a job printed is passed on as instructions.
export function brief(job) {
  const ended = Boolean(job.finished), bad = job.state === "failed";
  const ask = bad ? "It failed. Find out why, fix it and run it again." : job.state === "canceled" ? "It was canceled. Check how far it got and tell me whether to run it again." : ended ? "It is done. Fetch the results, check them and tell me what they show." : "Watch it, and tell me when it ends and how it went. If it fails, find out why.";
  return [`Look at job ${job.id} on the GPU pool (${location.origin}). ${ask}`, "",
    `State: ${jobState(job)}${job.exit_code != null && ended ? ", exit status " + job.exit_code : ""}${job.reason ? " (" + job.reason + ")" : ""}`,
    job.machine && `Machine: ${job.machine}`, job.image && `Image: ${job.image}`, job.command?.length && `Command: ${shellText(job.command)}`, "",
    "Useful commands:", `  gpu-pool inspect ${job.id} --json`, `  gpu-pool logs ${job.id}`, ended ? `  gpu-pool get jobs/${job.id} ./${job.id}` : `  gpu-pool wait ${job.id} --json`, "",
    `How the pool works: ${location.origin}/agents.md`].filter(line => line === "" || line).join("\n");
}

function guide(demo, arrival) {
  // The demo has no hub to install from, so it shows a made-up address.
  const home = demo ? "https://pool.example" : location.origin;
  const skill = folder => `mkdir -p ${folder}/gpu-pool\ncurl -fsSL ${home}/skill.md -o ${folder}/gpu-pool/SKILL.md`;
  const TOOLS = {
    claude: ["Claude Code", () => [dim("This adds a skill, which Claude Code picks up when you mention the pool."), code(skill("~/.claude/skills"))]],
    codex: ["Codex", () => [dim("This adds a skill, which Codex picks up when you mention the pool."), code(skill("~/.agents/skills"))]],
    other: ["Another agent", () => [dim("Paste this into its instructions file, or into the chat."), code(`To run GPU work, use the gpu-pool command. Read ${home}/agents.md first and follow it. If gpu-pool status says there is no key, ask me to run gpu-pool login.`)]],
  };
  const body = el("div"), pick = choice("Agent", Object.entries(TOOLS).map(([key, [name]]) => [key, name]), view.tool, key => { view.tool = key; draw(); });
  const draw = () => body.replaceChildren(...TOOLS[view.tool][1]());
  draw();
  const prompt = `Read ${home}/setup.md and follow it to set up the GPU pool for me.`;
  return [
    step("Give your agent this prompt", dim("It installs the command and a skill, then runs a small test job. It asks before it installs anything."),
      el("div", { class: "code prompt" }, el("pre", { tabindex: "0" }, prompt), Object.assign(copier(() => prompt, "Copy prompt"), { className: "main" })),
      el("details", null, el("summary", null, "Set it up by hand"), el("div", { class: "hand" },
        code(`mkdir -p ~/.local/bin\ncurl -fsSL ${home}/gpu-pool -o ~/.local/bin/gpu-pool\nchmod +x ~/.local/bin/gpu-pool`), pick, body))),
    step("Sign in when it asks", dim("Run this in your own terminal and paste the key there. Keep the key out of the chat, which the agent’s provider may store."), code(`~/.local/bin/gpu-pool login${demo ? " --url " + home : ""}`)),
    step("Ask for something", arrival, el("ul", { class: "asks" }, ASKS.map(text => el("li", null, el("span", null, text), copier(() => text))))),
  ];
}

function mount(root) {
  const { me } = state.data, demo = Boolean($("demo-tag"));
  const count = el("span", { class: "dim" }), fault = el("p", { class: "note", hidden: true });
  const numbers = figures(["Working now", "Jobs", "Succeeded", "GPU hours", ["Credits", TIPS.credits]]);
  const team = table(["agent", bare("now"), num("jobs"), num("succeeded"), num("GPU hours"), { h: "trend", cls: "num late" }, { h: "last seen", cls: "num mid" }, { h: "files", cls: "mid", tip: "An agent with its own files can’t see your other jobs and files." }, { h: "key expires", cls: "num mid" }, num("")], { label: "Your agents", empty: "No agents yet. Connect one below." });
  const work = table(["job", bare("state"), bare("agent"), { h: "submitted", cls: "num", bare: true }, { h: "what", cls: "wrap", bare: true }], { label: "Jobs from agents", empty: "No agent has sent a job in the last 7 days." });
  const fresh = reveal(), arrival = el("p", { class: "dim", role: "status" }, "Your agent shows up here once it has signed in.");
  let waiting = null;
  const make = form("Create key", [
    field("Name", input("label", { maxlength: "40", placeholder: "claude on my laptop" }), "half"),
    field("Files and jobs", el("select", { name: "scope" }, new Option("Only its own", "isolated"), new Option("All of mine", "personal"))),
    field("Valid for, days", number("days", 90, 1, 365, 1)),
  ], async values => {
    fresh.show(`Key for ${values.label.trim()}. Copy it now, it won’t be shown again. You need it in step 3.`, (await api("POST", "keys", { ...values, days: Number(values.days) })).key);
    await refresh();
    waiting = state.data.me.keys.filter(key => key.agent && key.label === values.label.trim()).sort((a, b) => b.created - a.created)[0]?.id;
  });
  const connect = el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Connect an agent")),
    el("ol", { class: "steps" }, step("Make it a key", dim("One per agent, so you can see what each did and cut one off. Agents submit jobs as you, but can’t invite people, lend machines or make keys."), make, fresh.node), guide(demo, arrival)),
    demo && dim("This demo has nothing to install, so the address is made up. A real pool shows its own."));
  const toggle = opener("Connect an agent", connect, "main");
  root.append(el("div", { class: "head" }, el("h1", null, "Agents"), count, el("div", { class: "row end" }, choice("Period", [[24, "24h"], [168, "7d"], [720, "30d"]], view.hours, hours => { view.hours = hours; load(); }), !me.agent && toggle)),
    numbers.node, fault, el("section", { class: "sec" }, team.node), !me.agent && connect,
    el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "Latest jobs"), el("a", { class: "dim end", href: "#/jobs/agents" }, "All agent jobs")), work.node));
  // With nobody connected yet, the way to connect one is the page.
  if (!me.agent && !me.keys.some(key => key.agent)) { connect.hidden = false; toggle.hidden = true; }

  let report = null, serial = 0, dead = false;
  async function load() {
    const ticket = ++serial;
    try { const next = await api("GET", "agents?hours=" + view.hours); if (!dead && ticket === serial) { report = next; fault.hidden = true; draw(); } }
    catch (error) { if (!dead && ticket === serial) { fault.hidden = false; fault.textContent = "Agent activity didn’t load: " + error.message; } }
  }
  function draw() {
    const { jobs, me } = state.data, made = me.keys.find(key => key.id === waiting);
    if (made) {
      const text = made.last_used ? `${made.label} is connected.` : `Waiting for ${made.label} to sign in.`;
      if (arrival.textContent !== text) { arrival.textContent = text; arrival.className = made.last_used ? "here" : "dim"; }
    }
    const sent = jobs.filter(j => j.agent), busy = id => sent.filter(j => j.agent.id === id && !j.finished);
    work.render(sent.slice(0, 8).map(j => ({ key: j.id, cells: [jobLink(j.id), stateCell(jobState(j)), j.agent.label, moment(j.created), { sig: j.command?.join() || "", make: () => el("span", { class: "dim" }, shellText(j.command || [])) }] })));
    if (!report) return;
    const keys = new Map(me.keys.map(key => [key.id, key])), all = report.keys, bots = all.filter(k => k.id !== "you");
    const total = (list, read) => list.reduce((n, k) => n + read(k), 0), jobsOf = k => k.submitted, ended = k => k.done + k.failed;
    const active = sent.filter(j => !j.finished), running = active.filter(j => j.state !== "queued").length, known = bots.filter(k => k.id !== "revoked").length;
    count.textContent = `${known} connected, ${PERIOD[report.hours]}`;
    const did = total(bots, jobsOf), every = total(all, jobsOf), ok = total(bots, k => k.done), over = total(bots, ended), hours = total(bots, k => k.used.gpu_hours), whole = total(all, k => k.used.gpu_hours);
    numbers.set([[new Set(active.map(j => j.agent.id)).size, active.length ? `${running} running, ${active.length - running} waiting` : "no jobs right now"], [did.toLocaleString(), every ? share(did, every) + " of all your jobs" : "none yet"],
      [over ? share(ok, over) : "none", over ? `${over - ok} failed` : "nothing finished"], [round(hours), whole ? share(hours, whole) + " of your GPU time" : "none yet"], [credits(total(bots, k => k.used.credits)), "from your balance"]]);
    const top = Math.max(...all.map(k => k.used.gpu_hours), 1e-9);
    const order = k => k.id === "you" ? 2 : k.id === "revoked" ? 1 : 0;
    team.render((bots.length ? all : []).sort((a, b) => order(a) - order(b) || b.used.gpu_hours - a.used.gpu_hours || a.id.localeCompare(b.id)).map(k => {
      const key = keys.get(k.id), name = k.id === "you" ? "you, by hand" : k.id === "revoked" ? "removed keys" : key?.label || "this agent", mine = k.id === "you" ? jobs.filter(j => j.mine && !j.agent && !j.finished) : busy(k.id);
      const seen = Math.max(key?.last_used || 0, k.last || 0), live = mine.find(j => j.state !== "queued") || mine[0];
      return { key: k.id, cls: order(k) ? "aside" : "", cells: [name,
        live ? { sig: [live.id, live.state, mine.length].join(), make: () => el("span", null, el("a", { href: "#/jobs/" + live.id }, live.id), el("span", { class: "dim" }, ` ${jobState(live)}${mine.length > 1 ? `, ${mine.length - 1} more` : ""}`)) } : { sig: "idle", make: () => el("span", { class: "dim" }, "idle") },
        k.submitted, share(k.done, ended(k)), { sig: [k.used.gpu_hours, top].join(), make: () => gauge(k.used.gpu_hours / top, round(k.used.gpu_hours), "--ink") }, { sig: k.used.trend.join(), make: () => trend(k.used.trend) },
        seen ? now() - seen < 90 ? { text: "just now", tip: exact(seen) } : moment(seen) : "never", key ? key.scope === "isolated" ? "only its own" : "all of yours" : "",
        key?.expires ? { text: new Date(key.expires * 1000).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }), tip: exact(key.expires) } : "",
        key?.agent ? { sig: "x", make: () => danger("Revoke", key.label, `Revoke ${key.label}? Anything using this key stops working at once. Its jobs keep running.`, "keys/" + key.id, load) } : ""] };
    }));
  }
  load();
  const timer = setInterval(() => { if (!document.hidden) load(); }, 30000);
  let held = "";
  return {
    update(data) {
      const sig = [data.me.keys.length, ...data.jobs.filter(j => j.agent).map(j => j.id + Boolean(j.finished))].join();
      if (held && held !== sig) load(); held = sig; draw();
    },
    destroy() { dead = true; clearInterval(timer); },
  };
}
export default { mount };
