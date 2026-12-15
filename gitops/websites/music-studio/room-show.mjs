// Room show player. Renders a Music Studio score with score.js and streams
// DDP frames to the room's WLED controllers while Home Assistant's
// music_director renews a lease. It never changes controller settings and
// stops on a lost lease, a manual change or another realtime source.
import { createServer } from "node:http";
import { createSocket } from "node:dgram";
import { createHash } from "node:crypto";
import { readdir, readFile } from "node:fs/promises";
import { join } from "node:path";
import { realpathSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { Worker } from "node:worker_threads";
import { gunzipSync } from "node:zlib";
import { compile } from "./score.js";
import {
  bakedShow,
  compileShow,
  frameCount,
  geometry,
  withSongData,
} from "./fx-show.js";

export const outputs = ["windows", "bars", "dining", "counter"];

// The key Music Studio uses for library scores: the canonical timeline.
export function timelineId(timeline) {
  const { version, duration, beats, stems, sections, drops } = timeline;
  return createHash("sha256")
    .update(
      JSON.stringify({ version, duration, beats, stems, sections, drops }),
    )
    .digest("hex");
}

export function findShow(shows, timeline) {
  const id = timelineId(timeline);
  let score = shows.libraryScores?.[id];
  // Another copy of a published recording plays the show on its own analysis.
  if (score?.alias) score = shows.libraryScores[score.alias];
  return score ? { id, score } : null;
}

// Shows render for the couch bars actually wired to the controllers
// (room-layout.json); Studio previews all of the installation's slots.
export function barsWired(layout) {
  return layout.controllers
    .filter((c) => c.output === "bars")
    .reduce((n, c) => n + c.fixtures.length, 0);
}
// Seconds of baked frames ahead of the playhead before playback may start.
export const LEAD = 3;

// Bake an effect-language show on a worker thread. Frames fill a shared
// buffer in song order at many times real time, so the show can play while
// the rest bakes; ready(t) says whether song time t is baked.
export function bakeShow(score, timeline, fps, spawn = bakeThread, bars = 4) {
  timeline = withSongData(timeline, score);
  const { program } = compileShow(score.program, timeline, { bars });
  const geo = geometry(bars);
  const total = frameCount(timeline.duration, fps);
  const shared = new SharedArrayBuffer(total * geo.count * 3);
  const show = bakedShow(
    {
      title: score.title ?? program.title,
      duration: timeline.duration,
      fps,
      fixtures: geo.fixtures,
      positions3d: geo.positions3d,
      pixels: geo.count,
      scenes: [],
    },
    new Uint8Array(shared),
    timeline,
  );
  let done = 0,
    failure;
  const worker = spawn({ program: score.program, timeline, bars, fps, shared });
  worker.on("message", (m) => {
    if (m.error) failure = m.error;
    else done = Math.max(done, m.done);
  });
  worker.on("error", (error) => (failure = error.message));
  show.ready = (t) => {
    if (failure) throw Error("Show failed to render: " + failure);
    return done >= total || Math.max(0, t) * fps < done;
  };
  return show;
}

function bakeThread(workerData) {
  return new Worker(new URL("./room-bake.mjs", import.meta.url), { workerData });
}

// Copy score-ordered pixels into each controller's own pixel order.
export function mapper(layout, fixtures) {
  const offsets = [];
  let at = 0;
  for (const [, count] of fixtures) {
    offsets.push([at, count]);
    at += count;
  }
  const mapped = layout.controllers.flatMap((c) =>
    c.fixtures.map(({ fixture, start }) => {
      const [, count] = offsets[fixture] ?? [];
      if (count === undefined || start < 0 || start + count > c.pixels)
        throw Error("Fixture " + fixture + " does not fit " + c.output);
      return fixture;
    }),
  );
  // Every score fixture appears on exactly one controller.
  if (
    new Set(mapped).size !== mapped.length ||
    mapped.length !== fixtures.length
  )
    throw Error("Room layout does not cover each fixture once");
  return (rgb, scale) =>
    layout.controllers.map((c) => {
      const data = new Uint8Array(c.pixels * 3);
      for (const { fixture, start, reverse } of c.fixtures) {
        const [from, count] = offsets[fixture];
        for (let i = 0; i < count; i++) {
          const src = (from + (reverse ? count - 1 - i : i)) * 3,
            dst = (start + i) * 3;
          for (let k = 0; k < 3; k++)
            data[dst + k] = Math.round(rgb[src + k] * scale);
        }
      }
      return data;
    });
}

// DDP v1 PUSH, RGB24, display 1, offset zero.
export function packet(data) {
  const out = Buffer.alloc(10 + data.length);
  out.set([0x41, 0, 0x0b, 1]);
  out.writeUInt16BE(data.length, 8);
  out.set(data, 10);
  return out;
}

// Small corrections slew so resyncs do not jump; seeks and new songs jump.
export function clock(jump = 0.25, slew = 0.004) {
  let current, target;
  return {
    set(origin) {
      if (current === undefined || Math.abs(origin - current) > jump)
        current = origin;
      target = origin;
    },
    at(now) {
      if (current === undefined) return undefined;
      current += Math.max(-slew, Math.min(slew, target - current));
      return now - current;
    },
    get origin() {
      return current;
    },
  };
}

// A score-ordered sweep for commissioning: each fixture in turn shows a
// head travelling from its first to last score pixel in its own colour.
export function orderShow(fixtures, seconds = 3) {
  const colours = [
    [255, 60, 40],
    [255, 160, 0],
    [60, 255, 80],
    [0, 220, 255],
    [60, 90, 255],
    [200, 60, 255],
    [255, 255, 255],
    [255, 90, 170],
  ];
  const total = fixtures.reduce((n, [, count]) => n + count, 0);
  return {
    title: "Room order test",
    duration: fixtures.length * seconds,
    frame(t) {
      const rgb = new Uint8ClampedArray(total * 3);
      const index = Math.min(fixtures.length - 1, Math.floor(t / seconds));
      const head = (t - index * seconds) / seconds;
      let from = 0;
      for (const [i, [, count]] of fixtures.entries()) {
        if (i === index)
          for (let p = 0; p < count; p++) {
            const d = head * (count - 1) - p;
            const amount = d < 0 ? 0 : Math.exp(-d / 4);
            for (let k = 0; k < 3; k++)
              rgb[(from + p) * 3 + k] = colours[i % colours.length][k] * amount;
          }
        from += count;
      }
      return { rgb };
    },
  };
}

// The playing state. send(controllerIndex, packet) and check(controllers)
// are injected; check resolves to a fingerprint or throws a reason.
export function player(layout, { send, check, now = () => Date.now() / 1000 }) {
  let session = null;
  const status = { state: "idle", reason: "", frames: 0 };
  function stop(reason) {
    if (session && reason) status.reason = reason;
    session = null;
    status.state = "idle";
    status.title = undefined;
  }
  return {
    status,
    now,
    // Start or renew. A new id restarts; the same id renews the lease.
    // hold overrides the lease length; the order test runs unattended.
    async play({
      id,
      show,
      origin,
      brightness = 1,
      enabled = outputs,
      hold = layout.leaseSeconds,
    }) {
      if (
        !Number.isFinite(origin) ||
        !Number.isFinite(brightness) ||
        brightness < 0 ||
        brightness > 1 ||
        !Array.isArray(enabled) ||
        !enabled.every((o) => outputs.includes(o))
      )
        throw Error("Invalid play request");
      const t = now();
      const key = [...enabled].sort().join(",");
      if (session?.id === id && session.key === key) {
        session.clock.set(origin);
        session.lease = t;
        session.brightness = brightness;
        return status;
      }
      const active = layout.controllers
        .map((c, i) => i)
        .filter((i) => enabled.includes(layout.controllers[i].output));
      if (!active.length) throw Error("No enabled outputs");
      const fingerprint = await check(active);
      const c = clock();
      c.set(origin);
      session = {
        id,
        show,
        map: mapper(layout, show.fixtures),
        clock: c,
        lease: now(),
        checked: now(),
        fingerprint,
        active,
        key,
        brightness,
        hold,
      };
      Object.assign(status, {
        state: "playing",
        title: show.title,
        reason: "",
        frames: 0,
      });
      return status;
    },
    stop,
    // One frame. Returns false when idle.
    tick() {
      if (!session) return false;
      const t = now();
      if (t - session.lease > session.hold) {
        stop("lease expired");
        return false;
      }
      const song = session.clock.at(t) + (layout.advanceMs ?? 0) / 1000;
      if (song > session.show.duration + 1) {
        stop("show ended");
        return false;
      }
      const inside = song >= 0 && song <= session.show.duration;
      const { rgb } = session.show.frame(
        Math.max(0, Math.min(song, session.show.duration)),
      );
      const frames = session.map(
        inside ? rgb : new Uint8Array(rgb.length),
        layout.scale * session.brightness,
      );
      for (const i of session.active) send(i, packet(frames[i]));
      status.frames++;
      status.songTime = Math.round(song * 1000) / 1000;
      return true;
    },
    // Re-check ownership about once a second; a changed fingerprint means
    // someone else took a controller.
    async guard() {
      const current = session;
      if (!current || now() - current.checked < 1) return;
      current.checked = now();
      try {
        const fingerprint = await check(current.active);
        if (session === current && fingerprint !== current.fingerprint)
          stop("manual change");
      } catch (error) {
        if (session === current) stop(error.message);
      }
    },
  };
}

async function getJson(url) {
  const r = await fetch(url, {
    signal: AbortSignal.timeout(800),
    redirect: "error",
  });
  if (!r.ok) throw Error("Check failed: " + url);
  return r.json();
}

// Live ownership: LedFx must not stream to these devices, no other host may
// hold WLED realtime, and the user's WLED state must stay unchanged.
export function liveCheck(layout, source) {
  return async (active) => {
    const controllers = active.map((i) => layout.controllers[i]);
    const [ledfx, ...states] = await Promise.all([
      getJson(layout.ledfx + "/api/virtuals"),
      ...controllers.map((c) => getJson("http://" + c.address + "/json")),
    ]);
    const devices = new Set(controllers.map((c) => c.ledfx));
    for (const v of Object.values(ledfx.virtuals))
      if (v.streaming && v.segments.some((s) => devices.has(s[0])))
        throw Error("LedFx is streaming to the room");
    return JSON.stringify(
      states.map(({ state, info }, i) => {
        if (info.live && info.lip && info.lip !== source)
          throw Error(controllers[i].output + " has another realtime source");
        if (!state.on) throw Error(controllers[i].output + " is off");
        return [state.bri, state.ps, state.pl];
      }),
    );
  };
}

function body(req, limit = 2_000_000) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on("data", (c) => {
      size += c.length;
      if (size > limit) {
        reject(Error("Request too large"));
        req.destroy();
      } else chunks.push(c);
    });
    req.on("end", () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString() || "{}"));
      } catch {
        reject(Error("Invalid JSON"));
      }
    });
  });
}

export function serve({ layout, shows, room, spawn }) {
  const compiled = new Map();
  const bars = barsWired(layout);
  function lookup(timeline) {
    const found = findShow(shows, timeline);
    if (!found) return null;
    if (!compiled.has(found.id)) {
      // Baked shows hold every frame; keep three.
      if (compiled.size >= 3) compiled.delete(compiled.keys().next().value);
      const base = found.score.timeline ?? timeline;
      const show =
        typeof found.score.program === "string"
          ? bakeShow(found.score, base, layout.fps, spawn, bars)
          : compile(base, found.score, bars);
      show.title = found.score.title ?? show.title;
      compiled.set(found.id, show);
    }
    return { id: found.id, title: compiled.get(found.id).title };
  }
  const routes = {
    "GET /status": () => room.status,
    "POST /show": async (req) => {
      const { timeline } = await body(req);
      const found = timeline && lookup(timeline);
      return found ?? [404, { error: "No show for this timeline" }];
    },
    "POST /play": async (req) => {
      const { id, origin, brightness, outputs: enabled } = await body(req);
      const show = compiled.get(id);
      if (!show) return [404, { error: "Unknown show; call /show first" }];
      // Refuse until the frames run LEAD seconds past the playhead.
      if (show.ready && !show.ready(room.now() - origin + LEAD))
        return [409, { error: "Show still rendering" }];
      return room.play({ id, show, origin, brightness, enabled });
    },
    "POST /stop": async (req) => {
      const { reason } = await body(req);
      room.stop(typeof reason === "string" ? reason.slice(0, 80) : "stopped");
      return room.status;
    },
    "POST /test": async (req) => {
      const { outputs: enabled } = await body(req);
      const fixtures = compile(
        // Any valid timeline gives the fixture counts.
        shows.reminder.timeline,
        shows.reminder.score,
        4,
      ).fixtures;
      const show = { ...orderShow(fixtures), fixtures };
      return room.play({
        id: "test:" + Date.now(),
        show,
        origin: Date.now() / 1000,
        hold: show.duration + 1,
        enabled,
      });
    },
  };
  return createServer(async (req, res) => {
    const route = routes[req.method + " " + req.url.split("?")[0]];
    let code = 200,
      result;
    try {
      if (!route) [code, result] = [404, { error: "Not found" }];
      else {
        result = await route(req);
        if (Array.isArray(result)) [code, result] = result;
      }
    } catch (error) {
      [code, result] = [409, { error: error.message }];
    }
    res.writeHead(code, { "content-type": "application/json" });
    res.end(JSON.stringify(result));
  });
}

async function main() {
  const dir = new URL(".", import.meta.url);
  const read = async (path) => {
    const bytes = await readFile(path);
    return JSON.parse(String(path).endsWith(".gz") ? gunzipSync(bytes) : bytes);
  };
  const [layout, shows] = await Promise.all(
    ["room-outputs.json", "shows.json"].map((name) => read(new URL(name, dir))),
  );
  // Published programs: a file, or a directory of programs ConfigMaps
  // mounted at <dir>/1, <dir>/2, ... (PROGRAMS).
  const published = process.env.PROGRAMS ?? new URL("programs.json", dir);
  let programs = {};
  if (/\.(json|gz)$/.test(String(published))) programs = await read(published);
  else
    for (const part of (await readdir(published)).sort())
      Object.assign(programs, await read(join(published, part, "programs.json.gz")));
  // Published programs replace cue scores for the same recording.
  shows.libraryScores = { ...shows.libraryScores, ...programs };
  const socket = createSocket("udp4");
  const source = process.env.HOST_IP ?? "";
  const room = player(layout, {
    send: (i, data) =>
      socket.send(data, 4048, layout.controllers[i].address, () => {}),
    check: liveCheck(layout, source),
  });
  // Keep the playhead on wall time; a slow check never delays frames.
  setInterval(() => room.tick(), 1000 / layout.fps);
  setInterval(() => room.guard(), 250);
  const port = Number(process.env.PORT ?? 8081);
  serve({ layout, shows, room }).listen(port, () =>
    console.log("Room show player on port " + port),
  );
}

// ConfigMap files are symlinks; Node resolves its own module URL but not
// argv, so compare real paths.
export function isEntry(argv1, url = import.meta.url) {
  return Boolean(argv1) && url === pathToFileURL(realpathSync(argv1)).href;
}

if (isEntry(process.argv[1])) await main();
