import { $, api, ask, dur, el, poll, refresh, say, setKey, state, STORE, subscribe } from "/core.js";
import { ready } from "/font.js";
import { marker, settle, still, turnTo } from "/motion.js";
import { createPool, solo } from "/pool3d.js";
import { startShell } from "/shell.js";
import { turn } from "/scroll.js";
import { startTips } from "/tips.js";
import overview from "/overview.js";
import jobs from "/jobs.js";
import machines from "/machines.js";
import run from "/submit.js";
import files from "/storage.js";
import automate from "/workflows.js";
import people from "/members.js";
import setup from "/setup.js";

/* A page is mount(root, args) returning {update(data, prev)?, destroy()?}.
   mount runs once per navigation; update runs at once and on every poll. */
const pages = { "": overview, jobs, machines, run, files, automate, people, setup };
const names = { "": "pool" };
const nowhere = { mount(root) { root.append(el("h1", null, "No such page"), el("p", { class: "note" }, "Nothing is at this address. "), el("a", { href: "#/" }, "Go to the pool")); } };
let page = null, route = null;

const links = new Map(Object.keys(pages).map(name => [name, el("a", { href: "#/" + name }, names[name] || name)]));
const more = el("button", { id: "more", type: "button", "aria-expanded": "false", onclick: () => tray(!$("app").classList.contains("tray")) }, "more");
$("nav").append(...links.values());
links.get("run").after(more);
const narrow = matchMedia("(max-width:600px)"), place = () => { narrow.matches ? $("nav").append($("find")) : $("who").before($("find")); $("find").textContent = narrow.matches ? "find" : "ctrl k"; };
narrow.addEventListener("change", place); place();
$("find").addEventListener("click", () => tray(false));
// With the tray closed, "more" stands for the pages inside it.
marker($("nav"), () => {
  const link = $("nav").querySelector("[aria-current]");
  return narrow.matches && link && !$("app").classList.contains("tray") && more.compareDocumentPosition(link) & 4 ? more : link;
}, tab => narrow.matches ? tab.offsetTop - 1 : $("nav").clientHeight - 1);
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
  const arrive = turn();
  let known = null, args = [];
  try {
    const [name, ...rest] = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
    if (Object.hasOwn(pages, name)) { known = name; args = rest; }
  } catch { /* not a valid address */ }
  const next = known === null ? location.hash : [known, ...args].join("/");
  if (next === route) return;
  route = next;
  page?.destroy?.();
  tray(false);
  links.forEach((link, name) => {
    if (name === known) { link.setAttribute("aria-current", "page"); link.scrollIntoView({ block: "nearest", inline: "nearest" }); }
    else link.removeAttribute("aria-current");
  });
  document.title = [args[0], known === null ? "no such page" : names[known] || known, "gpu pool"].filter(Boolean).join(" · ");
  const root = el("div");
  $("view").replaceChildren(root);
  page = (pages[known] || nowhere).mount(root, args) || {};
  page.update?.(state.data, null);
  arrive();
  turnTo(root);
  // Keyboard and screen reader users start at the new page instead of losing their place.
  const title = root.querySelector("h1");
  if (moved && title && document.activeElement === document.body) { title.tabIndex = -1; title.focus({ preventScroll: true }); }
  moved = true;
}
let moved = false;
addEventListener("hashchange", () => { if (!invited()) navigate(); });

let art = null;
function entry(section) {
  $("app").hidden = Boolean(section); $("entry").hidden = !section;
  for (const id of ["login", "waiting", "join", "welcome"]) $(id).hidden = id !== section;
  if (section && !art) ready.then(() => {
    if (art || !$("app").hidden) return;
    // Closing the art gives up its canvas for good, so each visit draws on a new one.
    const canvas = $("entry-art").cloneNode(); $("entry-art").replaceWith(canvas);
    art = createPool(canvas, { layout: solo(innerWidth > 900 ? -.42 : 0, innerWidth > 900 ? 0 : .62) });
    art?.set([{ id: "entry", model: "gpu pool", n: 22, load: .8, fill: .6, live: 1 }]);
  });
  // The chip keeps drawing while the sign-in page dissolves into the pool.
  if (!section && art) { setTimeout(art.destroy, still() ? 0 : settle + 200); art = null; }
}

function leave() { route = null; moved = false; page?.destroy?.(); page = null; $("view").replaceChildren(); }
export function logout() {
  setKey(""); leave(); $("new-key").textContent = ""; $("entry-error").textContent = "";
  history.replaceState(null, "", "#/");
  entry("login");
}

function notify(data, prev) {
  if (!prev || localStorage.getItem("gpu-notify") !== data.me.name || window.Notification?.permission !== "granted") return;
  const before = new Map(prev.jobs.filter(j => j.mine).map(j => [j.id, j]));
  const send = (text, tag, to) => { try { const note = new Notification(text, { tag, icon: "/icon.png" }); note.onclick = () => { focus(); if (to) location.hash = to; note.close(); }; } catch { /* unsupported outside a service worker */ } };
  for (const job of data.jobs.filter(j => j.mine)) {
    const old = before.get(job.id);
    if (old && (old.state !== job.state || job.interruptions > old.interruptions)) send(`GPU job ${job.id} is ${job.state}`, job.id, "#/jobs/" + job.id);
  }
  const limit = data.me.quota_bytes * .8;
  if (prev.me.used_bytes < limit && data.me.used_bytes >= limit) send("GPU pool storage is over 80% full", "storage", "#/files");
}

subscribe(({ data, prev, error }) => {
  if (!$("join").hidden) return;
  if (error === "unauthorized") {
    const back = location.hash;
    logout(); history.replaceState(null, "", back || "#/"); $("entry-error").textContent = "That key is unknown, expired or was replaced."; return;
  }
  if (!data) { if ($("login").hidden) entry("waiting"); $("entry-error").textContent = error; return; }
  if ($("app").hidden && $("welcome").hidden) { $("entry-error").textContent = ""; entry(null); }
  $("who").textContent = data.me.name; $("who").href = "#/people/" + data.me.name;
  tick();
  if (error) return;
  notify(data, prev);
  navigate();
  page?.update?.(data, prev);
});

let lost = false;
function tick() {
  const age = (Date.now() - state.at) / 1000;
  const stale = Boolean(state.error) || age > 20;
  if ($("live").classList.toggle("stale", stale) !== lost) { lost = stale; $("contact").textContent = stale ? "No contact with the hub." : "Connected to the hub again."; }
  const text = stale ? "no contact for " + dur(age) : "live";
  if ($("live").textContent !== text) $("live").textContent = text;
  const about = stale ? state.error || "The hub has not answered lately." : "Updated every 5 seconds.";
  if ($("live").dataset.tip !== about) $("live").dataset.tip = about;
}
setInterval(() => { if (state.data) tick(); }, 1000);

$("login-form").addEventListener("submit", event => {
  event.preventDefault();
  $("entry-error").textContent = "";
  setKey($("key").value.trim()); $("key").value = "";
  refresh();
});


startTips();
startShell({ logout, pages: Object.keys(pages).map(name => [names[name] || name, name]) });

// An invite link can also be opened in a tab that is already on the site.
function invited() {
  const code = new URLSearchParams(location.hash.slice(1)).get("join");
  if (!code) return false;
  history.replaceState(null, "", "#/");
  $("entry-error").textContent = ""; $("accept").disabled = false;
  entry("join");
  $("accept").onclick = async () => {
    $("accept").disabled = true;
    if (state.key && !await ask("You are already signed in here. Accepting replaces the key stored in this browser.", "Accept invite", "Stay signed in")) return back();
    try {
      const made = await api("POST", "join", { code });
      leave(); setKey(made.key);
      $("new-key").textContent = made.key; $("entry-error").textContent = ""; $("copy-key").textContent = "Copy key";
      entry("welcome");
      $("copy-key").onclick = async () => { try { await navigator.clipboard.writeText(made.key); $("copy-key").textContent = "Copied"; } catch { $("entry-error").textContent = "Copying is blocked. Select the key instead."; } };
      $("enter").onclick = () => { $("welcome").hidden = true; $("new-key").textContent = ""; $("entry-error").textContent = ""; refresh(); };
    } catch (error) { $("entry-error").textContent = error.message; $("accept").disabled = false; }
  };
  return true;
}
function back() {
  $("join").hidden = true; $("entry-error").textContent = "";
  if (state.key) refresh(); else entry("login");
}
$("have-key").addEventListener("click", back);
if (!invited()) state.key ? ready.then(refresh) : entry("login");

// Signing in or out in one tab applies to the others.
addEventListener("storage", event => {
  const key = localStorage.getItem(STORE) || "";
  if ((event.key !== null && event.key !== STORE) || key === state.key || !$("welcome").hidden) return;
  if (!key) return logout();
  leave(); setKey(key); refresh();
});

setInterval(() => {
  if (!$("join").hidden) return;
  if (!document.hidden || localStorage.getItem("gpu-notify") === state.data?.me.name) poll();
}, 5000);
document.addEventListener("visibilitychange", () => { if (!document.hidden && $("join").hidden) poll(); });
