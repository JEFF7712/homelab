import { api, ask, button, credits, el, field, refresh, say, state, table } from "/core.js";
import { danger, dim, form, heading, input, num, number, opener, reveal } from "/transfer.js";

function mount(root) {
  const { me } = state.data;
  const grid = table(["name", num("balance"), num("share"), num("guaranteed jobs"), num("used, 7 days"), num("lent, 7 days"), "lends", ...(me.admin ? [num("")] : [])], { label: "Members" });
  const editor = el("div", { class: "stack" }), link = reveal();

  function edit(person) {
    const box = form("Save " + person.name, [
      field("Share, 0.1 to 10", number("weight", person.weight, .1, 10)), field("Guaranteed jobs, 0 to 20", number("guaranteed", person.guaranteed, 0, 20, 1)),
      el("label", { class: "check half", style: { "align-self": "end", "padding-bottom": "8px" } }, el("input", { type: "checkbox", name: "can_high", checked: person.can_high }), el("span", null, "May use high priority")),
    ], async values => {
      await api("PATCH", "people/" + person.name, { weight: Number(values.weight), guaranteed: Number(values.guaranteed), can_high: "can_high" in values });
      say("Saved " + person.name); editor.replaceChildren(); refresh();
    });
    box.querySelector(".row").append(button("Cancel", () => editor.replaceChildren()));
    editor.replaceChildren(heading("h2", "Edit " + person.name), box, dim("A larger share makes the same GPU time count less. Jobs beyond the guaranteed number run at low priority."));
    box.querySelector("input").focus();
  }

  const invite = form("Create invite link", [
    field("Name", input("name", { pattern: "[a-z][a-z0-9\\-]{1,23}", title: "2 to 24 lowercase letters, digits and dashes, starting with a letter" }), "half"),
    dim("The link works once, within a week."),
  ], async ({ name }) => {
    if (state.data.people.some(person => person.name === name) && !await ask(`${name} is already a member. Accepting a new link replaces all their current keys.`, "Create link", "Cancel")) return false;
    link.show(`Send this to ${name} only. It won’t be shown again.`, (await api("POST", "people", { name })).link);
    refresh();
  });

  root.className = "stack";
  root.append(heading("h1", "People", me.admin && opener("Invite someone", invite)),
    dim("Balance is the credits someone used on other people’s machines, minus what theirs earned. When jobs wait, the lowest goes first. It fades over a few weeks, and using your own machine is free."),
    ...(me.admin ? [invite, link.node] : []), grid.node, editor);

  return { update(data) {
    grid.render([...data.people].sort((a, b) => a.balance - b.balance).map(person => {
      const { name } = person, tags = [name === me.name && "you", person.admin && "admin", person.can_high && "high priority"].filter(Boolean).join(", ");
      return { key: name, cells: [{ sig: tags, make: () => el("span", null, name, el("span", { class: "dim" }, " " + tags)) },
        credits(person.balance), "×" + person.weight, String(person.guaranteed), credits(data.week.used[name] || 0), credits(data.week.lent[name] || 0),
        data.machines.filter(machine => machine.owner === name).map(machine => machine.name).join(", ") || "nothing",
        ...(me.admin ? [{ sig: JSON.stringify([person.weight, person.guaranteed, tags]), make: () => el("div", { class: "row" },
          button("Edit", () => edit(person), "link"),
          name !== me.name && danger("Remove", name, `Remove ${name}? Their keys, machines, projects and running jobs stop at once.`, "people/" + name, () => editor.replaceChildren())) }] : [])] };
    }));
  } };
}
export default { mount };
