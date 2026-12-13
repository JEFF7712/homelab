// Run locally on the LAN. Never included in Studio's deployed assets.
import { createSocket } from "node:dgram";
import { createServer } from "node:http";
import { once } from "node:events";
import { createHash, randomUUID } from "node:crypto";
import { createReadStream } from "node:fs";
import { readFile, writeFile, stat } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import * as calibration from "./calibration.mjs";
import { compile } from "../../gitops/websites/music-studio/score.js";
import shows from "../../gitops/websites/music-studio/shows.json" with { type: "json" };
import stateside from "../../gitops/websites/music-studio/stateside.json" with { type: "json" };

const pixels = 119,
  bytes = pixels * 3,
  loopback = "127.0.0.1";
const read = async (path) => readFile(new URL(path, import.meta.url), "utf8");

function packet(rgb) {
  // DDP v1 PUSH, sequence disabled, RGB24, display 1, offset zero.
  const out = Buffer.alloc(10 + bytes);
  out.set([0x41, 0, 0x0b, 1]);
  out.writeUInt16BE(bytes, 8);
  for (let i = 0; i < bytes; i++) out[10 + i] = Math.round(rgb[i] * 0.25);
  return out;
}

export function calibrationShow() {
  return {
    title: "Dining strip calibration",
    duration: calibration.duration,
    packet(t) {
      if (!Number.isFinite(t) || t < 0 || t >= calibration.duration)
        throw Error("Invalid playhead");
      return packet(calibration.sweep(t, pixels));
    },
  };
}

export function diningShow(id, version) {
  if (
    !["stateside", "reminder"].includes(id) ||
    !["grid", "context"].includes(version)
  )
    throw Error("Choose stateside or reminder and grid or context");
  const score = shows.pairs[id][version];
  return fromBundle({
    timeline: id === "stateside" ? stateside : shows.reminder.timeline,
    score,
  });
}

export function fromBundle({ timeline, score, audioSha256 }) {
  if (
    audioSha256 !== undefined &&
    (typeof audioSha256 !== "string" || !/^[a-f0-9]{64}$/.test(audioSha256))
  )
    throw Error("Invalid audio SHA-256");
  const show = compile(timeline, score, 4);
  const index = show.fixtures.findIndex(([name]) => name === "Dining");
  if (show.fixtures[index]?.[1] !== pixels)
    throw Error("Dining layout changed");
  const offset =
    3 * show.fixtures.slice(0, index).reduce((n, f) => n + f[1], 0);
  return {
    title: score.title,
    audioSha256,
    duration: show.duration,
    packet(t) {
      if (!Number.isFinite(t) || t < 0 || t >= show.duration)
        throw Error("Invalid playhead");
      const { rgb } = show.frame(t);
      return packet(rgb.subarray(offset, offset + bytes));
    },
  };
}

export function checkOwner({ info, state }, virtuals, source, previous) {
  if (
    info.name !== "Dining Room Strip" ||
    info.leds?.count !== pixels ||
    state.seg?.length !== 1 ||
    state.seg[0].start !== 0 ||
    state.seg[0].stop !== pixels ||
    state.seg[0].rev !== false ||
    state.seg[0].on !== true ||
    state.on !== true ||
    state.lor !== 0
  )
    throw Error("Dining strip off, overridden or mapping changed");
  if (
    previous === undefined
      ? info.live !== false
      : info.live !== true || info.lm !== "DDP" || info.lip !== source
  )
    throw Error("Realtime source busy or lost");
  const target = "dining-room-strip";
  const owners = Object.values(virtuals).filter((v) =>
    v.segments.some((s) => s[0] === target),
  );
  if (
    owners.length !== 1 ||
    owners[0].active !== false ||
    owners[0].streaming !== false ||
    JSON.stringify(owners[0].segments) !==
      JSON.stringify([[target, 0, pixels - 1, false]])
  )
    throw Error("LedFx active or mapping changed");
  const fingerprint = JSON.stringify([
    state.bri,
    state.ps,
    state.pl,
    state.seg,
  ]);
  if (previous !== undefined && previous !== fingerprint)
    throw Error("Manual change detected");
  return fingerprint;
}

async function get(url) {
  const r = await fetch(url, {
    signal: AbortSignal.timeout(800),
    redirect: "error",
  });
  if (!r.ok) throw Error("Controller check failed");
  return r.json();
}
async function guard(address, source, previous) {
  const base = "http://" + address + "/json";
  const [device, ledfx, cfg] = await Promise.all([
    get(base),
    get("http://10.0.30.15:8888/api/virtuals"),
    previous === undefined ? get(base + "/cfg") : null,
  ]);
  if (previous === undefined) {
    const live = cfg.if.live;
    if (
      live.en !== true ||
      live.maxbri !== false ||
      live.offset !== 0 ||
      live.mso !== false ||
      !Number.isInteger(live.timeout) ||
      live.timeout < 1 ||
      live.timeout > 30
    )
      throw Error("Unexpected WLED realtime settings");
  }
  return checkOwner(device, ledfx.virtuals, source, previous);
}

// A check can take longer than a frame. Drop the waiting sample and always
// get a fresh playhead after a check. No pending timer can emit a frame.
export function transport(show, check, send, now = () => performance.now()) {
  let owner,
    last,
    checked,
    position,
    serial = 0;
  function stop() {
    owner = undefined;
    serial++;
  }
  async function command(action, t, age = 0, advance = 0) {
    if (
      !Number.isFinite(age) ||
      age < -150 ||
      age >= 1000 ||
      (action === "arm" && age > 150)
    ) {
      stop();
      throw Error("Stale sample");
    }
    if (action === "stop") {
      stop();
      return "Released";
    }
    if (action === "arm") {
      stop();
      const attempt = serial;
      const result = await check();
      if (attempt !== serial) throw Error("Cancelled");
      owner = result;
      last = checked = now();
      position = -1;
      return "Ready";
    }
    if (action !== "frame" || owner === undefined || now() - last > 1000) {
      stop();
      throw Error("Output idle. Arm again.");
    }
    // A single delayed request must never refresh the idle deadline.
    if (age > 150) return "Skipped";
    if (now() - checked >= 600) {
      const attempt = serial;
      try {
        await check(owner);
      } catch (error) {
        stop();
        throw error;
      }
      if (attempt !== serial || now() - last > 1000) {
        stop();
        throw Error("Output interrupted");
      }
      checked = now();
      return "Checked";
    }
    if (t === position || (position !== -1 && now() - last < 32))
      return "Waiting";
    if (
      !Number.isInteger(advance) ||
      Math.abs(advance) > 500 ||
      !Number.isFinite(t) ||
      t < 0
    ) {
      stop();
      throw Error("Invalid clock or advance");
    }
    // Padding at both ends prevents an early first cue or an out-of-range
    // sample while the audio finishes. Always check idleness on the raw clock.
    const sample = t + advance / 1000;
    send(
      sample < 0 || sample >= show.duration
        ? packet(new Uint8Array(bytes))
        : show.packet(sample),
    );
    last = now();
    position = t;
    return "Sent";
  }
  return { command, stop };
}

async function loadBundle(file) {
  if (!file) throw Error("Supply a director show JSON file");
  const meta = await stat(file);
  if (!meta.isFile() || meta.size > 2000000)
    throw Error("Expected a show file up to 2 MB");
  const bundle = JSON.parse(await readFile(file, "utf8"));
  if (!bundle?.timeline || !bundle.score)
    throw Error("Expected both timeline and score");
  return bundle;
}

// Preserve the chosen recording across replays. This cannot independently
// establish which file was used to compute a legacy timeline.
export async function bind(file, audio, destination) {
  const bundle = await loadBundle(file);
  fromBundle(bundle);
  const meta = await stat(audio);
  if (!meta.isFile() || meta.size === 0 || meta.size > 256 * 1024 * 1024)
    throw Error("Expected audio up to 256 MiB");
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(audio)) hash.update(chunk);
  const digest = hash.digest("hex");
  if (bundle.audioSha256 !== undefined && bundle.audioSha256 !== digest)
    throw Error("Recording mismatch");
  const json = JSON.stringify({ ...bundle, audioSha256: digest });
  if (Buffer.byteLength(json) + 1 > 2000000)
    throw Error("Bound show exceeds 2 MB");
  await writeFile(destination, json + "\n", { flag: "wx", mode: 0o600 });
}

async function run() {
  const args = process.argv.slice(2);
  const id = args.shift();
  if (id === "bind") {
    if (args.length !== 3)
      throw Error("Usage: bind show.json recording.flac new-show.json");
    return bind(...args);
  }
  const calibrating = id === "calibrate";
  const version = calibrating ? undefined : args.shift();
  const [mode, ...extra] = args;
  if (extra.length || !["--dining", undefined].includes(mode))
    throw Error("Unknown option");
  const show = calibrating
    ? calibrationShow()
    : id === "show"
      ? fromBundle(await loadBundle(version))
      : diningShow(id, version);
  if (mode && id === "show" && !show.audioSha256)
    throw Error(
      "Bind the imported show to the original audio before using --dining",
    );
  let address = loopback,
    port;
  const udp = createSocket("udp4");
  let count = 0;
  if (mode) {
    const device = JSON.parse(await read("../../config/wled/controllers.json"))
      .controllers["dining-room"].device;
    address = JSON.parse(await read("../../tofu/opnsense/main.tf.json")).locals
      .dhcpv4_reservations[device].ip_address;
    port = 4048;
  } else {
    const sink = createSocket("udp4");
    sink.on("message", (msg) => {
      if (msg.length !== 10 + bytes || msg.readUInt16BE(8) !== bytes)
        throw Error("Bad loopback packet");
      count++;
      if (count === 1 || count % 30 === 0)
        console.log("Loopback frames received", count);
    });
    sink.bind(0, loopback);
    await once(sink, "listening");
    port = sink.address().port;
  }
  udp.connect(port, address);
  await once(udp, "connect");
  let lastPacket;
  const player = transport(
    show,
    mode
      ? (prev) => guard(address, udp.address().address, prev)
      : async () => "loopback",
    (packet) => {
      udp.send(packet);
      lastPacket = packet;
    },
  );
  const html = await read("./player.html");
  const token = randomUUID();
  let origin,
    busy = false,
    client;
  const server = createServer(async (req, res) => {
    res.setHeader("Cache-Control", "no-store");
    res.setHeader(
      "Content-Security-Policy",
      "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; media-src blob: 'self'; connect-src 'self'; frame-ancestors 'none'",
    );
    const reply = (status, text) => {
      res.writeHead(status);
      res.end(text);
    };
    if ("http://" + req.headers.host !== origin)
      return reply(404, "Unknown player");
    if (
      calibrating &&
      req.method === "GET" &&
      req.url === "/" + token + "/tone.wav"
    ) {
      res.setHeader("Content-Type", "audio/wav");
      const wav = calibration.recording();
      res.setHeader("Content-Length", wav.length);
      return reply(200, wav);
    }
    if (req.url !== "/" + token) return reply(404, "Unknown player");
    if (req.method === "GET") {
      res.setHeader("Content-Type", "text/html; charset=utf-8");
      return reply(
        200,
        html
          .replace("__DIGEST__", JSON.stringify(show.audioSha256 ?? null))
          .replace("__CALIBRATE__", String(calibrating))
          .replace("__SECONDS__", String(show.duration))
          .replace(
            "__MODE__",
            mode ? "Dining strip · 119 LEDs" : "Simulation · loopback only",
          )
          .replace("__TITLE__", () =>
            show.title
              .replaceAll("&", "&amp;")
              .replaceAll("<", "&lt;")
              .replaceAll(">", "&gt;"),
          ),
      );
    }
    if (
      req.method !== "POST" ||
      req.headers.origin !== origin ||
      !req.headers["x-playhead"]
    )
      return reply(403, "Denied");
    const action = req.headers["x-playhead"];
    const session = req.headers["x-session"];
    if (!session || (action !== "arm" && session !== client))
      return reply(409, "Session expired");
    if (action === "stop") {
      player.stop();
      return reply(200, "Released");
    }
    if (busy) return reply(409, "Busy");
    if (action === "arm") client = session;
    busy = true;
    try {
      const stamp = Number(req.headers["x-time"]);
      const result = await player.command(
        action,
        Number(req.headers["x-position"]),
        Date.now() - stamp,
        Number(req.headers["x-advance"] ?? 0),
      );
      if (result === "Sent")
        res.setHeader("X-RGB", lastPacket.subarray(10).toString("base64"));
      reply(200, result);
    } catch (e) {
      player.stop();
      reply(409, e.message);
    } finally {
      busy = false;
    }
  });
  server.listen(0, loopback);
  await once(server, "listening");
  origin = "http://" + loopback + ":" + server.address().port;
  console.log(
    mode ? "Dining output enabled" : "Loopback only",
    origin + "/" + token,
  );
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href)
  await run();
