import { ago, ask, button, bytes, el, field, refresh, say, state, table, when } from "/core.js";
import { figures } from "/charts.js";
import { danger, dim, download, form, heading, input, listing, num, onDrop, opener, picker, plural, status, upload } from "/transfer.js";

const CAP = 500;
const link = path => "#/files/" + path.split("/").map(encodeURIComponent).join("/");

function mount(root, args) {
  const { prefix } = state.data.me;
  const folder = args.filter(Boolean).join("/") || prefix, inside = folder && folder + "/";
  let items = null, serial = 0, gone = false, sending = false, failed = false, seen;

  // An isolated key opens its own folder and its own job results, nothing above them.
  const own = prefix && (folder + "/").startsWith(prefix + "/") ? prefix.split("/").length : 0;
  const crumbs = [folder === prefix ? "files" : el("a", { href: "#/files" }, "files")];
  folder.split("/").filter(Boolean).forEach((part, i, parts) => {
    const path = parts.slice(0, i + 1).join("/");
    if (i >= own) crumbs.push(" / ", path === folder || (prefix && path === "jobs") ? part : el("a", { href: link(path) }, part));
  });

  const numbers = figures(["Storage used", "Free", "Here", "Files here", "Last change"]), notice = status();
  const summary = el("span", { class: "dim end", role: "status" }), note = el("p", { class: "note" });
  const find = el("input", { type: "search", placeholder: "Part of a name", oninput: draw });
  const grid = table([{ h: "name", cls: "wrap" }, { h: "size", cls: "num", bare: true }, { h: "modified", bare: true }, num("")], { label: "Files" });
  const create = form("Open folder", [field("Folder name", input("name", { placeholder: "models/input" }), "half")], ({ name }) => {
    const path = name.split("/").map(part => part.trim()).filter(part => part && part !== ".");
    if (!path.length || path.includes("..")) throw new Error("Type a folder name.");
    location.hash = link(inside + path.join("/"));
  });

  const row = (key, path, label, item, question, get) => ({ key, cells: [label, bytes(item.size), when(item.mtime), { sig: question + item.sha256, make: () =>
    el("div", { class: "row" }, get, danger("Delete", path, question, "files?" + new URLSearchParams({ path }), load)) }] });
  function getter(item) {
    const node = button("Download", async () => { try { await download(item); say("Downloaded and verified " + item.path); } finally { load(); } }, "link");
    node.ariaLabel = "Download " + item.path;
    return node;
  }

  function draw() {
    const query = find.value.trim().toLowerCase(), groups = new Map(), files = [];
    let size = 0, count = 0;
    for (const item of items || []) {
      const rest = item.path === folder ? folder.split("/").pop() : item.path.slice(inside.length), cut = query ? -1 : rest.indexOf("/");
      if (!rest.toLowerCase().includes(query)) continue;
      size += item.size; count++;
      if (cut < 0) { files.push(row("f:" + item.path, item.path, rest, item, `Delete ${item.path}?`, getter(item))); continue; }
      const key = rest.slice(0, cut), group = groups.get(key) || { size: 0, count: 0, mtime: 0 };
      groups.set(key, { size: group.size + item.size, count: group.count + 1, mtime: Math.max(group.mtime, item.mtime) });
    }
    const rows = [...groups].map(([key, group]) => {
      const path = inside + key, held = plural(group.count, "file");
      return row("d:" + path, path, { sig: held, make: () => el("span", null, el("a", { href: link(path) }, key + "/"), el("span", { class: "dim" }, " " + held)) }, group,
        `Delete ${path} and the ${held} in it, ${bytes(group.size)}?${path.startsWith("jobs") ? " Job results and checkpoints in it are lost." : ""}`);
    }).concat(files);
    grid.render(rows.slice(0, CAP), !items ? "Loading files." : query ? "No file here matches." : folder === prefix ? "No files yet. Upload one, or drop it here." : "Empty. Upload a file to create this folder.");
    note.textContent = rows.length > CAP ? `Showing ${CAP} of ${rows.length.toLocaleString()}. Open a folder or filter for the rest.` : "";
    summary.textContent = query ? `${plural(count, "file")} match, ${bytes(size)}` : "";
    tally();
  }
  function tally() {
    const unknown = failed ? "n/a" : "", { used_bytes: used, quota_bytes: quota } = state.data.me, all = items || [], newest = all.reduce((at, item) => Math.max(at, item.mtime), 0), big = all.reduce((top, item) => item.size > (top?.size || 0) ? item : top, null);
    numbers.set([[bytes(used), `${Math.round(100 * used / quota)}% of ${bytes(quota)}`], [bytes(Math.max(0, quota - used)), used > quota * .8 ? "running low" : "for uploads and results"], [items ? bytes(all.reduce((n, item) => n + item.size, 0)) : unknown, big ? `largest ${bytes(big.size)}` : items ? "nothing stored" : ""],
      [items ? all.length.toLocaleString() : unknown, folder ? "in " + folder : "in every folder"], [newest ? ago(newest) : items ? "never" : unknown, newest ? when(newest) : ""]]);
  }
  async function load() {
    const ticket = ++serial;
    try {
      const found = await listing(folder);
      if (ticket === serial && !gone) { items = found; failed = false; draw(); }
    } catch (error) { if (ticket === serial && !gone) { items = null; failed = true; draw(); grid.render([], `The files didn’t load: ${error.message} Trying again.`); } }
  }

  async function send(files) {
    if (sending) return say("Wait for the current upload to finish.", "bad");
    sending = true;
    let text, bad = false;
    try {
      const taken = new Set((await listing(folder)).map(item => item.path)), clash = files.filter(file => taken.has(inside + file.name));
      if (clash.length && !await ask(`Already here: ${clash.map(file => file.name).join(", ")}. Replace?`, "Replace", "Skip")) files = files.filter(file => !clash.includes(file));
      for (const file of files) await upload(file, inside + file.name, notice.show);
      text = files.length ? "Uploaded " + files.map(file => file.name).join(", ") : "Nothing uploaded";
    } catch (error) { text = error.message; bad = true; }
    sending = false; notice.show(text, bad); say(text, bad ? "bad" : ""); load(); refresh();
  }

  root.className = "stack"; root.style = "min-height:60vh;align-content:start";
  root.append(heading("h1", "Files", opener("New folder", create), picker("Upload files", send, "main")), numbers.node, create, notice, el("div", { class: "head" }, el("nav", { "aria-label": "Folder", style: { "overflow-wrap": "anywhere" } }, crumbs), summary),
    el("div", { class: "form" }, field("Filter, including subfolders", find, "half")), grid.node, note,
    dim("For whole folders and files over 128 MiB, use ", el("code", null, "gpu-pool put"), " and ", el("code", null, "gpu-pool get"), "."));
  onDrop(root, send);
  draw();

  return {
    update({ me }) {
      if (seen === me.used_bytes && !failed) return;
      seen = me.used_bytes;
      load();
    },
    destroy() { gone = true; },
  };
}
export default { mount };
