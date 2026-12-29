"use strict";
// Everything from the server is shown as text, never as HTML.
const $ = (id) => document.getElementById(id);
const store = "gpu-pool-key";
let key = localStorage.getItem(store) || "";
let openLog = null;

function show(id, on) { $(id).hidden = !on; }
function fail(message) { $("error").textContent = message || ""; show("error", Boolean(message)); }

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function api(method, path, body) {
  const response = await fetch("/api/" + path, {
    method,
    headers: { Authorization: "Bearer " + key, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error || "The pool did not answer. Try again in a minute.");
    error.status = response.status;
    throw error;
  }
  return data;
}

function table(headings, rows) {
  const box = element("div", null, "scroll");
  const grid = element("table");
  const head = element("tr");
  headings.forEach((heading) => head.append(element("th", heading)));
  grid.append(head);
  rows.forEach((cells) => {
    const row = element("tr");
    cells.forEach((cell) => {
      const data = element("td");
      data.append(cell instanceof Node ? cell : document.createTextNode(cell ?? ""));
      row.append(data);
    });
    grid.append(row);
  });
  box.append(grid);
  return box;
}

function ago(seconds) {
  const minutes = Math.max(0, Math.round((Date.now() / 1000 - seconds) / 60));
  if (minutes < 60) return minutes + " min ago";
  if (minutes < 2880) return Math.round(minutes / 60) + " h ago";
  return Math.round(minutes / 1440) + " days ago";
}

function button(label, action) {
  const node = element("button", label);
  node.type = "button";
  node.addEventListener("click", async () => {
    node.disabled = true;
    try { await action(); fail(); await refresh(); } catch (error) { fail(error.message); }
    node.disabled = false;
  });
  return node;
}

function renderRanking(id, totals) {
  const ranking = Object.entries(totals)
    .filter(([, value]) => value > 0)
    .sort(([a, x], [b, y]) => y - x || a.localeCompare(b));
  const rows = ranking.map(([name, hours], index) => {
    const row = element("div", null, "rank");
    const track = element("div", null, "track");
    const fill = element("i");
    fill.style.width = (100 * hours / ranking[0][1]) + "%";
    track.append(fill);
    row.append(element("small", String(index + 1).padStart(2, "0")), element("span", name),
      track, element("b", hours < 0.01 ? "<0.01" : hours.toLocaleString(undefined, { maximumFractionDigits: 2 })));
    return row;
  });
  $(id).replaceChildren(...rows);
  if (!rows.length) $(id).append(element("p", id === "used" ? "No GPU time recorded yet." : "No compute lent yet.", "soft"));
}

function renderOverview(data) {
  const available = data.machines.filter((machine) => machine.state === "free");
  const memory = available.reduce((sum, machine) => sum + machine.gpu_gib, 0);
  $("free").replaceChildren(String(available.length), element("small", " / " + data.machines.length));
  $("vram").replaceChildren(String(memory), element("small", " GB"));
  for (const state of ["running", "queued"]) {
    $(state).textContent = data.jobs.filter((job) => job.state === state).length;
  }
  renderRanking("used", data.week.used);
  renderRanking("lent", data.week.lent);
  const owners = new Map(data.jobs.map((job) => [job.id, job.owner]));
  $("machines").replaceChildren(data.machines.length
    ? table(["Machine", "Status", "GPU", "VRAM", "Owner", "Running for"], data.machines.map((machine) => [
      machine.name, element("span", machine.state, "state " + machine.state.split(" ")[0]),
      machine.gpu, machine.gpu_gib + " GB", machine.owner, owners.get(machine.job) || "—",
    ]))
    : element("p", "No machines registered yet.", "empty soft"));
}

function selectPage(page) {
  document.querySelectorAll("nav button").forEach((button) => {
    const selected = button.dataset.page === page;
    show(button.dataset.page, selected);
    if (selected) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  });
}

document.querySelectorAll("nav button").forEach((button) => {
  button.addEventListener("click", () => selectPage(button.dataset.page));
});
$("close-log").addEventListener("click", () => { openLog = null; show("log", false); });

function renderJobs(data) {
  const rows = data.jobs.map((job) => {
    const actions = element("span");
    if (job.mine) {
      actions.append(button("Log", async () => { openLog = { id: job.id, offset: 0 }; $("log-text").textContent = ""; }));
      if (!job.finished) actions.append(" ", button("Cancel", () => api("DELETE", "jobs/" + job.id)));
    }
    return [
      job.id, actions, job.owner, element("span", job.state, "state " + job.state), job.priority,
      job.machine || (job.gpu_gib ? `needs ${job.gpu_gib} GB` : ""),
      ago(job.finished || job.running_at || job.created), job.reason || "",
    ];
  });
  $("jobs").replaceChildren(rows.length
    ? table(["Job", "", "Owner", "State", "Priority", "Machine", "Since", "Note"], rows)
    : element("p", "Nothing is queued or running.", "empty soft"));
}

function renderPeople(data) {
  const admin = data.me.admin;
  $("people").replaceChildren(table(
    ["Name", "Balance", "Share", "Jobs guaranteed", ...(admin ? [""] : [])],
    data.people.map((person) => [
      person.name, String(person.balance), "×" + person.weight, String(person.guaranteed),
      ...(admin ? [person.name === data.me.name ? "" : button("Remove", async () => {
        if (confirm(`Remove ${person.name}? Their key, machines and running Jobs stop at once.`)) {
          await api("DELETE", "people/" + person.name);
        }
      })] : []),
    ]),
  ));
  show("admin", admin);
}

function renderKeys(data) {
  show("keys-section", !data.me.agent);
  const agents = data.me.keys.filter((item) => item.agent);
  $("keys").replaceChildren(...(agents.length ? [table(["Name", "Made", ""], agents.map((item) => [
    item.label, ago(item.created), button("Revoke", () => api("DELETE", "keys/" + item.id)),
  ]))] : []));
}

async function readLog() {
  if (!openLog) return;
  const current = openLog;
  const part = await api("GET", `jobs/${current.id}/log?offset=${current.offset}`);
  if (openLog !== current) return;
  current.offset = part.offset;
  $("log-title").textContent = `Log of ${current.id} (${part.state})`;
  const box = $("log-text");
  const atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 20;
  box.append(part.text);
  if (atEnd) box.scrollTop = box.scrollHeight;
  show("log", true);
}

async function refresh() {
  if (!key || !$("join").hidden) { show("entry", true); show("login", $("join").hidden); show("pool", false); return; }
  try {
    const session = key;
    const data = await api("GET", "status");
    if (key !== session) return;
    show("entry", false); show("nav", true);
    $("live").textContent = "Live · " + new Date().toLocaleTimeString([], { hour12: false });
    $("live").classList.remove("stale");
    $("who").textContent = data.me.name;
    show("login", false); show("pool", true); show("logout", true);
    // Rebuilding a button under the pointer would swallow the click.
    if (!document.activeElement?.closest?.("#jobs, #people, #keys")) { renderJobs(data); renderPeople(data); renderKeys(data); }
    renderOverview(data);
    await readLog();
    fail();
  } catch (error) {
    $("live").textContent = "Disconnected";
    $("live").classList.add("stale");
    if (error.status === 401) { logout(); fail("That key is unknown or was replaced."); } else fail(error.message);
  }
}

function logout() {
  key = ""; openLog = null; localStorage.removeItem(store);
  $("who").textContent = "";
  selectPage("overview");
  show("entry", true);
  ["new-key", "agent-key", "invite-link", "log-text"].forEach((id) => $(id).textContent = "");
  ["nav", "pool", "logout", "welcome", "log", "agent-key", "invite-link"].forEach((id) => show(id, false));
  show("login", true);
}

$("logout").addEventListener("click", logout);
$("login-form").addEventListener("submit", (event) => {
  event.preventDefault();
  key = $("key").value.trim(); $("key").value = "";
  localStorage.setItem(store, key);
  refresh();
});
$("invite-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const { link } = await api("POST", "people", { name: $("invite-name").value });
    $("invite-link").textContent = link; show("invite-link", true);
    $("invite-name").value = ""; fail(); refresh();
  } catch (error) { fail(error.message); }
});

$("key-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const made = await api("POST", "keys", { label: $("key-label").value });
    $("agent-key").textContent = made.key; show("agent-key", true);
    $("key-label").value = ""; fail(); refresh();
  } catch (error) { fail(error.message); }
});

const code = new URLSearchParams(location.hash.slice(1)).get("join");
if (code) {
  history.replaceState(null, "", "/");
  show("join", true);
  $("accept").addEventListener("click", async () => {
    $("accept").disabled = true;
    try {
      const joined = await api("POST", "join", { code });
      key = joined.key; localStorage.setItem(store, key);
      $("new-key").textContent = key; show("welcome", true); show("join", false);
      refresh();
    } catch (error) { fail(error.message); $("accept").disabled = false; }
  });
}
$("setup-install").textContent = [
  "mkdir -p ~/.local/bin",
  `curl -fsSL ${location.origin}/gpu-pool -o ~/.local/bin/gpu-pool`,
  "chmod +x ~/.local/bin/gpu-pool",
  "gpu-pool login",
].join("\n");
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 5000);
