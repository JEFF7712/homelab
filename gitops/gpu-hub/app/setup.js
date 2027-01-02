import { $, api, ask, button, credits, el, field, gpuName, moment, state, stateCell, table } from "/core.js";
import { figures } from "/charts.js";
import { machineLink } from "/overview.js";
import { TIPS } from "/tips.js";
import { copier, dim, heading, num } from "/transfer.js";

const section = (title, ...rest) => el("section", { class: "sec stack" }, heading("h2", title), rest);
const command = text => el("div", null, el("pre", { tabindex: "0", style: { "margin-bottom": "12px" } }, text), copier(() => text));

function mount(root) {
  const { me } = state.data, home = location.origin, demo = $("demo-tag");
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
  root.append(heading("h1", "Setup"), numbers.node, section("Your machines", lends.node),
  el("div", { class: "cols" },
    section("Install", demo ? dim("A real pool shows the command that installs its helper here. This demo has nothing to install.") : [dim("On Linux, or in WSL on Windows. Have your key ready."),
      command(`mkdir -p ~/.local/bin\ncurl -fsSL ${home}/gpu-pool -o ~/.local/bin/gpu-pool\nchmod +x ~/.local/bin/gpu-pool\n~/.local/bin/gpu-pool login --url ${home}`),
      dim("For an AI agent, ", el("a", { href: "#/agents" }, "make it a key of its own"), " instead of sharing yours.")]),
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
    },
  };
}
export default { mount };
