import { $, api, ask, dur, el, refresh, say, setKey, state, subscribe } from "/core.js";
import { ready } from "/font.js";
import { createPool, solo } from "/pool3d.js";
import { startShell } from "/shell.js";
import overview from "/overview.js";
import jobs from "/jobs.js";
import machines from "/machines.js";
import run from "/submit.js";
import files from "/storage.js";
import share from "/workflows.js";
import people from "/members.js";
import setup from "/setup.js";

/* A page is mount(root, args) returning {update(data, prev)?, destroy()?}.
   mount runs once per navigation; update runs at once and on every poll. */
const pages = { "": overview, jobs, machines, run, files, share, people, setup };
const names = { "": "pool", share: "automate" };
let page = null, route = null;

const links = new Map(Object.keys(pages).map(name => [name, el("a", { href: "#/" + name }, names[name] || name)]));
const more = el("button", { id: "more", type: "button", "aria-expanded": "false", onclick: () => tray(!$("app").classList.contains("tray")) }, "more");
$("nav").append(...links.values());
links.get("run").after(more);
const narrow = matchMedia("(max-width:600px)"), place = () => { narrow.matches ? $("nav").append($("find")) : $("who").before($("find")); $("find").textContent = narrow.matches ? "find" : "ctrl k"; };
narrow.addEventListener("change", place); place();
$("find").addEventListener("click", () => tray(false));
function tray(open) {
  $("app").classList.toggle("tray", open);
  more.setAttribute("aria-expanded", String(open)); more.textContent = open ? "close" : "more";
}
$("view").addEventListener("click", event => {
  if (!$("app").classList.contains("tray")) return;
  event.preventDefault(); event.stopPropagation(); tray(false);
}, true);

function navigate() {
  if (!state.data || !$("welcome").hidden) return;
  const [name, ...args] = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  const known = name in pages ? name : "";
  const next = [known, ...args].join("/");
  if (next === route) return;
  route = next;
  page?.destroy?.();
  tray(false);
  links.forEach((link, name) => {
    if (name === known) { link.setAttribute("aria-current", "page"); link.scrollIntoView({ block: "nearest", inline: "nearest" }); }
    else link.removeAttribute("aria-current");
  });
  document.title = [args[0], names[known] || known, "gpu pool"].filter(Boolean).join(" · ");
  const root = el("div");
  $("view").replaceChildren(root);
  scrollTo(0, 0);
  page = pages[known].mount(root, args) || {};
  page.update?.(state.data, null);
}
addEventListener("hashchange", navigate);

let art = null;
function entry(section) {
  $("app").hidden = Boolean(section); $("entry").hidden = !section;
  for (const id of ["login", "join", "welcome"]) $(id).hidden = id !== section;
  if (section && !art) ready.then(() => {
    if (art || !$("app").hidden) return;
    art = createPool($("entry-art"), { layout: solo(innerWidth > 900 ? -.42 : 0, innerWidth > 900 ? 0 : .62) });
    art?.set([{ id: "entry", model: "gpu pool", n: 22, load: .8, fill: .6, live: 1 }]);
  });
  if (!section && art) { art.destroy(); art = null; }
}

export function logout() {
  setKey(""); route = null; page?.destroy?.(); page = null;
  $("view").replaceChildren(); $("new-key").textContent = "";
  history.replaceState(null, "", "#/");
  entry("login");
}

function notify(data, prev) {
  if (!prev || localStorage.getItem("gpu-notify") !== data.me.name || window.Notification?.permission !== "granted") return;
  const before = new Map(prev.jobs.filter(j => j.mine).map(j => [j.id, j]));
  const send = (text, tag) => { try { new Notification(text, { tag, icon: "/icon.png" }); } catch { /* unsupported outside a service worker */ } };
  for (const job of data.jobs.filter(j => j.mine)) {
    const old = before.get(job.id);
    if (old && (old.state !== job.state || job.interruptions > old.interruptions)) send(`GPU job ${job.id} is ${job.state}`, job.id);
  }
  const limit = data.me.quota_bytes * .8;
  if (prev.me.used_bytes < limit && data.me.used_bytes >= limit) send("GPU pool storage is over 80% full", "storage");
}

subscribe(({ data, prev, error }) => {
  if (error === "unauthorized") {
    logout(); $("entry-error").textContent = "That key is unknown, expired or was replaced."; return;
  }
  if (!data) { $("entry-error").textContent = error; return; }
  if ($("app").hidden && $("welcome").hidden) { $("entry-error").textContent = ""; entry(null); }
  $("who").textContent = data.me.name;
  tick();
  if (error) return;
  notify(data, prev);
  navigate();
  page?.update?.(data, prev);
});

function tick() {
  const age = (Date.now() - state.at) / 1000;
  const stale = Boolean(state.error) || age > 20;
  $("live").classList.toggle("stale", stale);
  const text = stale ? "no contact for " + dur(age) : "live";
  if ($("live").textContent !== text) $("live").textContent = text;
  $("live").title = state.error;
}
setInterval(() => { if (state.data) tick(); }, 1000);

$("login-form").addEventListener("submit", event => {
  event.preventDefault();
  $("entry-error").textContent = "";
  setKey($("key").value.trim()); $("key").value = "";
  refresh();
});


startShell({ logout, pages: Object.keys(pages).map(name => [names[name] || name, name]) });

const code = new URLSearchParams(location.hash.slice(1)).get("join");
if (code) {
  history.replaceState(null, "", "#/");
  entry("join");
  $("accept").onclick = async () => {
    $("accept").disabled = true;
    if (state.key && !await ask("You are already signed in here. Accepting replaces the key stored in this browser.", "Accept invite", "Stay signed in")) {
      $("accept").disabled = false; refresh(); return;
    }
    try {
      const made = await api("POST", "join", { code });
      setKey(made.key);
      $("new-key").textContent = made.key;
      entry("welcome");
      $("copy-key").onclick = async () => { await navigator.clipboard.writeText(made.key); $("copy-key").textContent = "Copied"; };
      $("enter").onclick = () => { $("welcome").hidden = true; $("new-key").textContent = ""; refresh(); };
    } catch (error) { $("entry-error").textContent = error.message; $("accept").disabled = false; }
  };
} else if (state.key) ready.then(refresh);
else entry("login");

setInterval(() => {
  if (code && !$("join").hidden) return;
  if (!document.hidden || localStorage.getItem("gpu-notify") === state.data?.me.name) refresh();
}, 5000);
document.addEventListener("visibilitychange", () => { if (!document.hidden && $("join").hidden) refresh(); });
