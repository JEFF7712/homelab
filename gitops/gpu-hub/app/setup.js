import { $, api, ask, button, credits, el, exact, field, gpuName, moment, refresh, state, stateCell, table } from "/core.js";
import { figures } from "/charts.js";
import { machineLink } from "/overview.js";
import { TIPS } from "/tips.js";
import { copier, danger, dim, form, heading, input, num, number, opener, reveal } from "/transfer.js";

const section = (title, ...rest) => el("section", { class: "sec stack" }, heading("h2", title), rest);
const command = text => el("div", null, el("pre", { tabindex: "0", style: { "margin-bottom": "12px" } }, text), copier(() => text));

function mount(root) {
  const { me } = state.data, home = location.origin, demo = $("demo-tag");
  const keys = table(["name", "access", "last used", "expires", num("")], { label: "Agent keys", empty: "No agent keys yet." }), fresh = reveal();
  const make = form("Create key", [
    field("Name", input("label", { maxlength: "40", placeholder: "laptop agent" }), "half"),
    field("Access", el("select", { name: "scope" }, new Option("Its own files and jobs", "isolated"), new Option("All my files and jobs", "personal"))),
    field("Valid for, days", number("days", 90, 1, 365, 1)),
  ], async values => {
    fresh.show(`Key for ${values.label.trim()}. Copy it now, it won’t be shown again.`, (await api("POST", "keys", { ...values, days: Number(values.days) })).key);
    refresh();
  });

  const notifying = () => localStorage.getItem("gpu-notify") === me.name;
  const notes = button("", async () => {
    if (notifying()) localStorage.removeItem("gpu-notify");
    else if (!("Notification" in window)) throw new Error("This browser does not offer notifications.");
    else if (await Notification.requestPermission() !== "granted") throw new Error("Notifications are blocked. Allow them in the browser’s site settings.");
    else localStorage.setItem("gpu-notify", me.name);
    label();
  });
  // app.js imports this page, so it is loaded back only on use.
  const label = () => {
    notes.textContent = notifying() ? "Turn off notifications" : "Turn on notifications";
  };
  label();

  const request = el("select", { onchange: () => { bodyField.hidden = request.selectedIndex > 0; } }, new Option("POST /api/plan"), new Option("GET /api/capacity"));
  const body = el("textarea", { rows: "3", spellcheck: "false" }, '{"gpu_gib":4,"memory_gib":1}'), bodyField = field("Requirements, as JSON", body);
  const reply = el("pre", { tabindex: "0", hidden: true, role: "status", style: { "max-height": "400px" } });
  const send = button("Send request", async () => {
    try { reply.textContent = JSON.stringify(await (request.selectedIndex ? api("GET", "capacity") : api("POST", "plan", JSON.parse(body.value))), null, 2); }
    catch (error) { reply.textContent = error instanceof SyntaxError ? "That is not valid JSON. Check the quotes and commas." : error.message; }
    reply.hidden = false;
  });

  const numbers = figures(["Signed in as", "Agent keys", "Machines lent", ["Jobs may use", TIPS.guaranteed], "Storage"]);
  const lends = table(["machine", { h: "state", bare: true }, { h: "gpu", bare: true }, { h: "shares readings", tip: "Load, temperature, power and VRAM use, which a lender can keep private." }, num("credits/h", TIPS.price), "last seen", "helper"], { label: "Your machines", empty: "You aren’t lending a machine yet. The steps are below." });
  root.append(heading("h1", "Setup"), numbers.node, section("Your machines", lends.node), el("section", { class: "stack", style: { "margin-top": "48px" } }, me.agent ? dim("Sign in with your personal key to manage keys.") : [
    heading("h2", "Agent keys", opener("New key", make)),
    dim("One for each AI agent or extra computer. They submit jobs as you, but can’t invite people or make keys."), make, fresh.node, keys.node]),
  el("div", { class: "cols" },
    section("Install", demo ? dim("A real pool shows the command that installs its helper here. This demo has nothing to install.") : [dim("On Linux, or in WSL on Windows. Have your key ready."),
      command(`mkdir -p ~/.local/bin\ncurl -fsSL ${home}/gpu-pool -o ~/.local/bin/gpu-pool\nchmod +x ~/.local/bin/gpu-pool\n~/.local/bin/gpu-pool login --url ${home}`),
      dim("Give your AI agent ", el("a", { href: "/agents.md" }, "these instructions"), " to have it submit jobs.")]),
    section("Lend your GPU", dim("On Linux with Docker and the NVIDIA container toolkit. Use your personal key, not an agent key."), command("gpu-pool lend"),
      dim("Lend only to people you trust. Jobs run in containers with limited networking, but reach your GPU driver. Steam games pause lending. To stop gracefully, run ", el("code", null, "gpu-pool pause"), "."))),
  section("This browser", el("div", { class: "row" }, notes, button("Sign out", async () => {
    if (await ask("Sign out here? You need your key to sign back in.", "Sign out", "Stay signed in")) (await import("/app.js")).logout();
  })), dim("Notifies you of job changes and low storage while this page is open.")),
  el("details", { class: "sec" }, el("summary", null, "Explore the API"), el("div", { class: "stack" },
    dim("Requests here use your session and never start work."), field("Request", request), bodyField, el("div", null, send), reply)));

  return {
    update(data) {
      const own = data.machines.filter(m => m.owner === data.me.name), agents = data.me.keys.filter(key => key.agent), soon = agents.filter(key => key.expires).sort((a, b) => a.expires - b.expires)[0];
      numbers.set([[data.me.name, data.me.agent ? "with an agent key" : data.me.admin ? "admin" : "member"], data.me.agent ? ["hidden", "needs your personal key"] : [agents.length, soon ? "first expires " + new Date(soon.expires * 1000).toLocaleDateString() : agents.length ? "none expire" : "none yet"],
        [own.length, `${own.filter(m => m.state !== "offline").length} online`], [data.me.guaranteed + " cards", data.me.can_high ? "guaranteed, high priority allowed" : "guaranteed at once"], [Math.round(100 * data.me.used_bytes / data.me.quota_bytes) + "%", "of your quota used"]]);
      lends.render(own.map(m => ({ key: m.name, cells: [machineLink(m.name), stateCell(m.state), gpuName(m.gpu), m.state === "offline" ? "offline" : m.telemetry.utilization_pct != null ? "yes" : m.kind === "cluster" ? "no" : "no, lend with --telemetry", credits(m.credits_per_hour), moment(m.last_seen), m.version && "version " + m.version] })));
      keys.render(data.me.keys.filter(key => key.agent).map(key => ({ key: key.id, cells: [key.label, key.scope === "isolated" ? "agents/" + key.id : "all my files and jobs", moment(key.last_used),
        key.expires ? { text: new Date(key.expires * 1000).toLocaleDateString(), tip: exact(key.expires) } : "no expiry",
        { sig: "", make: () => danger("Revoke", key.label, `Revoke ${key.label}? Anything using this key stops working at once.`, "keys/" + key.id) }] })));
    },
  };
}
export default { mount };
