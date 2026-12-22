// Pack the finish maps. Runs in a headless browser for its canvas and WebP
// encoder:
//   node bake/maps.mjs SOURCES OUT [name...]     (PLAYWRIGHT, CHROME in env)
// SOURCES holds the Poly Haven scans (CC0) named in `scans`, as
// <id>-color.jpg, <id>-normal.jpg and <id>-rough.jpg. Everything else is
// drawn here. A finish has a colour image and/or a detail strip: normal x,
// normal y and value stacked in one grey image, which WebP keeps sharp.
import { createRequire } from "node:module";
import { createServer } from "node:http";
import { existsSync, readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";

const [, , sources, out, ...only] = process.argv;
const { chromium } = createRequire(import.meta.url)(
  process.env.PLAYWRIGHT ?? "playwright",
);
const here = new URL(".", import.meta.url).pathname;
mkdirSync(out, { recursive: true });
const server = createServer((request, response) => {
  const name = request.url.slice(1);
  if (!name) {
    response.setHeader("Content-Type", "text/html");
    return response.end("<!doctype html>");
  }
  const file = name === "draw.js" ? join(here, name) : join(sources, name);
  if (!existsSync(file)) return response.writeHead(404).end();
  if (name.endsWith(".js"))
    response.setHeader("Content-Type", "text/javascript");
  response.end(readFileSync(file));
}).listen(0, "127.0.0.1");
await new Promise((resolve) => server.once("listening", resolve));
const browser = await chromium.launch({
  executablePath: process.env.CHROME,
  args: ["--no-sandbox"],
});
try {
  const page = await browser.newPage();
  page.on("pageerror", (error) => console.error(error.message));
  await page.goto(`http://127.0.0.1:${server.address().port}/`);
  await page.addScriptTag({ url: "/draw.js", type: "module" });
  await page.waitForFunction(() => window.maps);
  for (const name of await page.evaluate(() => Object.keys(window.maps))) {
    if (only.length && !only.includes(name)) continue;
    const files = await page.evaluate((n) => window.make(n), name);
    for (const [file, data] of Object.entries(files)) {
      const bytes = Buffer.from(data, "base64");
      writeFileSync(join(out, file), bytes);
      console.log(file, bytes.length);
    }
  }
} finally {
  await browser.close();
  server.close();
}
