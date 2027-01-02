import { api, ask, bytes, dur, el, field, now, say, state, table, when } from "/core.js";
import { figures } from "/charts.js";
import { danger, dim, form, heading, input, num, opener, plural } from "/transfer.js";

const slug = (name, placeholder) => input(name, { placeholder, pattern: "[a-z][a-z0-9\\-]{1,31}", rule: "Use 2 to 32 lowercase letters, digits or dashes, starting with a letter" });
const local = date => new Date(date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);

function mount(root, [template]) {
  const { me } = state.data;
  root.className = "stack";
  root.append(heading("h1", "Automate"));
  if (me.agent) { root.append(el("p", { class: "void" }, "Sign in with your personal key to use this page.")); return {}; }
  const numbers = figures(["Schedules on", "Next run in", "Projects", "Shared with", "Shared files"]);
  let last = 0, serial = 0, gone = false, drawn;
  async function change(method, path, body, done) { await api(method, path, body); say(done); await load(); }

  const jobs = el("datalist", { id: "my-jobs" });
  const first = input("first", { type: "datetime-local", oninput: () => first.setCustomValidity("") });
  first.defaultValue = local(new Date(Math.ceil((Date.now() + 60000) / 3600000) * 3600000));
  const schedule = form("Schedule job", [
    field("Job to repeat", input("template", { value: template || "", list: "my-jobs", placeholder: "Job ID" })),
    field("Repeat every, hours", input("interval", { type: "number", min: 1, max: 8760, required: false, placeholder: "Blank runs once" })),
    field("First run, " + Intl.DateTimeFormat().resolvedOptions().timeZone, first, "half"),
    dim("Each run is a new copy. Repeats count elapsed hours, so local times can shift with daylight saving."),
  ], async values => {
    const at = new Date(values.first);
    if (local(at) !== values.first.slice(0, 16)) {
      first.setCustomValidity("Daylight saving skips this time. Choose another."); first.reportValidity();
      return false;
    }
    await change("POST", "schedules", { template: values.template.trim(), first: Math.floor(at / 1000), ...(values.interval && { interval_hours: Number(values.interval) }) }, "Scheduled for " + when(at / 1000));
  });
  const plan = opener("New schedule", schedule);
  const timetable = table(["job", "repeats", "first run", "next run", "last job", { h: "note", cls: "wrap" }, num("")], { label: "Schedules" });
  const jobLink = id => id ? { sig: id, make: () => el("a", { href: "#/jobs/" + id }, id) } : "none yet";

  const people = chosen => el("fieldset", { class: "wide row" }, el("legend", null, "Members besides you"),
    state.data.people.filter(({ name }) => name !== me.name).map(({ name }) => el("label", { class: "check" }, el("input", { type: "checkbox", value: name, defaultChecked: chosen.includes(name) }), el("span", null, name))));
  const picked = node => [...node.querySelectorAll(":checked")].map(box => box.value);
  const starters = people([]);
  const project = form("Create project", [field("Project name", slug("name", "renders"), "half"), starters],
    ({ name }) => change("POST", "projects", { name, members: picked(starters) }, "Created " + name));
  const list = el("div", { class: "stack" }), none = el("p", { class: "void" }, "Loading projects.");

  function view({ name, owner, members, shares: entries }) {
    const path = "projects/" + name, mine = owner === me.name, team = people(members), offers = entries.filter(s => s.publisher !== me.name);
    const shares = table(["shared files", "by", num("files"), num("size"), "shared", num("")], { label: "Files shared in " + name, empty: "No files shared yet." });
    const share = form("Share files", [
      field("Your file or folder", input("path", { placeholder: "models/input" }), "half"), field("Label", slug("label", "assets-v1"), "half"),
    ], async values => await ask(`Share ${values.path} and every file in it with the members of ${name}?`, "Share files", "Cancel") && change("POST", path + "/share", values, "Shared " + values.label));
    const copy = form("Import copy", [field("Shared files", el("select", { name: "label" }, offers.map(s => new Option(s.label))), "half"), field("Into an empty folder", input("destination", { placeholder: "shared/assets" }), "half")],
      values => change("POST", path + "/import", values, "Imported to " + values.destination));
    const manage = form("Save members", [team], async () => {
      const next = picked(team), lost = members.filter(member => member !== me.name && !next.includes(member));
      if (lost.length && !await ask(`Remove ${lost.join(", ")} from ${name}? Anything they shared here is withdrawn.`, "Remove")) return false;
      await change("PATCH", path, { members: next }, "Updated members of " + name);
    });
    const title = heading("h3", name, opener("Share files", share, "link"), offers.length > 0 && opener("Import a copy", copy, "link"),
      mine && [opener("Manage members", manage, "link"), danger("Delete", "project " + name, `Delete ${name} and withdraw its shares? Imported copies stay with their owners.`, path, load)]);
    shares.render(entries.map(s => ({ key: s.label + s.created, cells: [s.label, s.publisher, String(s.files), bytes(s.bytes), when(s.created),
      mine || s.publisher === me.name ? { sig: "", make: () => danger("Withdraw", s.label, `Withdraw ${s.label}? Imported copies stay with their owners.`, `${path}/shares/${s.label}`, load) } : ""] })));
    return el("article", { class: "stack" }, title, dim(`Owned by ${mine ? "you" : owner}. Members: ${members.join(", ")}.`), share, offers.length > 0 && copy, mine && manage, shares.node);
  }

  async function load(quiet) {
    last = Date.now();
    const ticket = ++serial, read = path => api("GET", path).catch(error => error), [plans, projects] = await Promise.all([read("schedules"), read("projects")]);
    if (gone || ticket !== serial) return;
    timetable.render(plans instanceof Error ? [] : plans.sort((a, b) => b.enabled - a.enabled).map(item => ({ key: item.id, cells: [jobLink(item.template), item.interval_hours ? "every " + plural(item.interval_hours, "hour") : "once",
      when(item.first), item.enabled ? when(item.next_run) : "off", jobLink(item.last_job), item.note,
      item.enabled ? { sig: "on", make: () => danger("Disable", "schedule for " + item.template, `Stop future runs of ${item.template}? Jobs already submitted continue.`, "schedules/" + item.id, load) } : ""] })), plans.message || "No schedules yet.");
    const on = plans instanceof Error ? [] : plans.filter(plan => plan.enabled), next = on.map(plan => plan.next_run).sort((a, b) => a - b)[0], teams = projects instanceof Error ? [] : projects, shared = teams.flatMap(team => team.shares);
    numbers.set([[on.length, on.length ? `${on.filter(plan => plan.interval_hours).length} repeating` : "none set up"], [next ? dur(next - now()) : "none", next ? when(next) : "nothing scheduled"], [teams.length, `${teams.filter(team => team.owner === me.name).length} yours`],
      [new Set(teams.flatMap(team => team.members).filter(name => name !== me.name)).size, "people in them"], [shared.reduce((n, s) => n + s.files, 0).toLocaleString(), `files, ${bytes(shared.reduce((n, s) => n + s.bytes, 0))}`]]);
    none.hidden = projects.length > 0; none.textContent = projects.message || "No projects yet.";
    // A background reload waits while a project form is open.
    if (projects instanceof Error || drawn === JSON.stringify(projects) || (quiet && list.querySelector("form:not([hidden])"))) return;
    drawn = JSON.stringify(projects); list.replaceChildren(...projects.map(view));
  }

  root.append(numbers.node, jobs, heading("h2", "Schedules", plan), schedule, timetable.node,
    el("section", { class: "stack", style: { "margin-top": "28px" } }, heading("h2", "Shared projects", opener("New project", project)),
      dim("Members import their own copy of shared files. If you change the files, share them again under a new label."), project, none, list));
  load();
  if (template) schedule.fold(true);

  return {
    update(data) {
      const own = data.jobs.filter(job => job.mine), key = own.map(job => job.id).join();
      if (jobs.dataset.key !== key) { jobs.replaceChildren(...own.map(job => new Option(`${job.state} ${job.image || ""}`, job.id))); jobs.dataset.key = key; }
      if (Date.now() - last > 14000) load(true);
    },
    destroy() { gone = true; },
  };
}
export default { mount };
