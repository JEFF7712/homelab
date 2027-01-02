/* The public demo. Answers every /api request inside the page from a simulated
   pool, so the same dashboard runs with no hub behind it. Nothing is sent
   anywhere, nothing runs, and a reload starts over. Only the demo site loads it. */
const KEY = "gp_demo", ME = "guest", GIB = 1024 ** 3, DAY = 86400, WEEK = 7 * DAY;
const clock = () => Date.now() / 1000;

let seed = 20270102;
const rand = () => { seed = seed + 0x6d2b79f5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
const between = (low, high) => low + rand() * (high - low);
const wait = mean => -Math.log(1 - rand()) * mean;
const pick = list => list[Math.floor(rand() * list.length)];
const pickBy = (list, weight) => { let n = rand() * list.reduce((t, item) => t + weight(item), 0); return list.find(item => (n -= weight(item)) < 0) || list[0]; };
const newId = (length = 8) => Array.from({ length }, () => "bcdfghjklmnpqrstvwxz"[Math.floor(rand() * 20)]).join("");
const sum = (list, read) => list.reduce((total, item) => total + read(item), 0);
const refuse = (status, message) => { throw Object.assign(new Error(message), { status }); };

const people = [
  { name: ME, weight: 1, guaranteed: 2, can_high: true, admin: true, appetite: 2 },
  { name: "ines", weight: 2, guaranteed: 2, can_high: false, admin: false, appetite: 8 },
  { name: "theo", weight: 1, guaranteed: 2, can_high: false, admin: false, appetite: 6 },
  { name: "mira", weight: 1, guaranteed: 3, can_high: true, admin: false, appetite: 4 },
  { name: "juno", weight: 1, guaranteed: 2, can_high: false, admin: false, appetite: 2 },
  { name: "sol", weight: 1, guaranteed: 1, can_high: false, admin: false, appetite: 1 },
];
let machines = [
  ["kenji", "mira", "NVIDIA GeForce RTX 4090", 24, "desktop", 48, 21400, 450, "8.9"],
  ["alex", "mira", "NVIDIA RTX A5000", 24, "server", 96, 11800, 230, "8.6"],
  ["maya", "theo", "NVIDIA RTX A4000", 16, "server", 64, 8900, 140, "8.6"],
  ["emma", "juno", "NVIDIA GeForce RTX 4070", 12, "desktop", 24, 10900, 200, "8.9"],
  ["ben", ME, "NVIDIA GeForce RTX 4060 Laptop GPU", 8, "laptop", 12, 5600, 95, "8.9"],
  ["amara", "juno", "NVIDIA GeForce RTX 4080", 16, "desktop", 24, 15200, 320, "8.9"],
  ["priya", "sol", "NVIDIA GeForce RTX 3060", 12, "desktop", 16, 0, 170, "8.6"],
].map(([name, owner, gpu, gib, profile, ram, gflops, watts, compute]) => ({
  name, owner, gpu, gib, profile, ram, gflops, watts, compute, load: 2, heat: 38, gaming: name === "amara", offline: name === "priya",
  rate: gflops ? Math.max(gib / 2, Math.min(gib * 2, gflops / 500)) : gib,
}));
const WORK = [
  ["docker.io/pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime", "python train.py --epochs 40"],
  ["docker.io/cupy/cupy:13.3.0", "python bench_kernels.py --variant 3"],
  ["docker.io/library/python:3.13", "python /work/project/main.py"],
  ["docker.io/linuxserver/ffmpeg:7.1", "ffmpeg -i /work/media/in.mp4 -c:v h264_nvenc out.mp4"],
];
const RANK = { low: 0, normal: 1, high: 2 };

const born = clock(), runs = [], files = new Map(), uploads = new Map();
let jobs = [], last = born - 600;
let schedules = [], reservations = [{ id: newId(12), machine: "ben", owner: ME, member: "ines", starts: born + 7200, ends: born + 10800 }];
let keys = [{ id: newId(12), label: "main", agent: false, scope: null, created: born - 40 * DAY, last_used: born, expires: null },
  { id: newId(12), label: "claude on my laptop", agent: true, scope: "personal", created: born - 34 * DAY, last_used: born - 40, expires: born + 56 * DAY },
  { id: newId(12), label: "codex nightly", agent: true, scope: "isolated", created: born - 12 * DAY, last_used: born - 5400, expires: born + 78 * DAY }];
const senderOf = item => { if (!item.sender) return null; const key = keys.find(k => k.id === item.sender); return key ? { id: key.id, label: key.label } : { id: "revoked", label: "an old key" }; };
let projects = [{ name: "renders", owner: "mira", members: ["mira", ME, "theo"], shares: [{ label: "scenes-v2", publisher: "mira", files: 14, bytes: 48_230_112, created: born - 3 * DAY }] }];

const machine = name => machines.find(m => m.name === name);
const open = job => !job.finished;
const put = (path, bytes, mtime) => files.set(path, { path, bytes, mtime, mode: 420 });
const text = value => new TextEncoder().encode(value);

function job(owner, work, more) {
  const [image, command] = work;
  return { id: newId(), owner, image, command: ["sh", "-c", command], priority: "normal", gpu_gib: 0, memory_gib: 4, cpus: 2, max_hours: 6, created: last, state: "queued", machine: null, assigned: null,
    running_at: null, finished: null, exit_code: null, interruptions: 0, delivery: "", reason: "", attempt: 1, tries: [], saves: [], log: "", steps: 0, lasts: between(35, 130), fails: rand() < .07, sender: owner === ME ? pickBy([[keys[1].id, 5], [keys[2].id, 3], [null, 3]], k => k[1])[0] : null, ...more };
}
function note(item, line) { if (item.owner === ME) item.log += line + "\n"; }
const loss = step => (2.4 * Math.exp(-step / 14) + rand() * .05).toFixed(4);

function results(item, at, final) {
  if (item.owner !== ME) return;
  put(`jobs/${item.id}/metrics.json`, text(JSON.stringify({ step: item.steps * 20, demo: true })), at);
  put(`jobs/${item.id}/model.pt`, text(`${item.id} ${item.steps}\n`.repeat(2000)), at);
  const save = { generation: "current", attempt: item.attempt, created: at, final, files: 2, bytes: files.get(`jobs/${item.id}/metrics.json`).bytes.length + files.get(`jobs/${item.id}/model.pt`).bytes.length };
  item.saves = [save, ...item.saves.slice(0, 1).map(old => ({ ...old, generation: "previous" }))];
}

// Closes the attempt a job is on, and keeps its GPU time for the rankings.
function close(item, at, outcome, code, reason = "") {
  const m = machine(item.machine);
  if (!m) return;
  item.tries.push({ job: item.id, attempt: item.attempt, machine: m.name, assigned: item.assigned, started: item.running_at, ended: at, outcome, exit_code: code, reason,
    backend: "helper", gpu: m.gpu, gpu_gib: m.gib, driver: "580.95.05", compute_capability: m.compute, helper_version: "2", image_id: null, image_digest: null, rate: m.rate, lender: m.owner, credits: item.running_at ? (at - item.running_at) / 3600 * m.rate : null });
  if (item.running_at) runs.push({ job: item.id, person: item.owner, lender: m.owner, machine: m.name, gib: m.gib, gflops: m.gflops, rate: m.rate, sender: item.sender, start: item.running_at, end: at, outcome, wait: item.attempt === 1 ? item.assigned - item.created : null });
}
function end(item, at, state, code, reason = "") {
  if (item.machine) close(item, at, state, code, reason);
  Object.assign(item, { state, finished: at, exit_code: code, reason, delivery: state === "done" ? "verified" : "" });
}
function interrupt(item, at, reason) {
  close(item, at, "interrupted", null, reason);
  note(item, `[pool] interrupted: ${reason}`);
  Object.assign(item, { state: "queued", machine: null, assigned: null, running_at: null, delivery: "", interruptions: item.interruptions + 1, attempt: item.attempt + 1 });
}

function blocker(ask, m, at) {
  const booked = reservations.find(r => r.machine === m.name && r.starts <= at && r.ends > at);
  if (ask.machine && ask.machine !== m.name) return "different machine requested";
  if (m.offline) return "offline";
  if (m.gaming) return "paused: game running";
  if (booked && booked.member !== ask.owner) return "reserved for " + booked.member;
  if (ask.gpu_name && !m.gpu.toLowerCase().includes(ask.gpu_name.toLowerCase())) return `needs GPU ${ask.gpu_name}, card is ${m.gpu}`;
  if (ask.min_compute && Number(ask.min_compute) > Number(m.compute)) return `needs compute ${ask.min_compute} or newer, reported ${m.compute}`;
  if (ask.gpu_gib > m.gib) return `needs ${ask.gpu_gib} GB of GPU memory, card has ${m.gib}`;
  if (ask.memory_gib > m.ram) return `needs ${ask.memory_gib} GB of RAM, ${m.ram} available`;
  return "";
}
const holder = m => jobs.find(j => open(j) && j.machine === m.name);
function fit(ask, m, at) {
  const reason = blocker(ask, m, at), held = holder(m);
  if (reason) return { eligible: false, reason, interrupts: false };
  if (held?.delivery === "uploading") return { eligible: false, reason: "finishing previous job", interrupts: false };
  if (held && RANK[ask.priority || "normal"] <= RANK[held.priority]) return { eligible: false, reason: "busy with equal or higher priority", interrupts: false };
  return { eligible: true, reason: "", interrupts: Boolean(held) };
}
const needs = item => ({ owner: item.owner, machine: item.target, gpu_name: item.gpu_name, min_compute: item.min_compute, gpu_gib: item.gpu_gib, memory_gib: item.memory_gib, priority: item.priority });

function schedule(at) {
  for (const item of jobs.filter(j => j.state === "queued").sort((a, b) => RANK[b.priority] - RANK[a.priority] || a.created - b.created)) {
    const before = item.after && jobs.find(j => j.id === item.after);
    if (before && open(before)) { item.reason = "waiting for " + before.id; continue; }
    const looks = machines.map(m => [m, fit(needs(item), m, at)]), fits = looks.filter(([, f]) => f.eligible)
      .sort(([a, x], [b, y]) => x.interrupts - y.interrupts || (item.fastest ? b.gflops - a.gflops : a.gib - b.gib));
    if (!fits.length) { item.reason = looks.filter(([, f]) => f.reason !== "different machine requested").map(([m, f]) => `${m.name}: ${f.reason}`).join("; "); continue; }
    const [m] = fits[0], held = holder(m);
    if (held) interrupt(held, at, "a higher priority job needs this card");
    Object.assign(item, { state: "starting", machine: m.name, assigned: at, reason: "", pull: between(3, 7), steps: 0 });
  }
}

function fromAgent(key, at) {
  key.last_used = at;
  jobs.push(job(ME, pick(WORK), { created: at, sender: key.id, gpu_gib: pick([4, 6, 8]), memory_gib: 4, lasts: between(150, 400) }));
}

function second(at) {
  for (const m of machines) {
    const held = holder(m), on = held?.state === "running" && held.delivery !== "uploading";
    m.goal = !held ? between(0, 4) : on ? (rand() < .15 ? between(76, 99) : m.goal > 60 ? m.goal : 90) : 12;
    m.load += (m.goal - m.load) * .35; m.heat += (36 + m.load * .42 - m.heat) * .12;
    if (m.name === "amara" && rand() < 1 / 200) {
      m.gaming = !m.gaming;
      if (m.gaming && held) interrupt(held, at, "the owner started a game");
    }
  }
  for (const item of jobs.filter(j => open(j) && j.machine)) {
    const m = machine(item.machine);
    if (item.state === "starting") {
      if (at - item.assigned < item.pull) continue;
      Object.assign(item, { state: "running", running_at: at, vram: Math.min(.95, Math.max(item.gpu_gib / m.gib * between(.7, 1), .2)) });
      note(item, `[demo] Nothing really runs here. This log is simulated.\n[pool] attempt ${item.attempt} on ${m.name} (${m.gpu})`);
    } else if (item.delivery === "uploading") {
      if (at - item.sent > 5) { results(item, at, true); note(item, "[pool] results verified"); end(item, at, "done", 0); }
    } else {
      const age = at - item.running_at;
      if (Math.floor(age) % 2 === 0) { item.steps++; note(item, `step ${String(item.steps * 20).padStart(5)}  loss ${loss(item.steps)}  ${Math.round(m.load)}% util  ${Math.round(m.heat)}C`); }
      if (item.steps && item.steps % 12 === 0 && Math.floor(age) % 2 === 0) results(item, at, false);
      if (item.fails && age > item.lasts / 2) { note(item, "RuntimeError: CUDA error: device-side assert triggered"); end(item, at, "failed", 1, "exited with status 1"); }
      else if (age > item.lasts) { item.delivery = "uploading"; item.sent = at; note(item, "[pool] uploading results"); }
    }
  }
  const waiting = jobs.filter(j => j.state === "queued").length;
  if (waiting < 5 && rand() < (waiting < 2 ? .09 : .025)) {
    const owner = pickBy(people.filter(p => p.appetite && p.name !== ME), p => p.appetite);
    if (owner) jobs.push(job(owner.name, pick(WORK), { created: at, priority: owner.can_high && rand() < .12 ? "high" : rand() < .3 ? "low" : "normal", gpu_gib: pick([0, 4, 6, 8, 12, 16, 20]), memory_gib: pick([2, 4, 8]) }));
  }
  // Your agents keep working while you look around.
  const bots = keys.filter(k => k.agent);
  if (bots.length && rand() < .03 && !jobs.some(j => open(j) && j.sender)) fromAgent(pickBy(bots, () => 1), at);
  for (const plan of schedules) if (plan.enabled && plan.next_run <= at) {
    plan.last_job = again(plan.template, at).id;
    if (plan.interval_hours) plan.next_run += plan.interval_hours * 3600; else plan.enabled = false;
  }
  schedule(at);
}
function advance() {
  const now = clock();
  // After a long time in a background tab, only the last stretch is played out.
  if (now - last > 1200) { const jump = now - 1200 - last; for (const j of jobs.filter(open)) for (const key of ["created", "assigned", "running_at", "sent"]) if (j[key]) j[key] += jump; last += jump; }
  while (last + 1 <= now) second(last += 1);
  jobs = jobs.filter(j => open(j) || j.owner === ME);
  reservations = reservations.filter(r => r.ends > now);
}

function past() {
  for (const m of machines) {
    let at = born - 30 * DAY + wait(7200);
    const until = m.offline ? born - 9 * 3600 : born - 700;
    while (true) {
      const length = Math.min(4 * 3600, 240 + wait(4200)), ends = at + length;
      if (ends > until) break;
      const who = pickBy(people, p => p.appetite), outcome = pickBy([["done", 88], ["failed", 7], ["interrupted", 5]], o => o[1])[0], waited = Math.min(900, wait(70)) + 2;
      const item = job(who.name, pick(WORK), { created: at - waited, machine: m.name, assigned: at - 6, running_at: at, gpu_gib: pick([0, 4, 6, 8]), steps: Math.round(length / 30) });
      runs.push({ job: item.id, person: who.name, lender: m.owner, machine: m.name, gib: m.gib, gflops: m.gflops, rate: m.rate, sender: item.sender, start: at, end: ends, outcome, wait: waited });
      if (who.name === ME && outcome !== "interrupted" && ends > born - WEEK) {
        runs.pop();
        item.log = `[demo] Nothing really runs here. This log is simulated.\n[pool] attempt 1 on ${m.name} (${m.gpu})\n` + Array.from({ length: Math.min(60, item.steps) }, (_, i) => `step ${String((i + 1) * 20).padStart(5)}  loss ${loss(i + 1)}\n`).join("");
        if (outcome === "done" && ends > born - 3 * DAY) results(item, ends, true);
        end(item, ends, outcome, outcome === "done" ? 0 : 1, outcome === "done" ? "" : "exited with status 1");
        jobs.push(item);
      }
      at = ends + 120 + wait(5200);
    }
  }
  put("project/main.py", text("print('hello from the demo')\n"), born - 2 * DAY);
  put("project/requirements.txt", text("numpy\n"), born - 2 * DAY);
  put("media/input.mp4", new Uint8Array(300_000), born - DAY);
}

// GPU time in a window, work still running included.
function held(first, now) {
  const live = jobs.filter(j => j.state === "running").map(j => { const m = machine(j.machine); return { job: j.id, person: j.owner, lender: m.owner, machine: m.name, gib: m.gib, gflops: m.gflops, rate: m.rate, start: j.running_at, end: now, wait: j.attempt === 1 ? j.assigned - j.created : null }; });
  return [...runs, ...live].filter(r => r.end > first).map(r => ({ ...r, start: Math.max(r.start, first) }));
}
const hoursOf = r => (r.end - r.start) / 3600;
function tally(list, other, first, width, buckets) {
  const trend = Array(buckets).fill(0);
  for (const r of list) for (let i = Math.max(0, Math.floor((r.start - first) / width)); i < buckets && first + i * width < r.end; i++)
    trend[i] += Math.max(0, Math.min(r.end, first + (i + 1) * width) - Math.max(r.start, first + i * width)) / 3600;
  return { gpu_hours: sum(list, hoursOf), vram_gb_hours: sum(list, r => hoursOf(r) * r.gib), pflop: sum(list, r => hoursOf(r) * 3600 * r.gflops / 1e6), credits: sum(list, r => hoursOf(r) * r.rate),
    jobs: new Set(list.map(r => r.job)).size, people: new Set(list.map(r => r[other])).size, trend };
}
const median = list => { const s = list.filter(v => v != null).sort((a, b) => a - b); return s.length ? Math.round(s[s.length >> 1]) : null; };
function stats(hours) {
  const buckets = { 24: 24, 168: 7, 720: 30 }[hours] || refuse(400, "hours must be 24, 168 or 720");
  const now = clock(), first = now - hours * 3600, width = hours * 3600 / buckets, all = held(first, now), online = machines.filter(m => !m.offline).length * hours;
  const done = all.filter(r => r.outcome === "done").length, failed = all.filter(r => r.outcome === "failed").length, pool = tally(all, "person", first, width, buckets);
  return { hours, first, bucket_seconds: width,
    pool: { ...pool, done, failed, wait_seconds: median(all.map(r => r.wait)), busy_pct: hours > 168 || !online ? null : Math.min(100, 100 * pool.gpu_hours / online), kwh: hours > 168 ? null : sum(all, r => hoursOf(r) * (machine(r.machine)?.watts || 0) * .8 / 1000) },
    people: people.map(({ name }) => { const used = all.filter(r => r.person === name); return { name, used: tally(used, "lender", first, width, buckets), lent: tally(all.filter(r => r.lender === name && r.person !== name), "person", first, width, buckets), wait_seconds: median(used.map(r => r.wait)) }; }) };
}

function plan(hours) {
  if (![6, 24, 168].includes(hours)) refuse(400, "hours must be 6, 24 or 168");
  const now = clock(), start = now - hours * 3600, list = held(start, now).sort((a, b) => a.start - b.start), names = new Set(machines.map(m => m.name));
  const gone = [...new Set(list.map(r => r.machine))].filter(name => !names.has(name));
  return { start, end: now, machines: [...machines.map(m => ({ name: m.name, gpu: m.gpu, present: true })).sort((a, b) => a.name.localeCompare(b.name)), ...gone.map(name => ({ name, gpu: "", present: false }))],
    runs: list.slice(-3000).map(r => ({ machine: r.machine, person: r.person, job: !r.outcome || (r.person === ME && jobs.some(j => j.id === r.job)) ? r.job : null, start: r.start, end: r.end, outcome: r.outcome || "running" })) };
}
const tidy = ({ trend, ...total }) => total;
function split(list, key, other, first) {
  const names = [...new Set(list.map(r => r[key]))];
  return names.map(name => { const own = list.filter(r => r[key] === name), last = own.at(-1); return { name, gpu: key === "machine" ? machine(name)?.gpu : null, owner: key === "machine" ? last.lender : null, ...tidy(tally(own, other, first, 1, 0)) }; }).sort((a, b) => b.gpu_hours - a.gpu_hours);
}
function member(name, hours) {
  const all = stats(hours), entry = all.people.find(p => p.name === name) || refuse(404, "no such member"), list = held(all.first, clock());
  const used = list.filter(r => r.person === name), lent = list.filter(r => r.lender === name && r.person !== name), count = outcome => used.filter(r => r.outcome === outcome).length;
  return { hours: all.hours, first: all.first, bucket_seconds: all.bucket_seconds, ...entry, done: count("done"), failed: count("failed"),
    used_machines: split(used, "machine", "person", all.first), lent_machines: split(lent, "machine", "person", all.first), lent_to: split(lent, "person", "lender", all.first) };
}

function card(name, hours) {
  const m = machine(name) || refuse(404, "no such machine"), buckets = { 24: 24, 168: 7, 720: 30 }[hours] || refuse(400, "hours must be 24, 168 or 720");
  const now = clock(), first = now - hours * 3600, width = hours * 3600 / buckets, mine = list => list.filter(r => r.machine === name).sort((a, b) => a.start - b.start);
  const list = mine(held(first, now)), others = list.filter(r => r.person !== m.owner), took = list.filter(r => r.outcome).map(r => r.end - r.start).sort((a, b) => a - b), lengths = [0, 0, 0, 0, 0];
  for (const seconds of took) lengths[[60, 600, 3600, 21600].filter(end => seconds >= end).length]++;
  const count = outcome => list.filter(r => r.outcome === outcome).length, past = mine(held(now - WEEK, now)), activity = [];
  for (let at = (Math.floor(now / 300) - 2015) * 300; at < now; at += 300) {
    const evening = new Date(at * 1000).getHours() >= 19, state = m.offline && at > born - 9 * 3600 ? "offline" : past.some(r => r.start < at + 300 && r.end > at) ? "busy" : m.gaming && (evening || at > born - 1800) ? "paused" : "free", last = activity.at(-1);
    if (last?.state === state) last.end = Math.min(now, at + 300); else activity.push({ state, start: at, end: Math.min(now, at + 300) });
  }
  return { machine: name, hours, first, bucket_seconds: width, used: tally(list, "person", first, width, buckets), others: tally(others, "person", first, width, buckets), done: count("done"), failed: count("failed"), interrupted: count("interrupted"),
    lengths, median_seconds: median(took), longest_seconds: took.length ? Math.round(took.at(-1)) : null, people: split(list, "person", "lender", first), activity,
    runs: past.slice(-600).map(r => ({ person: r.person, job: !r.outcome || (r.person === ME && jobs.some(j => j.id === r.job)) ? r.job : null, start: r.start, end: r.end, outcome: r.outcome || "running", credits: r.person === m.owner ? 0 : hoursOf(r) * r.rate })) };
}

function agents(hours) {
  const buckets = { 24: 24, 168: 7, 720: 30 }[hours] || refuse(400, "hours must be 24, 168 or 720"), now = clock(), first = now - hours * 3600, width = hours * 3600 / buckets;
  const sideOf = sender => !sender ? "you" : keys.some(k => k.id === sender) ? sender : "revoked", mine = jobs.filter(j => j.owner === ME), before = runs.filter(r => r.person === ME && !mine.some(j => j.id === r.job));
  const time = held(first, now).filter(r => r.person === ME).map(r => ({ ...r, sender: r.outcome ? r.sender : mine.find(j => j.id === r.job)?.sender }));
  const ids = new Set(["you", ...keys.filter(k => k.agent).map(k => k.id), ...[...mine, ...before].map(x => sideOf(x.sender))]);
  return { hours, first, bucket_seconds: width, keys: [...ids].map(id => {
    const own = mine.filter(j => sideOf(j.sender) === id), old = before.filter(r => sideOf(r.sender) === id && r.end > first), count = state => own.filter(j => j.state === state && j.finished > first).length + old.filter(r => r.outcome === state).length;
    return { id, submitted: own.filter(j => j.created > first).length + new Set(old.map(r => r.job)).size, done: count("done"), failed: count("failed"), active: own.filter(open).length, last: Math.max(0, ...own.map(j => j.created), ...old.map(r => r.start)) || null, used: tally(time.filter(r => sideOf(r.sender) === id), "lender", first, width, buckets) };
  }) };
}

// The same moment on the same machine always reads the same.
const noise = (name, at) => { let h = Math.floor(at) | 0; for (const c of name) h = Math.imul(h ^ c.charCodeAt(0), 2654435761); h ^= h >>> 15; h = Math.imul(h, 2246822519); return ((h ^ h >>> 13) >>> 0) / 4294967296; };
function sensors(name, query) {
  const m = machine(name) || refuse(404, "no such machine"), now = clock(), end = Math.min(now, Number(query.get("end") || now)), start = Math.max(now - WEEK, Number(query.get("start") || end - DAY));
  if (!(start < end)) refuse(400, "start must be before end, within the last 7 days");
  const step = Math.max(1, Math.ceil((end - start) / 240 / 30)) * 30, busy = held(start, now).filter(r => r.machine === name), points = [];
  for (let time = Math.floor(start / step) * step; time <= end; time += step) {
    if (m.offline && time > born - 9 * 3600) break;
    const on = busy.filter(r => r.start < time + step && r.end > time), share = Math.min(1, sum(on, r => Math.min(r.end, time + step) - Math.max(r.start, time)) / step), wave = noise(name, time);
    const load = share * (80 + 16 * wave) + (1 - share) * 3 * wave, vram = on.length ? .3 + .6 * noise(on[0].job, 1) : .03;
    points.push({ time, utilization_pct: +load.toFixed(1), used_vram_mib: Math.round(m.gib * 1024 * (share * vram + (1 - share) * .03)), temperature_c: +(37 + load * .4 + 2 * wave).toFixed(1), power_w: +(m.watts * (.08 + .0085 * load)).toFixed(1) });
  }
  return { machine: name, start, end, step, points };
}

const BUSY = ["busy with equal or higher priority", "finishing previous job"];
function forecast() {
  const now = clock(), free = new Map(), taken = new Set();
  for (const j of jobs.filter(j => open(j) && j.machine)) free.set(j.machine, Math.max(3, 80 - (j.running_at ? now - j.running_at : 0)));
  return jobs.filter(j => j.state === "queued").sort((a, b) => RANK[b.priority] - RANK[a.priority] || a.created - b.created).map((j, i) => {
    const entry = { job: j.id, place: i + 1, fits: 0, starts_in: null }, before = j.after && jobs.find(x => x.id === j.after);
    if (before && open(before)) return { ...entry, waits_for: "job" };
    const looks = machines.map(m => [m, fit(needs(j), m, now)]).filter(([, f]) => f.eligible || BUSY.includes(f.reason));
    if (!looks.length) return { ...entry, waits_for: "machine" };
    const ready = looks.find(([m, f]) => f.eligible && !taken.has(m.name))?.[0].name;
    const first = ready || looks.map(([m]) => m.name).sort((a, b) => (free.get(a) || 0) - (free.get(b) || 0))[0], starts_in = ready ? 0 : Math.round(free.get(first) || 0);
    taken.add(first);
    free.set(first, starts_in + 85);
    return { ...entry, fits: looks.length, waits_for: ready ? "turn" : "card", starts_in };
  });
}

function capacity() {
  const now = clock(), week = held(now - WEEK, now), days = new Map();
  for (const r of week.filter(r => r.person !== r.lender)) {
    const day = new Date(r.end * 1000).toISOString().slice(0, 10), key = r.machine + day, sofar = days.get(key) || { machine: r.machine, day, hours: 0, credits: 0 };
    sofar.hours += hoursOf(r); sofar.credits += hoursOf(r) * r.rate; days.set(key, sofar);
  }
  const overlap = (list, from, to) => sum(list, r => Math.max(0, Math.min(r.end, to) - Math.max(r.start, from))) / 3600;
  const begin = Math.floor(now / 3600 - 23) * 3600, up = machines.filter(m => !m.offline).length;
  return {
    contributions: [...days.values()].map(d => ({ ...d, hours: +d.hours.toFixed(3), credits: +d.credits.toFixed(3) })),
    history: machines.map(m => { const own = week.filter(r => r.machine === m.name), busy = sum(own, hoursOf) / 168 * 100, online = m.offline ? 74.2 : 100, hour = (from => overlap(own, from, from + 3600));
      const same = [1, 2, 3, 4, 5, 6].map(d => 1 - hour(now - d * DAY)); return { machine: m.name, samples: 2016, online_pct: online, idle_pct: +Math.max(0, online - busy).toFixed(1), kwh: +(sum(own, hoursOf) * m.watts * .8 / 1000).toFixed(2), power_samples: 2016, same_hour_idle_pct: +(100 * sum(same, v => v) / 6).toFixed(1) }; }),
    series: Array.from({ length: 24 }, (_, i) => { const time = begin + i * 3600, span = Math.min(3600, now - time), busy = overlap(week, time, time + 3600) / (span / 3600); return { time, busy: +busy.toFixed(2), idle: +Math.max(0, up - busy).toFixed(2), samples: 12 }; }),
    reservations,
  };
}

const quota = 50 * GIB, used = () => sum([...files.values()], f => f.bytes.length);
function status() {
  const now = clock(), recent = held(now - 4 * WEEK, now), faded = r => hoursOf(r) * r.rate * .5 ** ((now - r.end) / WEEK), week = { used: {}, lent: {} };
  for (const r of held(now - WEEK, now)) { const c = hoursOf(r) * r.rate; week.used[r.person] = (week.used[r.person] || 0) + c; if (r.person !== r.lender) week.lent[r.lender] = (week.lent[r.lender] || 0) + c; }
  const { appetite, ...me } = people.find(p => p.name === ME);
  return {
    me: { ...me, keys, agent: false, scope: "personal", prefix: "", used_bytes: used(), quota_bytes: quota },
    machines: machines.map(m => {
      const on = holder(m), total = m.gib * 1024, share = on?.state === "running" ? on.vram : .03, booked = reservations.some(r => r.machine === m.name && r.starts <= now);
      return { name: m.name, owner: m.owner, gpu: m.gpu, gpu_gib: m.gib, profile: m.profile, gflops: m.gflops || null, measured: m.gflops ? born - DAY : null, credits_per_hour: m.rate, memory_gib: m.ram,
        last_seen: m.offline ? born - 9 * 3600 : now - 1, compute_capability: m.compute, driver: "580.95.05", version: "2", kind: "helper", mine: m.owner === ME, job: on?.id || null,
        telemetry: m.offline ? {} : { temperature_c: Math.round(m.heat), power_w: +(m.watts * (.08 + .85 * m.load / 100)).toFixed(1), utilization_pct: Math.round(m.load), free_vram_mib: Math.round(total * (1 - share)), gpu_total_mib: total },
        state: m.offline ? "offline" : on ? "busy" : m.gaming ? "paused" : booked ? "reserved" : "free", note: m.gaming ? "game running" : "" };
    }),
    jobs: [...jobs].sort((a, b) => b.created - a.created).map(j => { const mine = j.owner === ME, { id, owner, state, priority, created, running_at, finished, exit_code, interruptions, gpu_gib, delivery } = j;
      return { id, owner, state, priority, machine: j.machine, created, running_at, finished, exit_code, interruptions, gpu_gib, mine, delivery, ...(mine && { image: j.image, command: j.command, reason: j.reason, agent: senderOf(j) }) }; }),
    people: people.map(({ appetite, ...p }) => ({ ...p, balance: +(sum(recent.filter(r => r.person === p.name && r.lender !== p.name), faded) - sum(recent.filter(r => r.lender === p.name && r.person !== p.name), faded)).toFixed(1) })),
    week,
  };
}

function submit(body, at = clock()) {
  if (!/^[\w./:@-]+$/.test(body.image || "")) refuse(400, "image must name a container image");
  if (body.after && !jobs.some(j => j.id === body.after && j.owner === ME)) refuse(400, "no such Job of yours: " + body.after);
  const made = job(ME, [body.image, ""], { created: at, fails: false, lasts: between(45, 90), sender: null, command: body.command || [] });
  for (const name of ["priority", "gpu_gib", "memory_gib", "cpus", "max_hours", "gpu_name", "min_compute", "after", "fastest", "env", "inputs"]) if (body[name] != null) made[name] = body[name];
  made.image = body.image.includes("/") && /[.:]/.test(body.image.split("/")[0]) ? body.image : "docker.io/" + (body.image.includes("/") ? "" : "library/") + body.image;
  made.target = body.machine; jobs.push(made);
  return made;
}
const own = id => jobs.find(j => j.id === id && j.owner === ME) || refuse(404, "no such Job of yours");
function again(id, at) { const o = own(id); return submit({ ...o, machine: o.target, after: undefined, command: o.command }, at); }
const project = name => projects.find(p => p.name === name) || refuse(404, "no such project");
const inside = path => [...files.values()].filter(f => !path || f.path === path || f.path.startsWith(path + "/"));
const hex = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), b => b.toString(16).padStart(2, "0")).join("");
const listed = async f => ({ path: f.path, size: f.bytes.length, mtime: f.mtime, mode: f.mode, sha256: f.sha256 ||= await hex(f.bytes) });

async function answer(method, path, query, body) {
  const [what, id, sub, item] = path.split("/").map(decodeURIComponent), now = clock();
  switch (`${method} ${what}`) {
    case "GET status": return status();
    case "GET stats": return stats(Number(query.get("hours") || 168));
    case "GET queue": return forecast();
    case "GET agents": return agents(Number(query.get("hours") || 168));
    case "GET schedule": return plan(Number(query.get("hours") || 24));
    case "GET people": return member(id, Number(query.get("hours") || 168));
    case "GET machines": return sub === "stats" ? card(id, Number(query.get("hours") || 168)) : sensors(id, query);
    case "GET capacity": return capacity();
    case "POST capacity": {
      if (machine(body.machine)?.owner !== ME) refuse(403, "only its owner can reserve a machine");
      if (reservations.some(r => r.machine === body.machine && r.starts < body.ends && r.ends > body.starts)) refuse(409, "that overlaps another reservation");
      const made = { ...body, id: newId(12), owner: ME }; reservations.push(made); return made;
    }
    case "DELETE capacity": reservations = reservations.filter(r => r.id !== id); return {};
    case "POST plan": {
      const ask = { priority: "normal", gpu_gib: 0, memory_gib: 2, ...body, owner: ME }, queued = jobs.filter(j => j.state === "queued").length;
      const list = machines.map(m => ({ name: m.name, gpu_gib: m.gib, profile: m.profile, gflops: m.gflops, credits_per_hour: m.rate, gpu: m.gpu, driver: "580.95.05", compute_capability: m.compute, memory_gib: m.ram, ...fit(ask, m, now) }));
      return { machines: list, queued, estimated_wait_seconds: list.some(m => m.eligible) ? 0 : 30 + queued * 20 };
    }
    case "POST arrays": return { ids: Array.from({ length: Math.min(100, body.end) }, () => submit(body).id) };
    case "POST jobs":
      if (!id) return { id: submit(body).id };
      if (sub === "rerun") return { id: again(id, now).id };
      if (sub === "checkpoints") { const j = own(id); j.saves = j.saves.slice(0, 2).reverse().map((s, i) => ({ ...s, generation: i ? "previous" : "current" })); return {}; }
      break;
    case "DELETE jobs": { const j = jobs.find(j => j.id === id) || refuse(404, "no such Job"); if (open(j)) { note(j, "[pool] canceled"); end(j, now, "canceled", null); } return {}; }
    case "GET jobs": {
      const j = own(id);
      if (sub === "attempts") return j.tries;
      if (sub === "settings") return { image: j.image, command: j.command, env: j.env || {}, inputs: j.inputs || [], gpu_gib: j.gpu_gib, memory_gib: j.memory_gib, cpus: j.cpus, max_hours: j.max_hours, priority: j.priority, machine: j.target || null, after: j.after || null, fastest: Boolean(j.fastest), prefer_idle: false };
      if (sub === "checkpoints") return j.saves;
      if (sub === "log") { const from = Number(query.get("offset") || 0); return { text: j.log.slice(from), offset: j.log.length, state: j.state, exit_code: j.exit_code, delivery: j.delivery, reason: j.reason, machine: j.machine, attempt: j.attempt }; }
      const { tries, saves, log, sender, ...facts } = j; return { ...facts, agent: senderOf(j) };
    }
    case "GET files": return Promise.all(inside(query.get("path")).map(listed));
    case "DELETE files": for (const f of inside(query.get("path"))) files.delete(f.path); return {};
    case "DELETE machines": { const m = machine(id) || refuse(404, "no such machine"), on = holder(m); if (on) interrupt(on, now, "the machine was removed"); machines = machines.filter(x => x !== m); return {}; }
    case "POST people": if (!people.some(p => p.name === body.name)) people.push({ name: body.name, weight: 1, guaranteed: 2, can_high: false, admin: false, appetite: 0 }); return { link: location.origin + "/#join=demo" };
    case "PATCH people": Object.assign(people.find(p => p.name === id) || refuse(404, "no such person"), body); return {};
    case "DELETE people": {
      for (const m of machines.filter(m => m.owner === id)) await answer("DELETE", "machines/" + m.name);
      for (const j of jobs.filter(j => open(j) && j.owner === id)) end(j, now, "canceled", null);
      people.splice(people.findIndex(p => p.name === id), 1); return {};
    }
    case "POST join": return { key: KEY };
    case "POST keys": keys.push({ id: newId(12), label: body.label, agent: true, scope: body.scope, created: now, last_used: null, expires: now + body.days * DAY }); return { key: "gp_demo-agent-" + newId(10) };
    case "DELETE keys": keys = keys.filter(k => k.id !== id); return {};
    case "GET schedules": return schedules.map(s => ({ ...s }));
    case "POST schedules": own(body.template); schedules.push({ id: newId(12), template: body.template, interval_hours: body.interval_hours || null, first: body.first, next_run: body.first, last_job: null, note: "", enabled: true }); return {};
    case "DELETE schedules": schedules.find(s => s.id === id).enabled = false; return {};
    case "GET projects": return projects;
    case "POST projects": {
      if (!id) { if (projects.some(p => p.name === body.name)) refuse(409, "that name is taken"); projects.push({ name: body.name, owner: ME, members: [ME, ...body.members], shares: [] }); return {}; }
      const p = project(id);
      if (sub === "share") { const found = inside(body.path); if (!found.length) refuse(404, "no files there"); p.shares.push({ label: body.label, publisher: ME, files: found.length, bytes: sum(found, f => f.bytes.length), created: now }); return {}; }
      const share = p.shares.find(s => s.label === body.label) || refuse(404, "no such share");
      for (let i = 1; i <= share.files; i++) put(`${body.destination}/scene-${String(i).padStart(2, "0")}.txt`, text(`${share.label} ${i}, a stand-in for a shared file\n`), now);
      return {};
    }
    case "PATCH projects": project(id).members = [ME, ...body.members]; return {};
    case "DELETE projects": if (sub === "shares") project(id).shares = project(id).shares.filter(s => s.label !== item); else projects = projects.filter(p => p.name !== id); return {};
  }
  return refuse(404, "The demo has nothing at this address");
}

async function content(method, query, body) {
  const path = query.get("path");
  if (method === "GET") return new Response((files.get(path) || refuse(404, "no such file")).bytes);
  const total = Number(query.get("total")), parts = uploads.get(query.get("upload")) || [];
  if (used() + total > 256 * 1024 * 1024) refuse(413, "The demo keeps files in this page, up to 256 MiB");
  parts.push(new Uint8Array(await new Response(body).arrayBuffer())); uploads.set(query.get("upload"), parts);
  if (sum(parts, p => p.length) >= total) { uploads.delete(query.get("upload")); put(path, new Uint8Array(await new Blob(parts).arrayBuffer()), Number(query.get("mtime")) || clock()); }
  return Response.json({});
}

const network = window.fetch.bind(window);
window.fetch = async (target, options = {}) => {
  const url = new URL(target, location.origin);
  if (url.origin !== location.origin || !url.pathname.startsWith("/api/")) return network(target, options);
  const path = url.pathname.slice(5), method = options.method || "GET";
  try {
    if (path !== "join" && options.headers?.Authorization !== "Bearer " + KEY) refuse(401, "unknown key");
    advance();
    if (path === "files/content") return await content(method, url.searchParams, options.body);
    return Response.json(await answer(method, path, url.searchParams, options.body ? JSON.parse(options.body) : {}));
  } catch (error) { return Response.json({ error: error.message }, { status: error.status || 500 }); }
};

past();
fromAgent(keys[1], born - 20);

const make = (tag, props, ...kids) => { const node = Object.assign(document.createElement(tag), props); node.append(...kids); return node; };
const copy = make("button", { type: "button", textContent: "Copy" });
copy.onclick = async () => {
  try { await navigator.clipboard.writeText(KEY); copy.textContent = "Copied"; } catch { copy.textContent = "Select it"; }
  setTimeout(() => { copy.textContent = "Copy"; }, 1800);
};
const login = document.getElementById("login");
for (const node of [document.getElementById("brand"), login.querySelector("h1")]) node.textContent = "Poolhouse";
document.title = "Poolhouse demo";
login.lastElementChild.remove();
login.querySelector("form").before(make("div", { id: "demo" },
  make("p", { textContent: "This is a demo. To look around, copy this key and sign in with it:" }),
  make("div", { className: "row" }, make("code", { textContent: KEY }), copy),
  make("p", { className: "dim", textContent: "Everyone and everything here is made up, and nothing you do is saved." })));
login.querySelector("#key").placeholder = KEY;
document.getElementById("live").before(make("span", { id: "demo-tag", textContent: "demo data" }));
document.head.append(make("style", { textContent: "#demo{display:grid;gap:14px;margin-top:28px;padding:20px;border:1px solid var(--line);background:#000}#demo+form{margin-top:24px}#demo .row{flex-wrap:nowrap;gap:12px}#demo code{flex:1;padding:10px 14px;border:1px solid var(--faint);color:var(--accent);user-select:all}" }));
