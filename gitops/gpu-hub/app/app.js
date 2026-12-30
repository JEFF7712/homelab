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
    ? table(["Machine", "Status", "GPU", "VRAM", "RAM for jobs", "Owner", "Running for", "Last seen", "Sensor readings"], data.machines.map((machine) => [
      machine.name, element("span", machine.state, "state " + machine.state.split(" ")[0]),
      machine.gpu, machine.gpu_gib + " GB", machine.memory_gib + " GiB", machine.owner, owners.get(machine.job) || "—", machine.last_seen ? ago(machine.last_seen) : "Never",
      Object.entries(machine.telemetry || {}).map(([k,v])=>k.replaceAll("_"," ")+" "+v).join(" · ") || machine.note || "—",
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
  button.addEventListener("click", () => { selectPage(button.dataset.page); if(button.dataset.page==="storage") browse(); if(button.dataset.page==="workflows") renderWorkflows(); });
});
$("close-log").addEventListener("click", () => { openLog = null; show("log", false); });

function renderJobs(data) {
  const rows = data.jobs.filter(j=>!$("mine").checked||j.mine).map((job) => {
    const actions = element("span");
    if (job.mine) {
      actions.append(button("Details",()=>inspect(job)), " ",button("Log", async () => { openLog = { id: job.id, offset: 0 }; $("log-text").textContent = ""; }));
      if (!job.finished) actions.append(" ", button("Cancel", () => api("DELETE", "jobs/" + job.id)));
    }
    return [
      job.id, actions, job.owner, element("span", job.delivery==="uploading" ? "uploading" : job.state, "state " + job.state), job.priority,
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
  $("keys").replaceChildren(...(agents.length ? [table(["Name", "Access", "Last used","Expires",""], agents.map((item) => [
    item.label, item.scope==="isolated"?"agents/"+item.id:"Personal", item.last_used?ago(item.last_used):"Never",item.expires?new Date(item.expires*1000).toLocaleDateString():"No expiry", button("Revoke", () => api("DELETE", "keys/" + item.id)),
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
    const session = key, request=++serial;
    const data = await api("GET", "status");
    if (key !== session || request!==serial) return;
    update(data);
    show("entry", false); show("nav", true);
    $("live").textContent = "Live · " + new Date().toLocaleTimeString([], { hour12: false });
    $("live").classList.remove("stale");
    $("who").textContent = data.me.name;
    show("login", false); show("pool", true); show("logout", true);
    const focused=document.activeElement;
    const row=focused?.closest?.("tr");
    const group=focused?.closest?.("#jobs, #people, #keys");
    renderJobs(data); renderPeople(data); renderKeys(data);
    if(group && row) {
      const replacement=Array.from(group.querySelectorAll("tr")).find(r=>r.cells[0]?.textContent===row.cells[0]?.textContent);
      Array.from(replacement?.querySelectorAll("button")||[]).find(b=>b.textContent===focused.textContent)?.focus({preventScroll:true});
    }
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
  previous=latest=selectedJob=null; listing++; serial++;
  for(const id of ["details","files","transfer","preview","workflows"]) $(id).replaceChildren();
  show("details",false); $("submit-form").reset(); preset(); $("browse").reset();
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
    const made = await api("POST", "keys", { label: $("key-label").value,scope:$("scope").value,days:$("days").valueAsNumber });
    $("agent-key").textContent = made.key; show("agent-key", true);
    $("key-label").value = ""; fail(); refresh();
  } catch (error) { fail(error.message); }
});

const presets = [
  ["docker.io/library/python:3.13-slim", 'exec nvidia-smi -q > "$JOB_DIR/gpu.txt"', ""],
  ["docker.io/library/python:3.13", "exec python /work/project/main.py", "project"],
  ["docker.io/pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime", 'exec python -c \'import torch; print(torch.cuda.get_device_name())\'', ""],
  ["","",""]
];
function preset() {
  const [image, command, inputs] = presets[$("template").selectedIndex];
  $("image").value = image;
  $("command").value = command;
  $("inputs").value = inputs;
}
$("template").onchange = preset;
preset();
function spec() {
  const count = $("count").valueAsNumber;
  return {
    image: $("image").value.trim(),
    command: $("command").value ? ["sh","-c",$("command").value] : [],
    inputs: $("inputs").value.split("\n").map(x => x.trim()).filter(Boolean),
    gpu_gib: $("gpu").valueAsNumber, memory_gib: $("ram").valueAsNumber,
    cpus: $("cpu").valueAsNumber, max_hours: $("hours").valueAsNumber,
    priority: $("priority").value, machine: $("target").value || undefined,
    after: $("after").value.trim() || undefined, prefer_idle: $("idle").checked,
    ...(count > 1 ? { start: 1, end: count } : {})
  };
}
function quote(s) { return "'" + String(s).replaceAll("'", "'\\''") + "'"; }
$("generate").onclick = () => {
  const j = spec();
  const argv = ["gpu-pool", "run", "--gpu-memory", j.gpu_gib, "--memory", j.memory_gib,
    "--cpus", j.cpus, "--max-hours", j.max_hours, "--priority", j.priority,
    ...(j.machine ? ["--machine", quote(j.machine)] : []), ...(j.after ? ["--after", quote(j.after)] : []),
    ...(j.end ? ["--array","1-"+j.end] : []), ...(j.prefer_idle ? ["--prefer-idle"] : []),
    ...j.inputs.flatMap(x => ["--input",quote(x)]), quote(j.image), "--", ...j.command.map(quote)];
  $("preview").replaceChildren(element("pre",argv.join(" ")));
};
$("plan").onclick = async () => {
  try {
    const data = await api("POST","plan",spec());
    $("preview").replaceChildren(element("p", data.queued+" queued across the pool. This check estimates hardware fit now and does not reserve a card."),
      table(["Machine","VRAM","Available RAM","Fit"],data.machines.map(m => [m.name,m.gpu_gib+" GiB",m.memory_gib+" GiB",
        m.reason || (m.interrupts ? "Would interrupt work" : "Fits now")])));
  } catch (e) { $("preview").textContent = e.message; }
};
$("submit-form").onsubmit = async event => {
  event.preventDefault();
  const submit = event.submitter;
  if (submit) submit.disabled = true;
  try {
    const j = spec();
    const made = await api("POST",j.end ? "arrays" : "jobs",j);
    $("preview").textContent = "Submitted " + (made.ids || [made.id]).join(", ");
    await refresh();
  } catch (e) { $("preview").textContent = e.message; }
  finally { if (submit) submit.disabled = false; }
};

let selectedJob = null;
async function inspect(job) {
  selectedJob = job.id;
  const path = "jobs/"+job.id;
  const [attempts, saves] = await Promise.all([api("GET",path+"/attempts"),api("GET",path+"/checkpoints")]);
  if (selectedJob !== job.id) return;
  const box = $("details");
  box.replaceChildren(element("h2", "Job "+job.id),
    button("Results", async () => { $("folder").value = path; selectPage("storage"); await browse(); }),
    " ",button("Close", async () => { selectedJob=null; show("details",false); }));
  if (job.finished) box.append(" ",button("Rerun",async () => {
    const result=await api("POST",path+"/rerun",{});
    box.append(element("p","Submitted "+result.id));
  }));
  box.append(element("h3","Prior attempts"), attempts.length ? table(["Attempt","Machine","Seconds","Outcome","Exit","Reason"],
    attempts.map(a => [a.attempt,a.machine,Math.round(a.ended-(a.started||a.assigned)),a.outcome,a.exit_code,a.reason])) : element("p","No completed attempts."));
  box.append(element("h3","Checkpoints"), saves.length ? table(["Version","Saved","Files","Size",""],saves.map(c => [
    c.generation,ago(c.created),c.files,bytes(c.bytes),c.generation==="previous" && (job.finished||job.state==="queued") ?
    button("Restore",async () => { if (confirm("Restore the previous checkpoint?")) { await api("POST",path+"/checkpoints",{generation:"previous"}); await inspect(job); } }) : ""
  ])) : element("p","No checkpoints yet."));
  box.hidden=false;
  box.scrollIntoView({block:"nearest"});
}

function bytes(n) { return n < 1024 ? n+" B" : n < 1048576 ? (n/1024).toFixed(1)+" KiB" : n < 1073741824 ? (n/1048576).toFixed(1)+" MiB" : (n/1073741824).toFixed(2)+" GiB"; }
async function transfer(method,query,body) {
  const response=await fetch("/api/files/content?"+new URLSearchParams(query),{method,headers:{Authorization:"Bearer "+key},body});
  if (!response.ok) throw new Error((await response.json()).error || "Transfer failed");
  return response;
}
async function hash(data) {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",data)),b=>b.toString(16).padStart(2,"0")).join("");
}
async function download(item) {
  if (item.size > 128*1024*1024) throw new Error("Use gpu-pool get for files larger than 128 MiB.");
  const data = await (await transfer("GET",{path:item.path})).arrayBuffer();
  if (data.byteLength!==item.size || await hash(data)!==item.sha256) throw new Error("File changed. Refresh before downloading.");
  const link=element("a");
  link.download=item.path.split("/").pop();
  link.href=URL.createObjectURL(new Blob([data]));
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),30000);
}
let listing=0;
async function browse() {
  const request=++listing;
  try {
    const items=await api("GET","files?"+new URLSearchParams({path:$("folder").value.trim()}));
    if (request!==listing) return;
    $("files").replaceChildren(items.length ? table(["Path","Size","Modified","Actions"],items.slice(0,500).map(f=>{
      const actions=element("span");
      actions.append(button("Download",()=>download(f))," ",button("Delete",async()=>{
        if(confirm("Delete "+f.path+"?")) { await api("DELETE","files?"+new URLSearchParams({path:f.path})); await browse(); }
      }));
      return [f.path,bytes(f.size),new Date(f.mtime*1000).toLocaleString(),actions];
    })) : element("p","No files in this folder."));
    if (items.length>500) $("files").prepend(element("p","Showing the first 500 files. Choose a narrower folder to see more."));
  } catch (e) { $("files").textContent=e.message; }
}
$("browse").onsubmit=e=>{e.preventDefault();browse();};
$("send").onclick=async()=>{
  const file=$("upload").files[0], session=key;
  if (!file) return;
  $("send").disabled=true;
  try {
    if(file.size>128*1024*1024) throw new Error("Use gpu-pool put for files larger than 128 MiB.");
    const path=[$("folder").value.trim().replace(/\/+$/,""),file.name].filter(Boolean).join("/");
    const existing=await api("GET","files?"+new URLSearchParams({path}));
    if(existing.length && !confirm("Replace "+path+"?")) return;
    const upload=crypto.randomUUID().replaceAll("-",""),sha256=await hash(await file.arrayBuffer());
    let offset=0;
    do {
      if(key!==session) return;
      const part=file.slice(offset,offset+8*1024*1024);
      $("transfer").textContent="Uploading "+bytes(offset)+" of "+bytes(file.size);
      await transfer("PUT",{path,offset,total:file.size,mtime:file.lastModified/1000,upload,sha256},part);
      offset+=part.size;
    } while(offset<file.size);
    $("transfer").textContent="Uploaded "+path;
    await browse(); await refresh();
  } catch(e) { $("transfer").textContent=e.message; }
  finally { $("send").disabled=false; }
};
let latest, previous, serial=0;
$("mine").onchange=()=>renderJobs(latest);
$("notify").onclick=async()=>{
  if(!("Notification" in window)) return fail("This browser does not offer notifications.");
  const enabled=localStorage.getItem("gpu-notify")===keyName() ? false : await Notification.requestPermission()==="granted";
  if(enabled) localStorage.setItem("gpu-notify",keyName()); else localStorage.removeItem("gpu-notify");
  notificationLabel();
};
function keyName() { return latest?.me.name; }
function notificationLabel() {
  $("notify").textContent=localStorage.getItem("gpu-notify")===keyName() ? "Disable browser notifications" : "Enable browser notifications";
}
function update(data) {
  if(previous && previous.me.name===data.me.name && localStorage.getItem("gpu-notify")===data.me.name && window.Notification?.permission==="granted") {
    const before=new Map(previous.jobs.filter(j=>j.mine).map(j=>[j.id,j]));
    for(const j of data.jobs.filter(j=>j.mine)) {
      const old=before.get(j.id);
      if(old && (old.state!==j.state || j.interruptions>old.interruptions)) {
        try { new Notification("GPU job "+j.id+" · "+j.state,{tag:j.id}); } catch {}
      }
    }
    if(previous.me.used_bytes<previous.me.quota_bytes*.8 && data.me.used_bytes>=data.me.quota_bytes*.8) {
      try { new Notification("GPU pool storage is over 80% full"); } catch {}
    }
  }
  latest=data;
  notificationLabel();
  if (!previous || previous.me.name!==data.me.name) $("folder").value=data.me.prefix||"";
  if (!previous || JSON.stringify(previous.machines.map(m=>m.name))!==JSON.stringify(data.machines.map(m=>m.name))) {
    const target=$("target"), prior=target.value;
    target.replaceChildren(new Option("Automatic",""),...data.machines.map(m=>new Option(m.name,m.name)));
    target.value=data.machines.some(m=>m.name===prior)?prior:"";
  }
  $("high").disabled=!data.me.can_high;
  $("usage").textContent=bytes(data.me.used_bytes)+" / "+bytes(data.me.quota_bytes);
  previous=data;
}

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
setInterval(() => { if (!document.hidden || localStorage.getItem("gpu-notify")===keyName()) refresh(); }, 5000);
