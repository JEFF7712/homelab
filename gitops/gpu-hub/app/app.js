"use strict";
// Everything from the server is shown as text, never as HTML.
const $ = (id) => document.getElementById(id);
const store = "gpu-pool-key";
let key = localStorage.getItem(store) || "";
let openLog = null;
const sensorSeries = new Map();
function updateSensors(machines) {
  const area=$("live-charts");
  area.replaceChildren();
  for (const m of machines) {
    const t=m.telemetry || {};
    const total=t.gpu_total_mib || 1024*m.gpu_gib;
    const fields=[
      ["Utilization",t.utilization_pct,100,"%"],
      ["Temperature",t.temperature_c,110," °C"],
      ["VRAM used",t.free_vram_mib==null ? null : Math.max(0,total-t.free_vram_mib),total," MiB"]
    ];
    for (const [label,value,limit,unit] of fields) {
      const id=m.name+"/"+label;
      if (!Number.isFinite(value)) { sensorSeries.delete(id); continue; }
      const points=sensorSeries.get(id) || [];
      points.push(value);
      if (points.length>60) points.shift();
      sensorSeries.set(id,points);
      const figure=element("figure");
      const canvas=element("canvas");
      canvas.width=480; canvas.height=100;
      const ctx=canvas.getContext("2d");
      ctx.fillStyle=getComputedStyle(document.body).getPropertyValue("--blue").trim();
      points.forEach((v,i)=>{
        const height=Math.max(1,Math.min(100,100*v/limit));
        ctx.fillRect(480-8*(points.length-i),100-height,7,height);
      });
      figure.append(element("figcaption",m.name+" · "+label+" "+value+unit),canvas);
      area.append(figure);
    }
  }
}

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
  updateSensors(data.machines);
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
      machine.gpu + " (" + machine.profile + ")", machine.gpu_gib + " GB", machine.memory_gib + " GiB", machine.owner, owners.get(machine.job) || "—", machine.last_seen ? ago(machine.last_seen) : "Never",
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
  button.addEventListener("click", () => { selectPage(button.dataset.page); if(button.dataset.page==="storage") browse(); if(button.dataset.page==="workflows") renderWorkflows(); if(button.dataset.page==="capacity") renderCapacity(); });
});
function closeLog() {
  openLog = null;
  $("log-query").value = "";
  $("log-matches").textContent = $("log-text").textContent = $("log-title").textContent = "";
  show("log", false);
}
$("close-log").addEventListener("click", closeLog);
function displayState(job) {
  return job.delivery === "uploading" ? "uploading" : job.state;
}

function renderJobs(data) {
  const query = $("job-query").value.trim().toLowerCase();
  const state = $("job-state").value;
  const priority = $("job-priority").value;
  const mine = $("mine").checked;
  const rows = data.jobs.filter(job =>
    (!mine || job.mine) && (!state || state === displayState(job)) &&
    (!priority || priority === job.priority) &&
    (!query || [job.id, job.owner, job.machine, job.image, job.reason].some(value => value?.toLowerCase().includes(query)))
  ).map((job) => {
    const actions = element("span");
    if (job.mine) {
      actions.append(button("Details",()=>inspect(job)), " ",button("Log", async () => {
        closeLog();
        openLog = { id: job.id, offset: 0, text: "" };
        $("log-title").textContent = "Loading log for " + job.id;
        show("log", true);
        $("log").scrollIntoView({block: "nearest"});
      }));
      if (!job.finished) actions.append(" ", button("Cancel", () => api("DELETE", "jobs/" + job.id)));
    }
    return [
      job.id, actions, job.owner, element("span", displayState(job), "state " + job.state), job.priority,
      job.machine || (job.gpu_gib ? `needs ${job.gpu_gib} GB` : ""),
      ago(job.finished || job.running_at || job.created), job.reason || "",
    ];
  });
  $("job-count").textContent = rows.length + " of " + data.jobs.length + " visible jobs";
  $("jobs").replaceChildren(rows.length
    ? table(["Job", "", "Owner", "State", "Priority", "Machine", "Since", "Note"], rows)
    : element("p", data.jobs.length ? "No jobs match your filters." : "No jobs yet.", "empty soft"));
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

function filterLog() {
  if (!openLog) return;
  const query = $("log-query").value.toLowerCase();
  const box = $("log-text");
  if (!query) {
    box.textContent = openLog.text;
    $("log-matches").textContent = "";
    return;
  }
  const text = openLog.text;
  let matches = 0, shown = "";
  for (let start = 0; start < text.length;) {
    const newline = text.indexOf("\n", start);
    const end = newline === -1 ? text.length : newline + 1;
    const line = text.slice(start, end);
    if (line.toLowerCase().includes(query)) {
      matches++;
      shown += line;
    }
    start = end;
  }
  box.textContent = shown;
  $("log-matches").textContent = matches + (matches === 1 ? " matching line" : " matching lines");
}

let searchTimer;
$("log-query").oninput = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(filterLog, 150);
};
$("log-filter").onsubmit = event => { event.preventDefault(); filterLog(); };
$("log-filter").onreset = event => { event.preventDefault(); $("log-query").value = ""; filterLog(); };

async function readLog() {
  if (!openLog) return;
  const current = openLog;
  const offset = current.offset;
  const part = await api("GET", `jobs/${current.id}/log?offset=${offset}`);
  if (openLog !== current || current.offset !== offset) return;
  current.offset = part.offset;
  $("log-title").textContent = `Log of ${current.id} (${part.state})`;
  const box = $("log-text");
  const atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 20;
  if (part.text) {
    current.text += part.text;
    if ($("log-query").value) filterLog();
    else box.append(part.text);
    if (atEnd) box.scrollTop = box.scrollHeight;
  }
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
  $("example-result").textContent="";
  sensorSeries.clear(); $("live-charts").replaceChildren();
  previous=latest=selectedJob=null; listing++; serial++;
  for(const id of ["details","files","transfer","preview","workflows","capacity"]) $(id).replaceChildren();
  show("details",false); $("submit-form").reset(); preset(); $("browse").reset();
  key = ""; closeLog(); $("job-filters").reset(); localStorage.removeItem(store);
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

// Pin verified image manifests. For software with site-specific layouts,
// leave the image required and explain the contract next to the command.
const torchImage = "docker.io/pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime@sha256:c8268a92a69bd500f8be0e665b2630ee006dadaf7bfbc24249141b15ff622755";
const presets = [
  {
    name: "GPU inventory",
    image: "docker.io/library/python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f",
    command: 'exec nvidia-smi -q > "$JOB_DIR/gpu.txt"',
    help: "No inputs. Save the assigned card’s NVIDIA report to gpu.txt.",
  },
  {
    name: "Python script",
    image: "docker.io/library/python:3.13@sha256:c755b9da2bbf247d2ee0b9ea65436657f28b6e16fe086a8f5a3db99eea1d46de",
    command: "exec python /work/project/main.py", inputs: "project",
    help: "Upload project/main.py and its dependencies. This Python image has no GPU packages. Write outputs under os.environ['JOB_DIR'].",
  },
  {
    name: "PyTorch CUDA check", image: torchImage,
    command: 'exec python -c \'import torch; print(torch.cuda.get_device_name())\' > "$JOB_DIR/device.txt"',
    help: "No inputs. Confirm CUDA is usable from PyTorch and save the device name.",
  },
  {
    name: "PyTorch training", image: torchImage, gpu: 4, ram: 4,
    help: "No inputs. Fit a small linear regression on synthetic CUDA tensors. Resume from the most recent model.pt checkpoint.",
    command: `exec python -u - <<'PY'
import os
from pathlib import Path
import torch

torch.manual_seed(42)
out = Path(os.environ["JOB_DIR"])
x = torch.randn(8192, 32, device="cuda")
y = x.sum(dim=1, keepdim=True)
model = torch.nn.Linear(32, 1, device="cuda")
optimizer = torch.optim.SGD(model.parameters(), lr=0.03)
start = 0
if (out / "model.pt").exists():
    state = torch.load(out / "model.pt", weights_only=True)
    model.load_state_dict(state["model"])
    start = state["step"]
for step in range(start, 200):
    optimizer.zero_grad()
    loss = torch.nn.functional.mse_loss(model(x), y)
    loss.backward()
    optimizer.step()
    if (step + 1) % 20 == 0:
        print(step + 1, loss.item())
        torch.save({"model": model.state_dict(), "step": step + 1}, out / "model.tmp")
        (out / "model.tmp").replace(out / "model.pt")
PY`,
  },
  {
    name: "Blender · Cycles CUDA", gpu: 4, ram: 6, inputs: "scene",
    command: 'exec blender -b /work/scene/main.blend -E CYCLES -o "$JOB_DIR/frame-####" -F PNG -f "${GPU_POOL_INDEX:-1}" -- --cycles-device CUDA',
    help: "Supply a Linux image with sh and a CUDA-enabled Blender build on PATH. Upload scene/main.blend with packed assets. One job renders frame 1. An array renders one PNG per index.",
  },
  {
    name: "FFmpeg · H.264 NVENC", gpu: 2, video: true, inputs: "media",
    image: "docker.io/linuxserver/ffmpeg@sha256:03edd818f750c2b144872eac9de11396efec9502fecebe4ad3491c84382dd07d",
    command: 'ffmpeg -nostdin -y -i /work/media/input.mp4 -c:v h264_nvenc -c:a aac -f mp4 "$JOB_DIR/video.tmp" && mv "$JOB_DIR/video.tmp" "$JOB_DIR/video.mp4"',
    help: "Upload media/input.mp4. Choose a GPU with H.264 encoding and video libraries available. Check fit cannot detect encoder support.",
  },
  {
    name: "Whisper transcription", gpu: 4, ram: 4, inputs: "audio",
    command: 'exec whisper /work/audio/input.wav --device cuda --model /work/audio/base.pt --output_format txt --output_dir "$JOB_DIR"',
    help: "Supply a Linux image with sh, CUDA PyTorch, OpenAI Whisper and FFmpeg on PATH. Upload audio/input.wav and trusted Whisper weights at audio/base.pt.",
  },
  {
    name: "CUDA Python · CuPy", gpu: 2,
    image: "docker.io/cupy/cupy@sha256:3366bf57364bf8a735c1b028154d5ef3807f4fbbd1bec574e4fe0b76a8b3678c",
    command: `exec python3 - <<'PY'
import os
import cupy as cp

matrix = cp.arange(1024**2, dtype=cp.float32).reshape(1024, 1024)
cp.save(os.path.join(os.environ["JOB_DIR"], "product.npy"), matrix @ matrix.T)
PY`,
    help: "No inputs. Multiply two matrices on the GPU and save product.npy in NumPy format.",
  },
  {
    name: "ComfyUI batch", gpu: 8, ram: 8, inputs: "batch",
    command: 'exec python /work/batch/render.py',
    help: "Supply a Linux image with sh, Python and ComfyUI in /opt/ComfyUI, including the models and nodes your workflows require. Upload docs/examples/gpu-pool/batch as batch with exported API-format JSON workflows containing SaveImage nodes.",
  },
  {
    name: "LLM inference · llama.cpp", gpu: 8, ram: 8, inputs: "inference",
    command: 'exec llama-cli -m /work/inference/model.gguf -f /work/inference/prompt.txt -ngl 99 -n 256 --no-conversation --no-display-prompt > "$JOB_DIR/answer.txt"',
    help: "Supply a Linux image with sh and a CUDA build of llama-cli on PATH. Upload inference/model.gguf and inference/prompt.txt. Adjust VRAM, RAM and the number of offloaded layers for your model.",
  },
  {
    name: "Custom image",
    help: "Choose a supported public image. Shell commands require sh. Leave the command empty for the image entrypoint.",
  },
];
$("template").replaceChildren(...presets.map(item => new Option(item.name, item.name)));
function preset() {
  const item = presets[$("template").selectedIndex];
  $("image").value = item.image || "";
  $("image").placeholder = item.image ? "Public image" : "Supply a compatible public image";
  $("template-help").textContent = item.help;
  $("command").value = item.command || "";
  $("command").rows = Math.min(12, Math.max(3, $("command").value.split("\n").length));
  $("inputs").value = item.inputs || "";
  $("video").checked = !!item.video;
  $("gpu").value = item.gpu || 0;
  $("ram").value = item.ram || 2;
  $("preview").replaceChildren();
}
$("template").onchange = preset;
preset();
function spec() {
  const count = $("count").valueAsNumber;
  return {
    image: $("image").value.trim(),
    command: $("command").value ? ["sh","-c",$("command").value] : [],
    env: $("video").checked ? { NVIDIA_DRIVER_CAPABILITIES: "compute,utility,video" } : {},
    gpu_name: $("gpu-name").value.trim() || undefined,
    min_compute: $("min-compute").value.trim() || undefined,
    min_driver: $("min-driver").value.trim() || undefined,
    inputs: $("inputs").value.split("\n").map(x => x.trim()).filter(Boolean),
    gpu_gib: $("gpu").valueAsNumber, memory_gib: $("ram").valueAsNumber,
    cpus: $("cpu").valueAsNumber, max_hours: $("hours").valueAsNumber,
    priority: $("priority").value, machine: $("target").value || undefined,
    fastest: $("fastest").checked, after: $("after").value.trim() || undefined, prefer_idle: $("idle").checked,
    ...(count > 1 ? { start: 1, end: count } : {})
  };
}
function quote(s) { return "'" + String(s).replaceAll("'", "'\\''") + "'"; }
$("generate").onclick = () => {
  if (!$("submit-form").reportValidity()) return;
  const j = spec();
  const argv = ["gpu-pool", "run", "--gpu-memory", j.gpu_gib, "--memory", j.memory_gib,
    "--cpus", j.cpus, "--max-hours", j.max_hours, "--priority", j.priority,
    ...(j.gpu_name ? ["--gpu-name", quote(j.gpu_name)] : []),
    ...(j.min_compute ? ["--min-compute", quote(j.min_compute)] : []),
    ...(j.min_driver ? ["--min-driver", quote(j.min_driver)] : []),
    ...Object.entries(j.env).flatMap(([name, value]) => ["--env", quote(name + "=" + value)]),
    ...(j.machine ? ["--machine", quote(j.machine)] : []), ...(j.after ? ["--after", quote(j.after)] : []),
    ...(j.fastest ? ["--fastest"] : []), ...(j.end ? ["--array","1-"+j.end] : []), ...(j.prefer_idle ? ["--prefer-idle"] : []),
    ...j.inputs.flatMap(x => ["--input",quote(x)]), quote(j.image), "--", ...j.command.map(quote)];
  $("preview").replaceChildren(element("pre",argv.join(" ")));
};
$("plan").onclick = async () => {
  try {
    const requirements = spec();
    const data = await api("POST","plan",requirements);
    const filters = [
      requirements.gpu_name && "Model contains " + requirements.gpu_name,
      requirements.min_compute && "Compute ≥ " + requirements.min_compute,
      requirements.min_driver && "Driver ≥ " + requirements.min_driver,
    ].filter(Boolean);
    $("preview").replaceChildren(element("p", data.queued+" queued across the pool. "+(data.estimated_wait_seconds==null ? "Insufficient recent history for a wait estimate." : "Estimated wait ~"+Math.ceil(data.estimated_wait_seconds/60)+" min based on recent jobs.")+" Placement can change."),
      ...(filters.length ? [element("p", filters.join(" · "), "soft")] : []),
      table(["Machine","GPU","Compute","Driver","VRAM","Available RAM","Credits/h","Fit"],data.machines.map(m => [m.name,m.gpu || "—",m.compute_capability || "—",m.driver || "—",m.gpu_gib+" GiB",m.memory_gib+" GiB",m.credits_per_hour,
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
  box.append(element("h3","Prior attempts"), attempts.length ? table(["Attempt","Machine","Seconds","Outcome","Exit","Reason","Hardware and runtime"],
    attempts.map(a => {
      const info = element("details");
      info.append(element("summary", a.gpu || "Details"));
      const fields = [
        ["VRAM", a.gpu_gib && a.gpu_gib + " GiB"], ["Driver", a.driver],
        ["Compute capability", a.compute_capability], ["Backend", a.backend],
        ["Helper", a.helper_version], ["Image digest", a.image_digest], ["Image ID", a.image_id],
      ];
      for (const [name, value] of fields) info.append(element("p", name + " · " + (value || "Unknown"), "caption"));
      return [a.attempt,a.machine,Math.round(a.ended-(a.started||a.assigned)),a.outcome,a.exit_code,a.reason,info];
    })) : element("p","No completed attempts."));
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
function filterJobs() { if (latest) renderJobs(latest); }
$("mine").onchange = filterJobs;
$("job-filters").oninput = filterJobs;
$("job-filters").onsubmit = event => { event.preventDefault(); filterJobs(); };
$("job-filters").onreset = event => {
  event.preventDefault();
  $("job-query").value = $("job-state").value = $("job-priority").value = "";
  $("mine").checked = false;
  filterJobs();
};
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

// A flat, explicit file selection keeps editor state and hidden files local.
let sources=[];
$("example").onchange=()=>show("example-label",$("example").selectedIndex===0);
$("example-run").onclick=async()=>{
  const session=key;
  try {
    const reply=$("example").selectedIndex===0 ?
      await api("POST","plan",JSON.parse($("example-body").value)) :
      await api("GET","capacity");
    if(key===session) $("example-result").textContent=JSON.stringify(reply,null,2);
  } catch (e) { if(key===session) $("example-result").textContent=e.message; }
  show("example-result",true);
};
function selectSources(items) {
  sources=Array.from(items);
  const valid=sources.length<=100 && sources.some(f=>f.name==="main.py") &&
    new Set(sources.map(f=>f.name)).size===sources.length &&
    sources.every(f=>/^[A-Za-z0-9_-][A-Za-z0-9._ -]*$/.test(f.name) &&
      !/\.(pem|key|env|p12)$/i.test(f.name) && f.size<=128*1024*1024);
  $("prepare").disabled=!valid;
  $("source-review").textContent=(valid ? "Review before sharing — " : "Select main.py and up to 99 unique regular files, at most 128 MiB each. Exclude hidden files and keys. ")+sources.map(f=>f.name).join(", ");
}
$("source-files").onchange=e=>selectSources(e.target.files);
$("drop").ondragover=e=>e.preventDefault();
$("drop").ondrop=e=>{e.preventDefault();selectSources(e.dataTransfer.files);};
$("prepare").onclick=async()=>{
  const session=key, files=sources;
  const path=[latest.me.prefix,"project-"+crypto.randomUUID().slice(0,12)].filter(Boolean).join("/");
  $("prepare").disabled=true;
  try {
    for(const f of files) {
      const upload=crypto.randomUUID().replaceAll("-",""), sha256=await hash(await f.arrayBuffer());
      let offset=0;
      do {
        if(session!==key) return;
        $("source-review").textContent="Uploading "+f.name+" · "+bytes(offset)+" / "+bytes(f.size);
        const part=f.slice(offset,offset+8*1024*1024);
        await transfer("PUT",{path:path+"/"+f.name,offset,total:f.size,mtime:f.lastModified/1000,upload,sha256},part);
        offset+=part.size;
      } while(offset<f.size);
    }
    if(session!==key) return;
    $("template").selectedIndex=1; preset();
    $("inputs").value=path;
    $("command").value="cd "+quote("/work/"+path)+" || exit 1\n"+
      (files.some(f=>f.name==="requirements.txt") ? "python -m pip install --no-input --target /tmp/deps -r requirements.txt || exit 1\nexport PYTHONPATH=/tmp/deps\n" : "")+
      "exec python main.py";
    $("source-review").textContent="Uploaded "+path+". Review the command and machine before submitting.";
  } catch(e) { $("source-review").textContent=e.message; $("prepare").disabled=false; }
};
