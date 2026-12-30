"use strict";

async function renderWorkflows() {
  const root = $("workflows");
  if (!key || !latest || root.querySelector('[aria-busy="true"]')) return;
  const session = key;
  const me = latest.me;
  const title = element("div", null, "line");
  title.append(element("h1", "Workflows"));
  root.replaceChildren(title);
  if (me.agent) {
    root.append(element("p", "Sign in with your personal key to share project files and schedule jobs.", "empty soft"));
    return;
  }
  const reload = element("button", "Refresh");
  reload.type = "button";
  reload.onclick = () => renderWorkflows();
  title.append(reload);

  const date = seconds => new Date(seconds * 1000).toLocaleString();
  const slug = { pattern: "[a-z][a-z0-9\\-]{1,31}", title: "Use 2–32 lowercase letters, digits or dashes. Start with a letter." };
  const members = names => [...new Set(names.split(",").map(name => name.trim()).filter(Boolean))];

  // Each panel refreshes independently to keep edits in the other panel.
  async function panel(path, heading, draw) {
    const section = element("section");
    const message = element("p", "Loading…", "soft");
    message.setAttribute("role", "status");
    message.tabIndex = -1;
    const contents = element("div");
    section.append(element("h2", heading), message, contents);
    root.append(section);
    const current = () => key === session && root.contains(section);
    async function update(change) {
      if (!current() || section.hasAttribute("aria-busy")) return;
      section.setAttribute("aria-busy", "true");
      const controls = contents.querySelectorAll("button, input, select");
      controls.forEach(control => control.disabled = true);
      let result = "";
      try {
        if (change) {
          message.textContent = "Saving…";
          await api(change.method, change.path, change.body);
          if (!current()) return;
          result = change.success;
          contents.replaceChildren();
        }
        const rows = await api("GET", path);
        if (!current()) return;
        contents.replaceChildren();
        draw(contents, rows, update);
        contents.querySelectorAll(".scroll").forEach(region => {
          region.tabIndex = 0;
          region.setAttribute("role", "region");
          region.setAttribute("aria-label", region.closest("section").querySelector("h3, h2").textContent);
        });
        message.className = "soft";
        message.textContent = result;
      } catch (error) {
        if (!current()) return;
        message.className = "error";
        message.textContent = result ? result + " Refresh to reload. " + error.message : error.message;
      } finally {
        section.removeAttribute("aria-busy");
        controls.forEach(control => control.disabled = false);
        if (change && current()) message.focus();
      }
    }
    await update();
  }

  function form(label, fields, submit) {
    const box = element("form", null, "grid");
    box.setAttribute("aria-label", label);
    for (const [name, caption, options] of fields) {
      const field = element("label", caption);
      const input = element("input");
      Object.assign(input, { name, required: true }, options);
      if (input.type === "datetime-local") field.className = "wide";
      field.append(input);
      box.append(field);
    }
    const save = element("button", label, "main");
    save.type = "submit";
    box.append(save);
    box.onsubmit = event => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(box));
      submit(values);
    };
    return box;
  }

  function remove(text, question, path, success, update) {
    const control = element("button", text);
    control.type = "button";
    control.onclick = () => {
      if (confirm(question)) update({ method: "DELETE", path, success });
    };
    return control;
  }

  function projects(box, rows, update) {
    box.append(
      element("p", "Share selected files with a group. Members can import a copy into their own storage. Changing the source invalidates the share. Existing imports stay with their recipients.", "soft"),
      form("Create project", [
        ["name", "Project name", { ...slug, placeholder: "renders" }],
        ["members", "Members, comma separated", { required: false, placeholder: "alex, sam" }],
      ], values => update({
        method: "POST", path: "projects",
        body: { name: values.name, members: members(values.members) },
        success: "Project created.",
      }))
    );
    if (!rows.length) box.append(element("p", "No projects yet.", "empty soft"));
    for (const project of rows) {
      const group = element("section");
      const path = "projects/" + encodeURIComponent(project.name);
      const owner = me.name === project.owner;
      const heading = element("div", null, "line");
      const name = element("h3", project.name);
      name.style.overflowWrap = "anywhere";
      heading.append(name);
      if (owner) heading.append(remove("Delete project",
        `Delete ${project.name} and withdraw all its shares? Imported copies will remain.`,
        path, "Project deleted.", update));
      group.append(heading, element("p", `Owned by ${project.owner} · ${project.members.join(", ")}`, "soft"));
      if (owner) {
        const settings = element("details");
        settings.append(element("summary", "Manage members"), form("Save members", [
          ["members", "Members excluding you, comma separated", {
            required: false, value: project.members.filter(member => member !== me.name).join(", "),
          }],
        ], values => {
          const next = members(values.members);
          const gone = project.members.filter(member => member !== me.name && !next.includes(member));
          if (gone.length && !confirm(`Remove ${gone.join(", ")} and withdraw their shares?`)) return;
          update({ method: "PATCH", path, body: { members: next }, success: "Members updated." });
        }));
        group.append(settings);
      }
      group.append(form("Share files", [
        ["label", "Share label", { ...slug, placeholder: "assets-v1" }],
        ["path", "Personal file or folder", { placeholder: "models/input" }],
      ], values => {
        if (confirm(`Share ${values.path} and all files inside it with members of ${project.name}?`)) {
          update({ method: "POST", path: path + "/share", body: values, success: "Files shared." });
        }
      }));
      if (project.shares.length) {
        group.append(table(["Label", "Shared by", "Files", "Size", "Shared", "Actions"],
          project.shares.map(share => [
            share.label, share.publisher, share.files, bytes(share.bytes), date(share.created),
            owner || share.publisher === me.name
              ? remove("Withdraw", `Withdraw ${share.label}? Imported copies will remain.`,
                path + "/shares/" + encodeURIComponent(share.label), "Share withdrawn.", update)
              : "",
          ])));
        const imports = project.shares.filter(share => share.publisher !== me.name);
        if (imports.length) {
          const copy = form("Import copy", [
            ["destination", "Empty destination", { placeholder: "shared/assets" }],
          ], values => update({
            method: "POST", path: path + "/import", body: values,
            success: `Imported to ${values.destination} in your storage.`,
          }));
          const field = element("label", "Shared files");
          const select = element("select");
          select.name = "label";
          for (const share of imports) select.append(new Option(share.label, share.label));
          field.append(select);
          copy.prepend(field);
          group.append(copy);
        }
      } else {
        group.append(element("p", "No files shared yet.", "soft"));
      }
      box.append(group);
    }
  }

  function schedules(box, rows, update) {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const choices = element("datalist");
    choices.id = "workflow-templates";
    for (const job of latest.jobs.filter(job => job.mine)) {
      choices.append(new Option(job.image || job.state, job.id));
    }
    const schedule = form("Schedule job", [
      ["template", "Your job ID", { placeholder: "Job to repeat" }],
      ["interval", "Repeat every (hours)", { type: "number", min: 1, max: 8760, step: 1, required: false, placeholder: "Once" }],
      ["first", `First run · ${zone}`, { type: "datetime-local" }],
    ], values => {
      const first = new Date(values.first);
      const local = new Date(first.getTime() - first.getTimezoneOffset() * 60000);
      const input = schedule.elements.namedItem("first");
      if (!Number.isFinite(first.getTime()) || local.toISOString().slice(0, 16) !== values.first.slice(0, 16)) {
        input.setCustomValidity("Choose a valid local time outside the daylight saving gap.");
        input.reportValidity();
        input.oninput = () => input.setCustomValidity("");
        return;
      }
      const body = { template: values.template.trim(), first: Math.floor(first.getTime() / 1000) };
      if (values.interval) body.interval_hours = Number(values.interval);
      update({ method: "POST", path: "schedules", body, success: "Job scheduled for " + first.toLocaleString() + "." });
    });
    schedule.elements.namedItem("template").setAttribute("list", choices.id);
    box.append(
      element("p", "Run another copy of one of your jobs. Leave the interval blank for a single run. Repeating schedules use elapsed hours, so local times can shift with daylight saving.", "soft"),
      choices, schedule
    );
    if (!rows.length) {
      box.append(element("p", "No scheduled jobs yet.", "empty soft"));
      return;
    }
    box.append(table(["Source job", "First run", "Repeat", "Next run", "Last job", "Note", "Actions"],
      rows.map(item => [
        item.template, date(item.first), item.interval_hours ? `Every ${item.interval_hours} h` : "Once",
        item.enabled ? date(item.next_run) : "Inactive", item.last_job || "—", item.note || "—",
        item.enabled ? remove("Disable", `Stop future runs of ${item.template}? Already submitted jobs will continue.`,
          "schedules/" + encodeURIComponent(item.id), "Schedule disabled.", update) : "",
      ])));
  }

  await Promise.all([panel("schedules", "Scheduled jobs", schedules), panel("projects", "Shared projects", projects)]);
}
