import { api, button, credits, el, field, gpuName, quote, refresh, say, state, table } from "/core.js";
import { TIPS } from "/tips.js";
import { LIMIT, copier, dim, form, heading, input, num, number, onDrop, picker, plural, status, upload } from "/transfer.js";

// Pinned by digest. Images that vary by site stay blank.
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

const VIDEO = "compute,utility,video";
// Request field: command-line flag and its default.
const FLAGS = { gpu_gib: ["gpu-memory", 0], memory_gib: ["memory", 2], cpus: ["cpus", 2], max_hours: ["max-hours", 6], priority: ["priority", "normal"],
  machine: ["machine"], gpu_name: ["gpu-name"], min_compute: ["min-compute"], min_driver: ["min-driver"], after: ["after"] };

function problem(files) {
  const names = files.map(file => file.name);
  const odd = files.find((file, i) => names.indexOf(file.name) < i || file.size > LIMIT || !/^[A-Za-z0-9_-][A-Za-z0-9._ -]*$/.test(file.name) || /\.(pem|key|env|p12)$/i.test(file.name));
  return odd ? `Leave out ${odd.name}. Hidden, repeated or oddly named files, keys and files over 128 MiB can’t go here.`
    : files.length > 100 ? "Choose at most 100 files." : names.includes("main.py") ? "" : "Include a main.py for the job to run.";
}

function build() {
  const { me } = state.data;
  const text = (name, props) => input(name, { required: false, maxlength: "80", ...props });
  const version = (label, name, sample, pattern, tip) => field(label, text(name, { placeholder: sample, pattern, rule: "Write a version such as " + sample }), "half", tip);
  const check = (name, label, tip) => el("label", { class: "check wide" }, el("input", { name, type: "checkbox" }), el("span", { "data-tip": tip }, label));
  const area = (label, name, rows, placeholder) => field(label, el("textarea", { name, rows, placeholder, spellcheck: "false" }), "wide");
  const choice = (name, items) => el("select", { name }, items.map(item => new Option(item)));

  const help = dim(), result = el("p", { class: "wide", tabindex: "-1" });
  const more = el("details", { class: "wide" }, el("summary", null, "Machine, priority and arrays"), el("div", { class: "form" },
    field("Machine", el("select", { name: "machine" }, new Option("Any machine", "")), "half"), field("GPU model contains", text("gpu_name", { placeholder: "RTX 4070" }), "half"),
    version("Minimum compute", "min_compute", "7.5", "[1-9][0-9]?[.][0-9]+", TIPS.cuda), version("Minimum NVIDIA driver", "min_driver", "550.54.14", "[0-9]+([.][0-9]+)*"),
    field("CPUs", number("cpus", 2, .25, 128)), field("Priority", choice("priority", ["normal", "low", "high"]), "", TIPS.priority), field("Run after job", text("after", { placeholder: "Job ID" }), "", TIPS.after), field("Array size", number("count", 1, 1, 100, 1)),
    check("video", "NVIDIA video libraries, for NVENC"), check("fastest", "Prefer the fastest measured GPU"), check("prefer_idle", "Prefer idle cards, even at a cost", TIPS.preferIdle),
    dim("Array jobs read their number, from 1, in GPU_POOL_INDEX.")));
  const sheet = form("Submit job", [field("Template", choice("template", presets.map(item => item.name)), "wide"), help,
    field("Container image", input("image", { maxlength: "400" }), "wide"), area("Shell command", "command", 3, "Leave blank to use the image entrypoint"),
    area("Input folders, one per line", "inputs", 2, "project"), area("Environment, one NAME=value per line", "env", 2, "EPOCHS=40"),
    field("VRAM, GB", number("gpu_gib", 0, 0, 1024, 1), "third", TIPS.needsVram), field("RAM, GB", number("memory_gib", 2, .25, 512), "third", TIPS.needsRam), field("Hours per attempt", number("max_hours", 6, .01, me.admin ? 168 : 24), "half third", TIPS.limit), more,
    dim("Save results to ", el("code", null, "$JOB_DIR"), ". Machine owners can read inputs and commands, so keep credentials out."), result], async () => {
    result.textContent = "";
    const job = spec(), made = await api("POST", job.end ? "arrays" : "jobs", job);
    say("Submitted " + (made.id || plural(made.ids.length, "job")));
    await refresh();
    if (!made.id) { result.append("Submitted ", ...made.ids.flatMap(id => [el("a", { href: "#/jobs/" + id }, id), " "])); result.focus(); }
    else if (node.isConnected) location.hash = "#/jobs/" + made.id;
    return false;
  });
  const at = sheet.elements, send = sheet.querySelector(".main");

  // A refilled command keeps its exact arguments until someone edits it.
  let kept = null;
  const variables = () => Object.fromEntries(at.env.value.split("\n").filter(line => line.trim()).map(line => { const cut = line.indexOf("="); return cut < 0 ? [line.trim(), ""] : [line.slice(0, cut).trim(), line.slice(cut + 1)]; }));
  const checkEnv = () => at.env.setCustomValidity(at.env.value.split("\n").some(line => line.trim() && !/^\s*[A-Za-z_]\w*\s*=/.test(line)) ? "Write each variable as NAME=value." : "");
  async function refill(id) {
    let old;
    try { old = await api("GET", `jobs/${id}/settings`); } catch (error) { say(`Couldn’t open ${id}: ${error.message}`, "bad"); return; }
    const gone = old.machine && !state.data.machines.some(m => m.name === old.machine), waits = state.data.jobs.some(j => j.id === old.after && !j.finished);
    const { NVIDIA_DRIVER_CAPABILITIES: video, ...env } = old.env || {}, hidden = old.hidden_env || [];
    at.template.value = "Custom image"; preset();
    at.image.value = old.image; at.command.value = old.command[0] === "sh" && old.command[1] === "-c" && old.command.length === 3 ? old.command[2] : old.command.map(quote).join(" ");
    kept = { text: at.command.value, command: old.command };
    at.command.rows = Math.min(14, Math.max(3, at.command.value.split("\n").length));
    at.inputs.value = old.inputs.join("\n"); at.video.checked = video === VIDEO;
    at.env.value = [...Object.entries(video && video !== VIDEO ? { ...env, NVIDIA_DRIVER_CAPABILITIES: video } : env).map(([name, value]) => name + "=" + value), ...hidden.map(name => name + "=")].join("\n"); checkEnv();
    for (const name of Object.keys(FLAGS)) { at[name].value = old[name] ?? FLAGS[name][1] ?? ""; at[name].setCustomValidity(""); }
    at.machine.value = gone ? "" : old.machine || ""; at.after.value = waits ? old.after : "";
    at.count.value = 1; at.fastest.checked = Boolean(old.fastest); at.prefer_idle.checked = Boolean(old.prefer_idle);
    more.open = Boolean(at.machine.value || old.gpu_name || old.min_compute || old.min_driver || old.fastest || old.prefer_idle || old.priority !== "normal");
    help.replaceChildren("Filled in from ", el("a", { href: "#/jobs/" + id }, id), ".", gone ? ` ${old.machine} left the pool, so any machine can run it.` : "", hidden.length ? ` Agent keys can’t read environment values, so fill in ${hidden.join(", ")}.` : "");
    changed();
  }
  function preset() {
    kept = null;
    const item = presets[at.template.selectedIndex];
    help.textContent = item.help; at.image.placeholder = item.image ? "Public image" : "A compatible public image";
    at.image.value = item.image || ""; at.command.value = item.command || ""; at.env.value = ""; checkEnv(); at.inputs.value = item.inputs || "";
    at.video.checked = Boolean(item.video); at.gpu_gib.value = item.gpu || 0; at.memory_gib.value = item.ram || 2;
    at.command.rows = Math.min(14, Math.max(3, at.command.value.split("\n").length));
  }
  function spec() {
    const command = at.command.value, end = at.count.valueAsNumber;
    return {
      image: at.image.value.trim(), command: kept?.text === command ? kept.command : command.trim() ? ["sh", "-c", command] : [], env: { ...variables(), ...(at.video.checked && { NVIDIA_DRIVER_CAPABILITIES: VIDEO }) },
      inputs: at.inputs.value.split("\n").map(line => line.trim()).filter(Boolean),
      ...Object.fromEntries(Object.keys(FLAGS).map(name => [name, at[name].type === "number" ? at[name].valueAsNumber : at[name].value.trim() || undefined])),
      fastest: at.fastest.checked, prefer_idle: at.prefer_idle.checked, ...(end > 1 && { start: 1, end }),
    };
  }
  function cli(job) {
    return ["gpu-pool run", ...Object.entries(FLAGS).map(([name, [flag, usual]]) => job[name] !== usual && `--${flag} ${quote(job[name])}`),
      job.end && "--array 1-" + job.end, job.fastest && "--fastest", job.prefer_idle && "--prefer-idle",
      ...Object.entries(job.env).map(([name, value]) => `--env ${quote(name + "=" + value)}`), ...job.inputs.map(path => `--input ${quote(path)}`),
      [job.image ? quote(job.image) : "IMAGE", ...(job.command.length ? ["--", ...job.command.map(quote)] : [])].join(" ")].filter(Boolean).join(" \\\n  ");
  }

  const verdict = el("h2", { role: "status" }, "Checking fit"), wait = dim(), cost = el("p", { class: "note" }), shell = el("pre", { tabindex: "0", "aria-label": "Command" });
  const plan = table(["machine", { h: "fit", cls: "wrap", bare: true }, num("per hour", TIPS.price), num("up to")], { label: "Fit by machine", cls: "long", empty: "No machines yet." });
  const brief = el("span", { class: "fit", "aria-hidden": "true" }, "Checking fit");
  send.before(brief);
  const judge = (text, tone = "") => { verdict.textContent = brief.textContent = text; brief.className = "fit " + tone; };
  let timer, serial = 0;

  function changed() {
    const job = spec();
    shell.textContent = cli(job); send.textContent = job.end ? `Submit ${job.end} jobs` : "Submit job";
    plan.node.classList.add("old"); serial++;
    clearTimeout(timer); timer = setTimeout(fit, 400);
  }
  async function fit() {
    const ticket = ++serial, job = spec(), wrong = [...at].find(node => !["image", "after"].includes(node.name) && !node.checkValidity());
    try {
      if (wrong) throw new Error(`${wrong.labels[0].firstChild.textContent}: ${wrong.validationMessage}`);
      const answer = await api("POST", "plan", job);
      if (ticket === serial) draw(job, answer);
    } catch (error) { if (ticket === serial) { judge("Can’t check fit"); wait.textContent = error.message; } }
  }
  function draw(job, { machines, queued, estimated_wait_seconds: seconds }) {
    const rank = m => m.eligible ? Number(m.interrupts) : /^(needs|owner)/.test(m.reason) ? 3 : 2;
    const shown = machines.filter(m => m.reason !== "different machine requested").sort((a, b) => rank(a) - rank(b));
    const best = shown.length ? rank(shown[0]) : 3, count = plural(shown.filter(m => rank(m) === best).length, "machine");
    judge([`Fits ${count} now`, `Fits ${count} by interrupting work`, "Would wait in the queue", "No machine can run this"][best], best ? "" : "ok");
    wait.textContent = `${plural(queued, "job")} queued. ${best > 2 ? "Lower the requirements." : seconds == null ? "Wait unknown, no recent history." : seconds < 1 ? "No wait expected." : `Estimated wait about ${Math.ceil(seconds / 60)} min.`}`;
    plan.render(shown.map(m => {
      const status = ["fits now", "would interrupt work"][rank(m)] || m.reason, free = state.data.machines.find(item => item.name === m.name)?.owner === me.name;
      const card = `${gpuName(m.gpu)}, ${m.gpu_gib} GB, ${m.memory_gib} GB RAM`;
      return { key: m.name, cells: [m.name, { sig: status + card, make: () => el("div", null, el("div", { class: ["", "hot", "dim", "dim"][rank(m)] }, status), dim(card)) },
        free ? "free" : credits(m.credits_per_hour), free ? "0" : credits(m.credits_per_hour * job.max_hours * (job.end || 1))] };
    }));
    cost.textContent = `In credits. “Up to” covers ${job.end ? job.end + " jobs of " : ""}${job.max_hours} h.`;
    plan.node.classList.remove("old");
  }

  let sources = [], busy = false;
  const notice = status(), review = notice.show;
  const prepare = button("Upload and fill the form", async () => {
    const files = sources, path = [me.prefix, "project-" + crypto.randomUUID().slice(0, 12)].filter(Boolean).join("/");
    busy = true;
    try { for (const file of files) await upload(file, path + "/" + file.name, review); }
    catch (error) { review(error.message, true); throw error; } finally { busy = false; }
    at.template.value = "Python script"; preset(); at.inputs.value = path;
    at.command.value = `cd ${quote("/work/" + path)} || exit 1\n${files.some(file => file.name === "requirements.txt") ? "python -m pip install --no-input --target /tmp/deps -r requirements.txt || exit 1\nexport PYTHONPATH=/tmp/deps\n" : ""}exec python main.py`;
    prepare.hidden = true; changed();
    review(`Uploaded to ${path}. Review the command, then submit.`);
  }, "main");
  prepare.hidden = true;
  function choose(files) {
    if (busy) return say("Wait for the current upload to finish.", "bad");
    const wrong = problem(files);
    sources = files; project.open = true; prepare.hidden = Boolean(wrong);
    review(wrong || `Machine owners can read these: ${files.map(file => file.name).join(", ")}`, wrong);
  }
  const project = el("details", null, el("summary", null, "Upload a Python project"), el("div", { class: "stack" },
    el("p", null, "Drop main.py and its supporting files here. A requirements.txt is installed on the worker, so check that you trust it."),
    el("div", { class: "row" }, picker("Choose files", choose), prepare), notice));

  function machines(data) {
    const { machine } = at, old = machine.value, key = data.machines.map(m => m.name).join();
    if (machine.dataset.key === key) return;
    machine.replaceChildren(new Option("Any machine", ""), ...data.machines.map(m => new Option(`${m.name}, ${gpuName(m.gpu)} ${m.gpu_gib} GB`, m.name)));
    machine.dataset.key = key; machine.value = key.split(",").includes(old) ? old : "";
  }

  const node = el("div", null, heading("h1", "New job"), el("div", { class: "run" }, el("div", { class: "stack" }, project, sheet),
    el("aside", { class: "stack" }, el("div", null, verdict, wait), el("div", null, plan.node, cost), heading("h2", "As a command", copier(() => shell.textContent)), shell)));
  machines(state.data); preset();
  at.template.addEventListener("input", preset);
  at.env.addEventListener("input", checkEnv);
  sheet.addEventListener("input", changed);
  // A closed fold would hide the field the browser wants to point at.
  more.addEventListener("invalid", () => { more.open = true; }, true);
  onDrop(node, choose);

  return {
    key: state.key, node,
    refill,
    choose(name) {
      if (name) { more.open = true; at.machine.value = name; }
      if (!at.machine.value) at.machine.value = "";
      changed();
    },
    update(data) { machines(data); at.priority.options[2].disabled = !data.me.can_high; },
  };
}

// Kept per session, so typed work survives a visit elsewhere.
let page = null;
export default { mount(root, [machine, id]) {
  if (page?.key !== state.key) page = build();
  root.append(page.node); if (machine === "job" && id) { page.choose(); page.refill(id); } else page.choose(machine);
  return { update: page.update };
} };
