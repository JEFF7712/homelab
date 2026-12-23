// Contact sheet of a show in the real 3D room, as the viewer sees it: LED
// gamma, covers, spill on walls and reflections included.
//
//   node sim.mjs SHOW.json OUT.jpg VIEW[,VIEW] FROM TO FRAMES [COLUMNS] [WIDTH]
//
// FROM may be a comma-separated list of times instead (TO and FRAMES ignored).
//
// ROOM is the private RoomPlan room.json; PLAYWRIGHT and CHROME name the
// Playwright package and browser when they are not the defaults. QUALITY=high
// adds mirrors and antialiasing at several times the render time.
import { createServer } from "node:http";
import { readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { gunzipSync } from "node:zlib";
import { roomFrame } from "./score.js";
import { validate, warm } from "./production.mjs";
import { playable } from "./fx-show.js";

const [, , bundlePath, out, views, from, to, count, columns = "4", width = "480"] = process.argv;
if (!count) throw Error("Usage: node sim.mjs SHOW.json OUT.jpg VIEW[,VIEW] FROM TO FRAMES [COLUMNS] [WIDTH]");
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? "playwright");
const roomFile = process.env.ROOM;
if (!roomFile) throw Error("Set ROOM to the private room.json");

const bundle = validate(JSON.parse(await readFile(bundlePath, "utf8")));
await warm(bundle, 8);
const show = playable(bundle.timeline, bundle.score, 8);
const times = from.includes(",")
  ? from.split(",").map(Number)
  : Array.from({ length: +count }, (_, k) => +from + ((+to - +from) * k) / Math.max(1, +count - 1));
const frames = times.map((t) => Buffer.from(roomFrame(show.frame(t).rgb, 8)).toString("base64"));

const types = { js: "text/javascript", json: "application/json", css: "text/css", html: "text/html" };
const base = new URL(".", import.meta.url);
const harness = `import { createRoom } from "/room.js";
try { const room = await createRoom(); room.setBars?.(8);
window.snap = (view, b64) => {
  [...document.querySelectorAll("nav button")].find((b) => b.textContent.trim() === view).click();
  const quality = document.querySelector("#quality"); if (quality.value !== "%QUALITY%") { quality.value = "%QUALITY%"; quality.dispatchEvent(new Event("change")); }
  document.querySelector("#daylight").value = 0; document.querySelector("#lamps").checked = false;
  room.illuminate(Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)), 1);
  room.draw(6, new Uint8Array(17), 1);
  return document.querySelector("main canvas:not(#map)").toDataURL("image/jpeg", 0.9);
}; } catch (error) { window.failed = error.stack; }`;
const server = createServer(async (req, res) => {
  const name = decodeURIComponent(req.url.split("?")[0].slice(1)) || "index.html";
  const send = (body, type) => (res.writeHead(200, { "content-type": type }), res.end(body));
  const type = types[name.split(".").pop()] ?? "application/octet-stream";
  if (name === "studio.js") return send(harness.replaceAll("%QUALITY%", process.env.QUALITY ?? "low"), type);
  if (name === "rehearse.js") return send("", type);
  if (name === "room.json") return send(await readFile(roomFile), type);
  for (const [path, unpack] of [[name], ["assets/" + name], [name + ".gz", true]])
    try {
      const body = await readFile(new URL(path, base));
      return send(unpack ? gunzipSync(body) : body, type);
    } catch {}
  res.writeHead(404).end();
}).listen(0, "127.0.0.1");
await new Promise((ready) => server.once("listening", ready));

const browser = await chromium.launch({
  executablePath: process.env.CHROME,
  args: ["--enable-unsafe-swiftshader", "--no-sandbox", "--ignore-gpu-blocklist"],
});
try {
  const page = await browser.newPage({ viewport: { width: Math.max(900, +width), height: 760 } });
  page.setDefaultTimeout(600000);
  page.on("pageerror", (error) => console.error(error.message));
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.waitForFunction(() => window.snap || window.failed);
  const failed = await page.evaluate(() => window.failed);
  if (failed) throw Error(failed);
  const shots = [];
  for (const view of views.split(","))
    for (const [k, frame] of frames.entries())
      shots.push([`${view} ${times[k].toFixed(2)}`, await page.evaluate(([v, f]) => window.snap(v, f), [view, frame])]);
  const sheet = await browser.newPage({ viewport: { width: columns * width, height: 400 } });
  await sheet.setContent(
    `<body style="margin:0;background:#000;display:grid;grid-template-columns:repeat(${+columns},1fr);font:13px sans-serif;color:#fff">` +
      shots.map(([label, src]) => `<div style="position:relative"><img style="width:100%;display:block" src="${src}"><b style="position:absolute;left:4px;top:2px">${label}</b></div>`).join(""),
  );
  await writeFile(out, await sheet.screenshot({ fullPage: true, type: "jpeg", quality: 88 }));
} finally {
  await browser.close();
  server.close();
}
