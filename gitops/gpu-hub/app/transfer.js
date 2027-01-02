// File transfer and form helpers the working pages share.
import { api, ask, button, bytes, el, meter, refresh, say, state } from "/core.js";
import { arrive } from "/motion.js";

export const LIMIT = 128 * 1024 * 1024;
const CHUNK = 8 * 1024 * 1024;
export const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;
export const listing = path => api("GET", "files?" + new URLSearchParams({ path }));

async function content(method, query, body) {
  const response = await fetch("/api/files/content?" + new URLSearchParams(query), { method, headers: { Authorization: "Bearer " + state.key }, body });
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).error || "The transfer failed. Try again.");
  return response;
}
const sha256 = async data => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", data)), b => b.toString(16).padStart(2, "0")).join("");

// An empty file still needs one request.
export async function upload(file, path, show) {
  if (file.size > LIMIT) throw new Error(`${file.name} is over 128 MiB. Use gpu-pool put.`);
  const session = state.key, sum = await sha256(await file.arrayBuffer()), id = crypto.randomUUID().replaceAll("-", "");
  let offset = 0;
  do {
    if (state.key !== session) throw new Error("The upload stopped because you signed out.");
    show(`Uploading ${file.name}, ${bytes(offset)} of ${bytes(file.size)}`, false, file.size ? offset / file.size : 0);
    const part = file.slice(offset, offset + CHUNK);
    await content("PUT", { path, offset, total: file.size, mtime: file.lastModified / 1000, upload: id, sha256: sum }, part);
    offset += part.size;
  } while (offset < file.size);
}

export async function download(item) {
  if (item.size > LIMIT) throw new Error(`Over 128 MiB. Run: gpu-pool get ${item.path} .`);
  const data = await (await content("GET", { path: item.path })).arrayBuffer();
  if (data.byteLength !== item.size || await sha256(data) !== item.sha256) throw new Error("The file changed. Try again.");
  const href = URL.createObjectURL(new Blob([data]));
  el("a", { href, download: item.path.split("/").pop() }).click();
  setTimeout(() => URL.revokeObjectURL(href), 30000);
}

// Drags that carry no files, such as text into a field, pass through.
export function onDrop(node, take) {
  const on = (type, run) => node.addEventListener(type, event => { if (event.dataTransfer?.types.includes("Files")) run(event); });
  const mark = state => node.classList.toggle("dropping", state);
  on("dragover", event => { event.preventDefault(); mark(true); });
  on("dragleave", event => { if (!node.contains(event.relatedTarget)) mark(false); });
  on("drop", event => {
    event.preventDefault(); mark(false);
    if ([...event.dataTransfer.items].some(item => item.webkitGetAsEntry?.()?.isDirectory)) say("Drop files, or use gpu-pool put for folders.", "bad");
    else take([...event.dataTransfer.files]);
  });
}
export function picker(label, take, cls) {
  const files = el("input", { type: "file", multiple: true, hidden: true });
  files.addEventListener("change", () => { const chosen = [...files.files]; files.value = ""; if (chosen.length) take(chosen); });
  return el("span", null, button(label, () => files.click(), cls), files);
}
export function status() {
  const said = el("span"), bar = meter(0), node = el("p", { role: "status", hidden: true }, said, bar);
  // done is the part of an upload that arrived, from 0 to 1.
  node.show = (text, bad, done) => { said.textContent = text; bar.hidden = done == null; bar.firstChild.style.setProperty("--v", done || 0); node.className = bad ? "bad" : "dim"; node.hidden = false; };
  return node;
}

export const heading = (tag, text, ...end) => el("div", { class: "head" }, el(tag, null, text), el("div", { class: "row end" }, ...end));
// A pattern comes with {rule}, the words for what it accepts.
export function input(name, { rule, ...props } = {}) {
  const node = el("input", { name, required: true, autocomplete: "off", autocapitalize: "none", spellcheck: "false", ...props });
  if (rule) node.addEventListener("input", () => node.setCustomValidity(node.validity.patternMismatch ? rule : ""));
  return node;
}
export const number = (name, value, min, max, step = "any") => input(name, { type: "number", value: String(value), min, max, step });
export const num = (h, tip) => ({ h, tip, cls: "num" });
export const dim = (...kids) => el("p", { class: "dim wide" }, kids);
export function copier(text, label = "Copy") {
  return button(label, async node => {
    try { await navigator.clipboard.writeText(text()); } catch { throw new Error("Copying is blocked. Select the text instead."); }
    node.textContent = "Copied"; setTimeout(() => { node.textContent = label; }, 1800);
  });
}

export function reveal() {
  const note = el("p"), value = el("pre", { tabindex: "0", style: { margin: "12px 0" } });
  const node = el("div", { hidden: true }, note, value, el("div", { class: "row" }, copier(() => value.textContent), button("Done", () => { node.hidden = true; value.textContent = ""; })));
  return { node, show(message, text) { note.textContent = message; value.textContent = text; node.hidden = false; arrive(node); value.focus(); } };
}

// Closes once run(values) succeeds. Return false to keep it open.
export function form(verb, controls, run) {
  const error = el("p", { class: "bad wide", role: "alert" }), send = el("button", { class: "main" }, verb);
  const node = el("form", { class: "form", "aria-label": verb }, controls, el("div", { class: "wide row" }, send), error);
  node.addEventListener("submit", async event => {
    event.preventDefault();
    send.disabled = true; error.textContent = "";
    try { if (await run(Object.fromEntries(new FormData(node))) !== false) { node.reset(); node.fold?.(false); } }
    catch (problem) { error.textContent = problem.message; } finally { send.disabled = false; }
  });
  return node;
}
export function opener(label, node, cls) {
  const toggle = el("button", { type: "button", class: cls, onclick: () => node.fold(node.hidden) }, label);
  node.fold = open => {
    node.hidden = !open; toggle.textContent = open ? "Close" : label; toggle.setAttribute("aria-expanded", String(open));
    if (open) arrive(node);
    (open ? node.querySelector("input,select") : toggle)?.focus();
  };
  node.fold(false);
  return toggle;
}
export function danger(verb, name, question, path, after) {
  const node = button(verb, async () => {
    if (!await ask(question, verb)) return;
    await api("DELETE", path); say(`${verb} ${name}: done`);
    await Promise.all([after?.(), refresh()]);
  }, "link danger");
  node.ariaLabel = `${verb} ${name}`;
  return node;
}
