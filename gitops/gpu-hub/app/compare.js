// Two to four of your jobs side by side: what came out, what was different, and their loss on one chart.
import { api, credits, dur, el, gpuName, jobState, now, table, when } from "/core.js";
import { overlay } from "/charts.js";

export const MOST = 4;
export const limit = hours => hours < 1 ? dur(hours * 3600) : hours + " h";
export const stepName = step => "step " + Math.round(step).toLocaleString();
export const shellText = command => command?.[0] === "sh" && command[1] === "-c" ? command.slice(2).join(" ") : (command || []).join(" ");
export const thin = (points, most = 400) => { const every = Math.ceil(points.length / most); return every < 2 ? points : points.filter((_, i) => i % every === 0 || i === points.length - 1); };

// A terminal log as it reads on screen: no color codes, and a progress bar shows its last state.
const bare = text => text.replace(/\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\^_])/g, "");
export const plain = text => bare(text).replace(/\r+(?=\n|$)/g, "").replace(/[^\n]*\r/g, "");

// The loss a training log prints, in order. A run that resumes from a checkpoint replaces the steps it repeats.
export function lossReader() {
  const points = [];
  let rest = "";
  return text => {
    const list = bare(rest + text).split(/[\r\n]+/);
    rest = list.pop();
    let grew = false;
    for (const line of list) {
      const loss = line.match(/\b(?:train(?:ing)?[ _])?loss["']?\s*[:=]?\s*(\d*\.?\d+(?:e[-+]?\d+)?)/i);
      if (!loss) continue;
      const step = Number(line.match(/\b(?:global[ _])?(?:step|iter(?:ation)?)["']?\s*[:=#[]?\s*(\d+)/i)?.[1] ?? (points.at(-1)?.step ?? 0) + 1);
      while (points.length && points.at(-1).step >= step) points.pop();
      points.push({ step, loss: Number(loss[1]) }); grew = true;
    }
    return grew && points;
  };
}

const short = n => String(+n.toPrecision(4));
const ran = ({ job, tries }) => tries.reduce((n, a) => n + (a.started ? a.ended - a.started : 0), 0) + (!job.finished && job.running_at ? now() - job.running_at : 0);
export const envText = ({ env, hidden_env: hidden }) => hidden ? hidden.join(" ") : Object.entries(env || {}).map(([name, value]) => name + "=" + value).join(" ");
const ROWS = [
  ["state", r => jobState(r.job)],
  ["ran", r => ran(r) ? dur(ran(r)) : "not yet"],
  ["last loss", r => r.points.length ? short(r.points.at(-1).loss) : ""],
  ["lowest loss", r => r.points.length ? short(r.points.reduce((low, p) => Math.min(low, p.loss), Infinity)) : ""],
  ["last step", r => r.points.length ? r.points.at(-1).step.toLocaleString() : ""],
  ["credits", r => r.tries.length ? credits(r.tries.reduce((n, a) => n + (a.lender === r.job.owner ? 0 : a.credits || 0), 0)) : ""],
  ["interrupted", r => r.job.interruptions ? r.job.interruptions + "×" : "never"],
  ["exit status", r => r.job.exit_code ?? ""],
  ["machine", r => r.job.machine || ""],
  ["GPU", r => r.tries.length ? gpuName(r.tries.at(-1).gpu) : ""],
  ["submitted", r => when(r.job.created)],
  ["command", r => shellText(r.ask.command), true],
  ["image", r => r.ask.image, true],
  ["environment", r => envText(r.ask), true],
  ["inputs", r => r.ask.inputs.join(" "), true],
  ["VRAM", r => r.ask.gpu_gib ? r.ask.gpu_gib + " GB" : "any"],
  ["RAM", r => r.ask.memory_gib + " GB"],
  ["CPUs", r => r.ask.cpus],
  ["limit", r => limit(r.ask.max_hours)],
  ["priority", r => r.ask.priority],
];

// Words the other jobs don't all share stand out. Long text keeps only what is around them.
const NEAR = 6, LONG = 60;
function words(text, others) {
  const sets = others.map(other => new Set(other.split(/\s+/))), list = text.trim().split(/\s+/);
  const odd = list.map(word => !sets.every(set => set.has(word))), long = list.length > LONG;
  const near = list.map((_, i) => !long || (odd.includes(true) ? odd.slice(Math.max(0, i - NEAR), i + NEAR + 1).includes(true) : i < 2 * NEAR));
  return { sig: text + "\n" + others.join("\n"), make: () => el("span", { class: "diff" }, list.flatMap((word, i) => near[i] ? [odd[i] ? el("mark", null, word) : word, " "] : near[i - 1] || !i ? ["\u2026 "] : [])) };
}

const view = { all: false, log: false };
export function compare(root, list) {
  const ids = [...new Set(list)].slice(0, MOST), runs = [], fault = el("p", { class: "note", role: "status" }, "Loading the jobs.");
  const chart = overlay({ name: stepName, show: short }), learning = el("section", { class: "sec", hidden: true }), legend = chart.legend;
  const grid = table([{ h: "", bare: true }, ...ids.map(id => ({ h: id, cls: "wrap" }))], { label: "Comparison", cls: "versus", empty: "These jobs match in every way." });
  const same = el("input", { type: "checkbox", checked: view.all, onchange: () => { view.all = same.checked; draw(); } });
  const log = el("input", { type: "checkbox", checked: view.log, onchange: () => { view.log = log.checked; draw(); } });
  const facts = el("section", { class: "sec", hidden: true }, el("div", { class: "head" }, el("h2", null, "Differences"), el("label", { class: "check end" }, same, "Show what matches too")), grid.node);
  learning.append(el("div", { class: "head" }, el("h2", null, "Training loss"), el("label", { class: "check end" }, log, "Log scale")), chart.node);
  root.append(el("div", { class: "head" }, el("h1", null, "Compare jobs"), el("a", { class: "end dim", href: "#/jobs" }, "All jobs")), legend, fault, learning, facts);
  let dead = false, busy = false;

  function draw() {
    if (!runs.length || dead) return;
    chart.set(runs.map(r => ({ id: r.id, points: thin(r.points, 800).map(p => ({ x: p.step, y: p.loss })) })), view.log);
    learning.hidden = !runs.some(r => r.points.length > 1); facts.hidden = false;
    grid.render(ROWS.map(([name, read, prose]) => ({ name, prose, values: runs.map(r => String(read(r))) }))
      .filter(row => row.values.some(Boolean) && (view.all || new Set(row.values).size > 1))
      .map(row => ({ key: row.name, cls: new Set(row.values).size > 1 ? "" : "same", cells: [row.name, ...row.values.map((text, i) => !text ? "none" : row.prose ? words(text, row.values.filter((_, other) => other !== i)) : text)] })));
  }
  async function follow(run) {
    let part;
    do {
      part = await api("GET", `jobs/${run.id}/log?offset=${run.offset}`);
      run.offset = part.offset; run.points = run.read(part.text) || run.points;
    } while (part.text && !dead);
  }
  async function open(id) {
    const [job, ask, tries] = await Promise.all([api("GET", "jobs/" + id), api("GET", `jobs/${id}/settings`), api("GET", `jobs/${id}/attempts`)]);
    const run = { id, job, ask, tries, read: lossReader(), points: [], offset: 0 };
    await follow(run);
    return run;
  }
  async function start() {
    if (ids.length < 2) { fault.replaceChildren("Pick two to four of your jobs on the ", el("a", { href: "#/jobs" }, "jobs page"), "."); return; }
    const found = await Promise.allSettled(ids.map(open));
    if (dead) return;
    const lost = ids.filter((_, i) => found[i].status === "rejected");
    if (lost.length) { fault.textContent = `Can’t compare: ${lost.join(", ")} ${lost.length > 1 ? "aren’t" : "isn’t"} yours, or older than the pool keeps.`; return; }
    fault.hidden = true; runs.push(...found.map(f => f.value)); draw();
  }
  start();
  return {
    async update() {
      const live = runs.filter(r => !r.job.finished);
      if (!live.length || busy) return;
      busy = true;
      try {
        await Promise.all(live.map(async r => { const [job, tries] = await Promise.all([api("GET", "jobs/" + r.id), api("GET", `jobs/${r.id}/attempts`), follow(r)]); r.job = job; r.tries = tries; }));
        draw();
      } catch { /* the next poll tries again */ } finally { busy = false; }
    },
    destroy() { dead = true; },
  };
}
