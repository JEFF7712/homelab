import { ago, credits, dur, el, gpuName, jobState, meter, now, stateCell, table } from "/core.js";
import { createStage } from "/stage.js";

const active = job => !job.finished;
export const bare = h => ({ h, bare: true });
export const jobLink = id => ({ sig: id, make: () => el("a", { href: "#/jobs/" + id }, id) });
export const machineLink = name => name ? { sig: name, make: () => el("a", { href: "#/machines/" + name }, name) } : "";
export const since = job => job.finished ? ago(job.finished) : job.running_at ? dur(now() - job.running_at) : job.state === "queued" ? dur(now() - job.created) + " waiting" : "starting";

function board(title, note, color, empty) {
  const list = el("div");
  let order = "";
  const rows = new Map();
  return {
    node: el("section", null, el("div", { class: "head" }, el("h2", null, title), el("span", { class: "dim end" }, note)), list),
    render(totals, detail, me) {
      const ranking = Object.entries(totals).filter(([, v]) => v > 0).sort(([a, x], [b, y]) => y - x || a.localeCompare(b));
      const sum = ranking.reduce((total, [, v]) => total + v, 0);
      for (const [name, value] of ranking) {
        if (!rows.has(name)) {
          const row = { rank: el("span", { class: "dim" }), extra: el("span", { class: "dim" }), value: el("b"), share: el("span", { class: "dim" }), bar: meter(0, color) };
          row.node = el("div", { class: "board" }, row.rank,
            el("span", { class: "clip" }, el("b", null, name), name === me && el("span", { class: "dim" }, " (you)"), " ", row.extra),
            el("span", null, row.share, " ", row.value), row.bar);
          rows.set(name, row);
        }
        const row = rows.get(name);
        row.extra.textContent = detail(name);
        row.value.textContent = credits(value);
        row.share.textContent = Math.round(100 * value / sum) + "%";
        row.bar.firstChild.style.setProperty("--v", value / ranking[0][1]);
      }
      const next = ranking.map(([name]) => name).join();
      if (next === order && list.childNodes.length) return;
      order = next;
      ranking.forEach(([name], i) => { rows.get(name).rank.textContent = i + 1; });
      list.replaceChildren(...(ranking.length ? ranking.map(([name]) => rows.get(name).node) : [el("p", { class: "void" }, empty)]));
    },
  };
}

export default {
  mount(root) {
    const title = el("h1"), detail = el("span", { class: "dim" });
    const canvas = el("canvas", { id: "stage", role: "img" });
    const used = board("Compute used", "credits, last 7 days", "--used", "No GPU time used this week.");
    const lent = board("Compute lent", "credits, last 7 days", "--lent", "Nobody has lent a GPU this week.");
    const jobs = table(["job", bare("state"), bare("owner"), bare("machine"), bare("priority"), { h: "time", cls: "num", bare: true }], { empty: "No jobs running or waiting.", label: "Active jobs" });
    root.append(
      el("div", { class: "head", style: { margin: "0" } }, title, detail, el("a", { class: "main end", href: "#/run" }, "Run a job")),
      canvas,
      el("div", { class: "sec cols" }, used.node, lent.node),
      el("p", { class: "note", style: { "margin-top": "20px" } }, "A credit is one hour on 1 GB of VRAM, adjusted for the card’s measured speed. Used includes jobs on your own card. Lent counts only work for other people."),
      el("section", { class: "sec" }, el("div", { class: "head" }, el("h2", null, "On the cards and in the queue"), el("a", { class: "end dim", href: "#/jobs" }, "All jobs")), jobs.node),
    );
    const stage = createStage(canvas, { onPick: ({ type, id }) => { location.hash = `#/${type}s/${id}`; } });
    return {
      update(data) {
        const free = data.machines.filter(m => m.state === "free");
        const live = data.jobs.filter(active);
        const running = live.filter(j => j.state !== "queued").length;
        title.textContent = data.machines.length ? `${free.length} of ${data.machines.length} GPUs free` : "No GPUs in the pool yet";
        detail.textContent = `${free.reduce((n, m) => n + m.gpu_gib, 0)} GB VRAM open, ${running} running, ${live.length - running} queued`;
        stage.update(data);
        used.render(data.week.used, name => {
          const n = live.filter(j => j.owner === name && j.state !== "queued").length;
          return n ? `${n} running` : "";
        }, data.me.name);
        lent.render(data.week.lent, name => data.machines.filter(m => m.owner === name).map(m => gpuName(m.gpu)).join(", "), data.me.name);
        const order = { queued: 1 };
        jobs.render(live.sort((a, b) => (order[a.state] || 0) - (order[b.state] || 0) || a.created - b.created).map(job => ({
          key: job.id,
          cells: [jobLink(job.id), stateCell(jobState(job)), job.owner, job.machine ? machineLink(job.machine) : job.gpu_gib ? `needs ${job.gpu_gib} GB` : "any", job.priority, since(job)],
        })));
      },
      destroy() { stage.destroy(); },
    };
  },
};
