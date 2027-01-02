import { api, ask, button, credits, dur, el, field, flops, gauge, gpuName, refresh, round, say, state, stateCell, table } from "/core.js";
import { bars, bucketName, choice, figures } from "/charts.js";
import { arrive } from "/motion.js";
import { bare, jobLink, machineLink, memberLink, since } from "/overview.js";
import { TIPS } from "/tips.js";
import { danger, dim, form, heading, input, num, number, opener, reveal } from "/transfer.js";

const span = { hours: 168 };
const PERIOD = { 24: "last 24 hours", 168: "last 7 days", 720: "last 30 days" };

function person(root, name) {
  const find = () => state.data.people.find(p => p.name === name);
  if (!find()) { root.append(el("h1", null, name), el("p", { class: "note" }, "No member has this name. "), el("a", { href: "#/people" }, "See everyone")); return; }
  const about = el("span", { class: "dim" }), numbers = figures([["Balance", TIPS.balance], "GPU hours used", ["Compute", TIPS.compute], "Jobs", ["Median wait", TIPS.wait], "GPU hours lent"]), period = el("span", { class: "dim" }), fault = el("p", { class: "note", hidden: true });
  const used = bars(), lent = bars(), hours = { h: "GPU hours", cls: "num" };
  const cards = table(["machine", bare("gpu"), bare("owner"), hours, num("compute", TIPS.compute), num("credits", TIPS.credits), num("jobs")], { empty: "No GPU time used in this period.", label: "Machines used" });
  const helped = table(["member", hours, num("credits", TIPS.credits), num("jobs")], { empty: "Nobody used their machines in this period.", label: "Lent to" });
  const own = table(["machine", bare("state"), bare("gpu"), { h: "job", bare: true }, num("hours lent"), num("earned")], { empty: "No machines in the pool.", label: "Their machines" });
  const jobs = table(["job", bare("state"), bare("machine"), { ...bare("priority"), tip: TIPS.priority }, { h: "time", cls: "num", bare: true }], { empty: "Nothing running or waiting.", label: "Active jobs" });
  const section = (title, ...rest) => el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, title), ...(rest.length > 1 ? [rest.shift()] : [])), rest);
  root.append(el("div", { class: "head" }, el("h1", null, name), about, period, el("div", { class: "end" }, choice("Period", [[24, "24h"], [168, "7d"], [720, "30d"]], span.hours, hours => { span.hours = hours; load(); }))), numbers.node, fault,
    section("Active jobs", jobs.node),
    el("div", { class: "cols" }, section("GPU hours used", used.readout, used.chart, used.axis), section("GPU hours lent", lent.readout, lent.chart, lent.axis)),
    section("Machines used", cards.node),
    el("div", { class: "cols" }, section("Lent to", helped.node), section(name === state.data.me.name ? "Your machines" : "Their machines", own.node)));
  let report = null, serial = 0, dead = false;
  async function load() {
    const ticket = ++serial;
    try { const next = await api("GET", `people/${encodeURIComponent(name)}/stats?hours=${span.hours}`); if (!dead && ticket === serial) { report = next; fault.hidden = true; draw(); } }
    catch (error) { if (!dead && ticket === serial) { fault.textContent = "Usage didn\u2019t load: " + error.message; fault.hidden = false; } }
  }
  function draw() {
    const p = find(), data = state.data;
    if (!p) return;
    const active = data.jobs.filter(j => j.owner === name && !j.finished), lends = data.machines.filter(m => m.owner === name);
    about.textContent = [name === data.me.name && "you", p.admin && "admin", p.can_high && "high priority", `share \u00d7${p.weight}`, `${p.guaranteed} guaranteed`].filter(Boolean).join(", ");
    jobs.render(active.map(j => ({ key: j.id, cells: [jobLink(j.id), stateCell(j.state), machineLink(j.machine) || (j.gpu_gib ? `needs ${j.gpu_gib} GB` : "any"), j.priority, since(j)] })));
    const earned = new Map((report?.lent_machines || []).map(m => [m.name, m]));
    own.render(lends.map(m => ({ key: m.name, cells: [machineLink(m.name), stateCell(m.state), gpuName(m.gpu), m.job ? jobLink(m.job) : "", round(earned.get(m.name)?.gpu_hours || 0), credits(earned.get(m.name)?.credits || 0)] })));
    if (!report) return;
    period.textContent = PERIOD[report.hours];
    const ended = report.done + report.failed, line = [...data.people].sort((a, b) => a.balance - b.balance).findIndex(x => x.name === name) + 1;
    numbers.set([[credits(p.balance), `${line} of ${data.people.length} in line`], [round(report.used.gpu_hours), `${credits(report.used.credits)} credits`], [flops(report.used.pflop) || "0", report.used.pflop ? "at measured speed" : "no card measured"],
      [report.used.jobs.toLocaleString(), ended ? `${Math.round(100 * report.done / ended)}% succeeded` : "none finished"], [report.wait_seconds == null ? "none" : dur(report.wait_seconds), "before a card"],
      [round(report.lent.gpu_hours), `${credits(report.lent.credits)} credits earned`]]);
    const label = bucketName(report), unit = report.hours === 24 ? "hour" : "day";
    for (const [chart, side] of [[used, report.used], [lent, report.lent]]) chart.set(side.trend, label, i => `${label(i)}: ${round(side.trend[i])} GPU hours`, `peak ${round(Math.max(...side.trend, 0))} per ${unit}`);
    const share = (list, row) => ({ sig: [row.gpu_hours, list[0].gpu_hours].join(), make: () => gauge(row.gpu_hours / Math.max(list[0].gpu_hours, 1e-9), round(row.gpu_hours), "--ink") });
    cards.render(report.used_machines.map((m, _, all) => ({ key: m.name, cells: [data.machines.some(x => x.name === m.name) ? machineLink(m.name) : m.name, gpuName(m.gpu), memberLink(m.owner), share(all, m), flops(m.pflop) || "not measured", m.owner === name ? "free" : credits(m.credits), m.jobs] })));
    helped.render(report.lent_to.map((x, _, all) => ({ key: x.name, cells: [memberLink(x.name), share(all, x), credits(x.credits), x.jobs] })));
  }
  load();
  const timer = setInterval(() => { if (!document.hidden) load(); }, 60000);
  return { update(data, prev) { draw(); if (prev && prev.jobs.some(j => j.owner === name && j.running_at && !data.jobs.some(k => k.id === j.id && !k.finished))) load(); }, destroy() { dead = true; clearInterval(timer); } };
}

function list(root) {
  const { me } = state.data;
  const grid = table(["name", num("balance"), num("share", TIPS.share), num("guaranteed", TIPS.guaranteed), num("hours used"), { ...num("credits used", TIPS.spent), cls: "num mid" }, { ...num("hours lent"), cls: "num mid" }, { ...num("credits earned", TIPS.earned), cls: "num mid" }, { h: "now", bare: true }, { h: "lends", cls: "mid" }, ...(me.admin ? [num("")] : [])], { label: "Members" });
  const editor = el("div", { class: "stack" }), link = reveal();

  function edit(person) {
    const box = form("Save " + person.name, [
      field("Share, 0.1 to 10", number("weight", person.weight, .1, 10)), field("Guaranteed jobs, 0 to 20", number("guaranteed", person.guaranteed, 0, 20, 1)),
      el("label", { class: "check half", style: { "align-self": "end", "padding-bottom": "8px" } }, el("input", { type: "checkbox", name: "can_high", checked: person.can_high }), el("span", null, "May use high priority")),
      person.name !== me.name && el("label", { class: "check half", style: { "align-self": "end", "padding-bottom": "8px" } }, el("input", { type: "checkbox", name: "admin", checked: person.admin }), el("span", null, "Admin: can invite, edit and remove members")),
    ], async values => {
      await api("PATCH", "people/" + person.name, { weight: Number(values.weight), guaranteed: Number(values.guaranteed), can_high: "can_high" in values, ...(person.name !== me.name && { admin: "admin" in values }) });
      say("Saved " + person.name); editor.replaceChildren(); refresh();
    });
    box.querySelector(".row").append(button("Cancel", () => editor.replaceChildren()));
    editor.replaceChildren(heading("h2", "Edit " + person.name), box, dim("A larger share makes the same GPU time count less. Jobs beyond the guaranteed number run at low priority."));
    arrive(editor);
    box.querySelector("input").focus();
  }

  const invite = form("Create invite link", [
    field("Name", input("name", { pattern: "[a-z][a-z0-9\\-]{1,23}", rule: "Use 2 to 24 lowercase letters, digits and dashes, starting with a letter" }), "half"),
    dim("The link works once, within a week."),
  ], async ({ name }) => {
    if (state.data.people.some(person => person.name === name) && !await ask(`${name} is already a member. Accepting a new link replaces all their current keys.`, "Create link", "Cancel")) return false;
    link.show(`Send this to ${name} only. It won’t be shown again.`, (await api("POST", "people", { name })).link);
    refresh();
  });

  const numbers = figures(["Members", "Active now", "GPU hours", "Lenders", "Next in line"]);
  let week = null, dead = false;
  const load = () => api("GET", "stats?hours=168").then(found => { if (!dead) { week = found; draw(state.data); } }, () => {});
  load();
  const timer = setInterval(() => { if (!document.hidden) load(); }, 60000);
  root.className = "stack";
  root.append(heading("h1", "People", me.admin && opener("Invite someone", invite)), numbers.node,
    dim("Balance is the credits someone used on other people’s machines, minus what theirs earned. When jobs wait, the lowest goes first. It fades over a few weeks, and using your own machine is free."),
    ...(me.admin ? [invite, link.node] : []), grid.node, editor);

  function draw(data) {
    const active = new Set(data.jobs.filter(j => !j.finished).map(j => j.owner)), owners = new Set(data.machines.map(m => m.owner)), next = [...data.people].sort((a, b) => a.balance - b.balance)[0];
    numbers.set([[data.people.length, `${data.people.filter(p => p.admin).length} admin`], [active.size, `${data.jobs.filter(j => !j.finished).length} jobs`], [week ? round(week.pool.gpu_hours) : "", "last 7 days"], [owners.size, `${data.machines.length} machines`], [next?.name || "nobody", "lowest balance"]]);
    const usage = new Map((week?.people || []).map(p => [p.name, p]));
    grid.render([...data.people].sort((a, b) => a.balance - b.balance).map(person => {
      const { name } = person, mine = usage.get(name), going = data.jobs.filter(j => j.owner === name && !j.finished), tags = [name === me.name && "you", person.admin && "admin", person.can_high && "high priority"].filter(Boolean).join(", ");
      return { key: name, cells: [{ sig: tags, make: () => el("span", null, el("a", { href: "#/people/" + name }, name), el("span", { class: "dim" }, " " + tags)) },
        credits(person.balance), "×" + person.weight, String(person.guaranteed), mine ? round(mine.used.gpu_hours) : "", credits(data.week.used[name] || 0), mine ? round(mine.lent.gpu_hours) : "", credits(data.week.lent[name] || 0),
        going.length ? [[going.filter(j => j.state !== "queued").length, "running"], [going.filter(j => j.state === "queued").length, "queued"]].filter(([n]) => n).map(x => x.join(" ")).join(", ") : "",
        data.machines.filter(machine => machine.owner === name).map(machine => machine.name).join(", ") || "nothing",
        ...(me.admin ? [{ sig: JSON.stringify([person.weight, person.guaranteed, tags]), make: () => el("div", { class: "row" },
          button("Edit", () => edit(person), "link"),
          name !== me.name && danger("Remove", name, `Remove ${name}? Their keys, machines, projects and running jobs stop at once.`, "people/" + name, () => editor.replaceChildren())) }] : [])] };
    }));
  }
  return { update: draw, destroy() { dead = true; clearInterval(timer); } };
}
export default { mount: (root, [name]) => name ? person(root, name) : list(root) };
