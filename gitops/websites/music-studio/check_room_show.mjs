import assert from "node:assert/strict";
import { test } from "node:test";
import { once } from "node:events";
import { spawn } from "node:child_process";
import {
  copyFile,
  mkdir,
  mkdtemp,
  rm,
  symlink,
  writeFile,
} from "node:fs/promises";
import { tmpdir } from "node:os";
import { gzipSync } from "node:zlib";
import { join } from "node:path";
import {
  timelineId,
  findShow,
  mapper,
  packet,
  clock,
  orderShow,
  player,
  serve,
  isEntry,
  bakeShow,
  barsWired,
  LEAD,
} from "./room-show.mjs";
import { compile } from "./score.js";
import layout from "./room-layout.json" with { type: "json" };
import shows from "./shows.json" with { type: "json" };
import timeline from "./stateside.json" with { type: "json" };
import readings from "./stateside.ir.json" with { type: "json" };

// Arrivals is registered for the live Stateside analysis.
const arrivals = shows.libraryScores[timelineId(timeline)];
const show = compile(timeline, arrivals, 4);
const fixtures = show.fixtures;

test("library shows are keyed by the canonical timeline like Studio", () => {
  const id = timelineId({ ...timeline, path: "private", extra: 1 });
  assert.equal(id, timelineId(timeline));
  // MusicIR recorded the same analysis the live library returns.
  assert.equal(id, readings.timelineSha256);
  assert.ok(arrivals.title.startsWith("Stateside"));
  const library = { libraryScores: { [id]: arrivals } };
  assert.equal(findShow(library, timeline).score.title, arrivals.title);
  assert.equal(findShow(library, { ...timeline, duration: 1 }), null);
});

test("controllers receive their fixtures in wiring order, reversed where wired backwards", () => {
  const map = mapper(layout, fixtures);
  const total = fixtures.reduce((n, f) => n + f[1], 0);
  // Encode each score pixel's index in its red and green channels.
  const rgb = Uint8Array.from({ length: total * 3 }, (_, i) =>
    i % 3 === 0
      ? Math.floor(i / 3) % 256
      : i % 3 === 1
        ? Math.floor(i / 768)
        : 7,
  );
  const [windows, bars, dining, counter] = map(rgb, 1);
  const index = (data, p) => data[p * 3] + 256 * data[p * 3 + 1];
  // Window L is wired from its far end: controller pixel 0 is score pixel 50.
  assert.equal(index(windows, 0), 50);
  assert.equal(index(windows, 50), 0);
  assert.equal(index(windows, 51), 51);
  assert.equal(index(windows, 102), 102);
  assert.equal(bars.length, 241 * 3);
  assert.equal(index(bars, 0), 103);
  assert.equal(index(bars, 239), 342);
  assert.deepEqual([...bars.slice(240 * 3)], [0, 0, 0]);
  assert.equal(index(dining, 0), 343);
  assert.equal(index(counter, 178), 640);
  assert.equal(map(rgb, 0.5)[2][2], 4);
  assert.throws(
    () => mapper(layout, compile(timeline, arrivals, 8).fixtures),
    /each fixture once/,
  );
  const shifted = structuredClone(layout);
  shifted.controllers[2].fixtures[0].start = 1;
  assert.throws(() => mapper(shifted, fixtures), /does not fit/);
});

test("DDP packets carry RGB24 data to display one", () => {
  const data = Uint8Array.from([1, 2, 3, 4, 5, 6]);
  const p = packet(data);
  assert.deepEqual(
    [...p.subarray(0, 10)],
    [0x41, 0, 0x0b, 1, 0, 0, 0, 0, 0, 6],
  );
  assert.deepEqual([...p.subarray(10)], [...data]);
});

test("resyncs slew gently and seeks jump", () => {
  const c = clock();
  c.set(100);
  assert.equal(c.at(110), 10);
  c.set(100.1);
  assert.ok(Math.abs(c.at(110) - (10 - 0.004)) < 1e-9);
  for (let i = 0; i < 40; i++) c.at(110);
  assert.ok(Math.abs(c.origin - 100.1) < 1e-9);
  c.set(90);
  assert.equal(c.at(110), 20);
});

function harness(overrides = {}) {
  let t = 1000;
  const sent = [];
  let fingerprint = "a";
  let failure = null;
  const room = player(
    { ...layout, leaseSeconds: 3, scale: 1, advanceMs: 0 },
    {
      send: (i, data) => sent.push([i, data]),
      check: async () => {
        if (failure) throw Error(failure);
        return fingerprint;
      },
      now: () => t,
      ...overrides,
    },
  );
  return {
    room,
    sent,
    advance: (s) => (t += s),
    setFingerprint: (f) => (fingerprint = f),
    fail: (reason) => (failure = reason),
    get now() {
      return t;
    },
  };
}

test("play renders wall-clock song time to enabled controllers only", async () => {
  const h = harness();
  await h.room.play({
    id: "a",
    show,
    origin: h.now - 120,
    enabled: ["dining", "counter"],
  });
  assert.ok(h.room.tick());
  assert.deepEqual(
    h.sent.map(([i]) => i),
    [2, 3],
  );
  const expected = mapper({ ...layout }, fixtures)(show.frame(120).rgb, 1);
  assert.deepEqual([...h.sent[0][1].subarray(10)], [...expected[2]]);
  assert.equal(h.room.status.songTime, 120);
  // Before song time zero the controllers hold black.
  await h.room.play({ id: "b", show, origin: h.now + 5 });
  h.sent.length = 0;
  h.room.tick();
  assert.equal(h.sent.length, 4);
  assert.ok(h.sent.every(([, p]) => !p.subarray(10).some(Boolean)));
});

test("the lease, the song end and invalid requests stop or refuse output", async () => {
  const h = harness();
  await h.room.play({ id: "a", show, origin: h.now - 10 });
  h.advance(2);
  await h.room.play({ id: "a", show, origin: h.now - 12 });
  h.advance(2.5);
  assert.ok(h.room.tick());
  h.advance(1);
  assert.equal(h.room.tick(), false);
  assert.equal(h.room.status.reason, "lease expired");
  await h.room.play({ id: "a", show, origin: h.now - show.duration - 2 });
  assert.equal(h.room.tick(), false);
  assert.equal(h.room.status.reason, "show ended");
  // The unattended order test holds for its whole length without renewals.
  await h.room.play({ id: "t", show, origin: h.now, hold: 25 });
  h.advance(20);
  assert.ok(h.room.tick());
  h.advance(6);
  assert.equal(h.room.tick(), false);
  // A strip switched off mid-show stops receiving frames on the next renewal.
  await h.room.play({ id: "a", show, origin: h.now - 10 });
  await h.room.play({ id: "a", show, origin: h.now - 10, enabled: ["bars"] });
  h.sent.length = 0;
  h.room.tick();
  assert.deepEqual(
    h.sent.map(([i]) => i),
    [1],
  );
  for (const bad of [
    { origin: NaN },
    { brightness: 2 },
    { enabled: ["bedroom"] },
    { enabled: [] },
  ])
    await assert.rejects(h.room.play({ id: "c", show, origin: h.now, ...bad }));
});

test("ownership failures refuse playback and later changes stop it", async () => {
  const h = harness();
  h.fail("LedFx is streaming to the room");
  await assert.rejects(h.room.play({ id: "a", show, origin: h.now }), /LedFx/);
  h.fail(null);
  await h.room.play({ id: "a", show, origin: h.now });
  h.advance(1.1);
  h.setFingerprint("b");
  await h.room.guard();
  assert.equal(h.room.status.state, "idle");
  assert.equal(h.room.status.reason, "manual change");
  h.setFingerprint("a");
  await h.room.play({ id: "a", show, origin: h.now });
  h.advance(1.1);
  h.fail("counter is off");
  await h.room.guard();
  assert.equal(h.room.status.reason, "counter is off");
});

test("the order test lights one fixture at a time from its first score pixel", () => {
  const order = orderShow(fixtures);
  assert.equal(order.duration, 24);
  const lit = (t) => {
    const { rgb } = order.frame(t);
    const on = [];
    for (let p = 0; p < rgb.length / 3; p++)
      if (rgb[p * 3] || rgb[p * 3 + 1] || rgb[p * 3 + 2]) on.push(p);
    return on;
  };
  const early = lit(3.3),
    late = lit(5.7);
  // The head leaves the fixture's first score pixel and travels forward.
  assert.ok(early.every((p) => p >= 51 && p < 103));
  assert.equal(Math.min(...early), 51);
  assert.ok(Math.max(...late) > Math.max(...early) + 30);
  assert.ok(late.every((p) => p >= 51 && p < 103));
  assert.ok(lit(22).every((p) => p >= 462));
});

test("the player starts when launched through ConfigMap-style symlinks", async () => {
  // Kubernetes mounts each key as a symlink into ..data; a path comparison
  // that ignores symlinks exits at once without serving (the first rollout).
  const dir = await mkdtemp(join(tmpdir(), "room-show-"));
  const data = join(dir, "..data");
  await mkdir(data);
  const files = [
    "room-show.mjs",
    "room-bake.mjs",
    "score.js",
    "installation.js",
    "fx-show.js",
    "fx-lang.js",
    "fx-lib.js",
    "shows.json",
  ];
  for (const name of files)
    await copyFile(new URL(name, import.meta.url), join(data, name));
  const outputs = structuredClone(layout);
  for (const c of outputs.controllers) c.address = "127.0.0.1";
  await writeFile(join(data, "room-outputs.json"), JSON.stringify(outputs));
  // Published programs arrive gzipped from several ConfigMaps, mounted at
  // <PROGRAMS>/1, <PROGRAMS>/2, ...
  const programs = join(dir, "programs");
  for (const part of ["1", "2"]) {
    await mkdir(join(programs, part), { recursive: true });
    await writeFile(join(programs, part, "programs.json.gz"), gzipSync("{}"));
  }
  for (const name of [...files, "room-outputs.json"])
    await symlink(join("..data", name), join(dir, name));
  const child = spawn(process.execPath, [join(dir, "room-show.mjs")], {
    env: { ...process.env, PORT: "0", PROGRAMS: programs },
  });
  try {
    const [line] = await Promise.race([
      once(child.stdout, "data"),
      once(child, "exit").then(() => {
        throw Error("Player exited without serving");
      }),
    ]);
    assert.match(String(line), /Room show player on port/);
  } finally {
    child.kill();
    await rm(dir, { recursive: true });
  }
  assert.equal(isEntry(undefined), false);
});

test("the HTTP API looks up, plays, reports and stops a show", async () => {
  const h = harness();
  const id = timelineId(timeline);
  const library = { ...shows, libraryScores: { [id]: arrivals } };
  const server = serve({ layout, shows: library, room: h.room });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const url = "http://127.0.0.1:" + server.address().port;
  const call = async (path, payload) => {
    const r = await fetch(url + path, {
      method: payload ? "POST" : "GET",
      body: payload && JSON.stringify(payload),
    });
    return [r.status, await r.json()];
  };
  try {
    assert.equal(
      (await call("/show", { timeline: { ...timeline, duration: 1 } }))[0],
      404,
    );
    const [code, found] = await call("/show", { timeline });
    assert.equal(code, 200);
    assert.equal(found.id, id);
    assert.equal(found.title, arrivals.title);
    assert.equal((await call("/play", { id: "missing", origin: 1 }))[0], 404);
    const [, playing] = await call("/play", {
      id,
      origin: h.now - 30,
      brightness: 0.5,
    });
    assert.equal(playing.state, "playing");
    h.room.tick();
    assert.equal((await call("/status"))[1].songTime, 30);
    assert.equal(
      (await call("/stop", { reason: "track changed" }))[1].reason,
      "track changed",
    );
    assert.equal((await call("/play", { id, origin: NaN }))[0], 409);
    const [, test] = await call("/test", { outputs: ["bars"] });
    assert.equal(test.title, "Room order test");
  } finally {
    server.close();
  }
});

test("program shows bake on a thread and play once frames lead the playhead", async () => {
  const h = harness();
  const id = timelineId(timeline);
  const score = {
    title: "Program",
    program: 'clip(0, END, hex("#ff4000") * bell((u - fract(cb / 4)) * 6), { on: "bars" });',
  };
  const library = { ...shows, libraryScores: { [id]: score } };
  const server = serve({ layout, shows: library, room: h.room });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const url = "http://127.0.0.1:" + server.address().port;
  const call = async (path, payload) => {
    const r = await fetch(url + path, { method: "POST", body: JSON.stringify(payload) });
    return [r.status, await r.json()];
  };
  try {
    const started = Date.now();
    const [code, found] = await call("/show", { timeline });
    assert.equal(code, 200);
    assert.equal(found.title, "Program");
    assert.ok(Date.now() - started < 800, "the lookup answers within Home Assistant's timeout");
    let status, body;
    for (let attempt = 0; attempt < 100; attempt++) {
      [status, body] = await call("/play", { id, origin: h.now - 60 });
      if (status === 200) break;
      assert.equal(body.error, "Show still rendering");
      await new Promise((r) => setTimeout(r, 100));
    }
    assert.equal(status, 200);
    h.room.tick();
    assert.ok(h.sent.some(([, data]) => data.subarray(10).some(Boolean)), "the bars light");
  } finally {
    server.close();
  }
});

test("a failed bake refuses playback with the reason", async () => {
  const { EventEmitter } = await import("node:events");
  const thread = new EventEmitter();
  const show = bakeShow({ program: "clip(0, END, WHITE);" }, timeline, 40, () => thread);
  assert.equal(show.ready(0), false);
  thread.emit("message", { done: 400 });
  assert.equal(show.ready(5), true);
  assert.equal(show.ready(5 + LEAD * 10), false);
  thread.emit("message", { error: "boom" });
  assert.throws(() => show.ready(0), /Show failed to render: boom/);
  assert.throws(() => bakeShow({ program: "clip(0, END, nope);" }, timeline, 40, () => thread), /unknown name 'nope'/);
});

test("the player renders the bars that are wired, all eight once assembled", () => {
  assert.equal(barsWired(layout), 4);
  const eight = structuredClone(layout);
  const bars = eight.controllers.find((c) => c.output === "bars");
  bars.pixels = 481;
  bars.fixtures = Array.from({ length: 8 }, (_, i) => ({ fixture: 2 + i, start: i * 60, reverse: false }));
  for (const c of eight.controllers)
    for (const f of c.fixtures) if (c.output !== "bars" && f.fixture >= 6) f.fixture += 4;
  assert.equal(barsWired(eight), 8);
  // The eight-bar score covers every wired fixture once.
  const show = compile(timeline, arrivals, 8);
  const frames = mapper(eight, show.fixtures)(show.frame(60).rgb, 1);
  assert.equal(frames[1].length, 481 * 3);
});

test("another copy of a published recording plays the show on its analysis", async () => {
  const { EventEmitter } = await import("node:events");
  const copy = { ...timeline, beats: timeline.beats.map((b) => b + 0.01) };
  const primary = timelineId(timeline);
  const library = {
    ...shows,
    libraryScores: {
      [primary]: { title: "Program", program: "clip(0, END, WHITE * 0.2);", timeline },
      [timelineId(copy)]: { alias: primary },
    },
  };
  const baked = [];
  const spawn = (data) => {
    baked.push(data.timeline);
    return new EventEmitter();
  };
  const server = serve({ layout, shows: library, room: harness().room, spawn });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  try {
    const r = await fetch("http://127.0.0.1:" + server.address().port + "/show", {
      method: "POST",
      body: JSON.stringify({ timeline: copy }),
    });
    assert.equal(r.status, 200);
    assert.equal((await r.json()).title, "Program");
    assert.deepEqual(baked[0].beats, timeline.beats);
  } finally {
    server.close();
  }
});
