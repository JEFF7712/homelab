import { test } from "node:test";
import assert from "node:assert/strict";
import { once } from "node:events";
import { createSocket } from "node:dgram";
import {
  calibrationShow,
  bind,
  fromBundle,
  checkOwner,
  diningShow,
  transport,
} from "./player.mjs";
import {
  compile,
  roomFrame,
} from "../../gitops/websites/music-studio/score.js";
import shows from "../../gitops/websites/music-studio/shows.json" with { type: "json" };
import stateside from "../../gitops/websites/music-studio/stateside.json" with { type: "json" };

test("DDP loopback sends exactly the dining range in controller order", async (t) => {
  const sink = createSocket("udp4"),
    source = createSocket("udp4");
  t.after(() => {
    sink.close();
    source.close();
  });
  sink.bind(0, "127.0.0.1");
  await once(sink, "listening");
  for (const [id, timeline] of Object.entries({
    stateside,
    reminder: shows.reminder.timeline,
  })) {
    for (const version of ["grid", "context"]) {
      const output = diningShow(id, version),
        reference = compile(timeline, shows.pairs[id][version], 4);
      for (const pos of [0, 32.01, 119.52, timeline.duration - 0.04]) {
        const pending = once(sink, "message", {
          signal: AbortSignal.timeout(1500),
        });
        source.send(output.packet(pos), sink.address().port, "127.0.0.1");
        const [packet] = await pending;
        assert.deepEqual(
          [...packet.subarray(0, 10)],
          [65, 0, 11, 1, 0, 0, 0, 0, 1, 101],
        );
        const expected = roomFrame(reference.frame(pos).rgb, 4).slice(
          3 * 103,
          3 * (103 + 119),
        );
        assert.deepEqual(
          [...packet.subarray(10)],
          Array.from(expected, (v) => Math.round(v / 4)),
        );
      }
      for (const pos of [NaN, -1, timeline.duration])
        assert.throws(() => output.packet(pos));
    }
  }
});

const strip = "dining-room-strip",
  ip = "192.0.2.1";
const idle = {
  state: {
    on: true,
    bri: 120,
    lor: 0,
    seg: [{ start: 0, stop: 119, on: true, rev: false }],
  },
  info: { name: "Dining Room Strip", leds: { count: 119 }, live: false },
};
const virtuals = {
  [strip]: {
    segments: [[strip, 0, 118, false]],
    active: false,
    streaming: false,
  },
};
test("handoff requires an idle controller and yields to overrides and other senders", () => {
  const owner = checkOwner(idle, virtuals, ip);
  const live = {
    ...idle,
    info: { ...idle.info, live: true, lip: ip, lm: "DDP" },
  };
  assert.equal(checkOwner(live, virtuals, ip, owner), owner);
  assert.throws(() => checkOwner(live, virtuals, ip));
  assert.throws(() => checkOwner(live, virtuals, "192.0.2.2", owner));
  assert.throws(() => checkOwner(idle, virtuals, ip, owner));
  for (const change of [
    { active: true },
    { streaming: true },
    { segments: [[strip, 0, 118, true]] },
  ]) {
    assert.throws(() =>
      checkOwner(
        live,
        { [strip]: { ...virtuals[strip], ...change } },
        ip,
        owner,
      ),
    );
  }
  for (const change of [{ on: false }, { bri: 125 }, { lor: 1 }, { ps: 4 }]) {
    assert.throws(() =>
      checkOwner(
        { ...live, state: { ...live.state, ...change } },
        virtuals,
        ip,
        owner,
      ),
    );
  }
});

test("seek skips backlog, stalled clocks and paused sessions emit nothing", async () => {
  let now = 0;
  const sent = [];
  const p = transport(
    { packet: (t) => t },
    async () => "mine",
    (t) => sent.push(t),
    () => now,
  );
  await p.command("arm");
  for (const t of [1, 1, 120, 2]) {
    now += 40;
    await p.command("frame", t);
  }
  assert.deepEqual(sent, [1, 120, 2]);
  now += 1001;
  await assert.rejects(p.command("frame", 3));
  await p.command("arm");
  await p.command("stop");
  await assert.rejects(p.command("frame", 4));
  assert.deepEqual(sent, [1, 120, 2]);
});

test("disconnect and cancellation during controller reads cannot restart output", async () => {
  for (const cancel of [true, false]) {
    let now = 0;
    const pending = Promise.withResolvers();
    const p = transport(
      { packet: (t) => t },
      (prev) => (prev ? pending.promise : "mine"),
      () => assert.fail("unexpected output"),
      () => now,
    );
    await p.command("arm");
    now = 601;
    const result = p.command("frame", 1);
    if (cancel) {
      p.stop();
      pending.resolve("mine");
    } else pending.reject(Error("unreachable"));
    await assert.rejects(result);
    await assert.rejects(p.command("frame", 2));
  }
});

test(
  "default CLI is loopback only and refuses foreign, stale and disarmed requests",
  { timeout: 5000 },
  async (t) => {
    const { spawn } = await import("node:child_process");
    const { fileURLToPath } = await import("node:url");
    const { createInterface } = await import("node:readline");
    const child = spawn(process.execPath, [
      fileURLToPath(new URL("./player.mjs", import.meta.url)),
      "stateside",
      "context",
    ]);
    t.after(() => child.kill());
    const lines = createInterface({ input: child.stdout })[
      Symbol.asyncIterator
    ]();
    const first = (await lines.next()).value;
    assert.match(first, /^Loopback only http:\/\/127\.0\.0\.1:/);
    const url = new URL(first.split(" ").at(-1));
    const html = await (await fetch(url)).text();
    assert.match(html, /Simulation · loopback only/);
    assert.ok(!html.includes("__SECONDS__"));
    const post = (action, headers = {}) =>
      fetch(url, {
        method: "POST",
        headers: {
          origin: url.origin,
          "x-session": "test",
          "x-position": "15",
          "x-time": String(Date.now()),
          "x-playhead": action,
          ...headers,
        },
      });
    assert.equal(
      (await post("arm", { origin: "https://example.org" })).status,
      403,
    );
    assert.equal((await post("frame")).status, 409);
    assert.equal((await post("arm")).status, 200);
    assert.equal((await post("frame", { "x-session": "other" })).status, 409);
    assert.equal((await post("frame", { "x-time": "0" })).status, 409);
    assert.equal((await post("frame")).status, 409);
    assert.equal((await post("arm")).status, 200);
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.equal(await (await post("frame")).text(), "Sent");
    assert.equal((await lines.next()).value, "Loopback frames received 1");
    assert.equal((await post("stop")).status, 200);
    assert.equal((await post("frame")).status, 409);
  },
);

test("isolated late samples drop without bypassing ownership checks or extending the idle deadline", async () => {
  let now = 0,
    checks = 0;
  const sent = [];
  const p = transport(
    { duration: 4, packet: (t) => t },
    async () => ++checks,
    (t) => sent.push(t),
    () => now,
  );
  await p.command("arm");
  await p.command("frame", 0);
  now = 630;
  assert.equal(await p.command("frame", 0.4, 230), "Skipped");
  now = 670;
  assert.equal(await p.command("frame", 0.67), "Checked");
  assert.equal(checks, 2);
  now = 710;
  await p.command("frame", 0.71);
  assert.deepEqual(sent, [0, 0.71]);
  now = 1590;
  await p.command("frame", 1.3, 290);
  now = 1720;
  await assert.rejects(p.command("frame", 1.72), /idle/);
  await assert.rejects(p.command("arm", 0, 175), /Stale/);
  await p.command("arm");
  await assert.rejects(p.command("frame", 2, 1000), /Stale/);
  await assert.rejects(p.command("frame", 2), /idle/);
});

test("three audible markers align with the first, middle and final LED", async () => {
  const { recording } = await import("./calibration.mjs");
  const wav = recording(),
    show = calibrationShow(),
    rate = wav.readUInt32LE(24);
  assert.equal(wav.toString("ascii", 0, 4), "RIFF");
  assert.equal(wav.length, 44 + 2 * rate * show.duration);
  for (const [t, i] of [
    [2, 0],
    [8, 59],
    [14, 118],
  ]) {
    const byte = 44 + 2 * t * rate;
    assert.equal(wav.readInt16LE(byte - 2), 0);
    assert.ok(wav.readInt16LE(byte + 2) > 0);
    assert.equal(show.packet(t)[10 + i * 3], 64);
    assert.ok(show.packet(t - 0.001)[10 + i * 3] < 64);
  }
  assert.ok(
    show
      .packet(15)
      .subarray(10)
      .every((b) => b === 0),
  );
});

test("signed advance moves the light sample only and pads both ends", async () => {
  let now = 0;
  const show = calibrationShow(),
    frames = [];
  const p = transport(
    show,
    async () => "owner",
    (packet) => frames.push(packet),
    () => now,
  );
  await p.command("arm");
  for (const [time, advance] of [
    [0, -80],
    [1.92, 80],
    [2.08, -80],
    [15.99, 80],
  ]) {
    now += 40;
    await p.command("frame", time, 0, advance);
  }
  assert.deepEqual(frames, [
    show.packet(0),
    show.packet(2),
    show.packet(2),
    show.packet(0),
  ]);
  now += 40;
  await assert.rejects(p.command("frame", 1, 0, 501), /advance/);
});

test("bind an imported director bundle once without copying file names or overwriting an existing file", async (t) => {
  const { mkdtemp, writeFile, readFile, rm } = await import("node:fs/promises");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const dir = await mkdtemp(join(tmpdir(), "dining-bind-"));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const src = join(dir, "show.json"),
    audio = join(dir, "private.wav"),
    dest = join(dir, "bound.json");
  const bundle = { timeline: stateside, score: shows.pairs.stateside.context };
  await writeFile(src, JSON.stringify(bundle));
  await writeFile(audio, "abc");
  await bind(src, audio, dest);
  const data = JSON.parse(await readFile(dest, "utf8"));
  assert.deepEqual(data, {
    ...bundle,
    audioSha256:
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
  });
  assert.deepEqual(
    fromBundle(data).packet(32.01),
    diningShow("stateside", "context").packet(32.01),
  );
  await assert.rejects(bind(src, audio, dest), { code: "EEXIST" });
  await writeFile(audio, "abd");
  await assert.rejects(bind(dest, audio, join(dir, "other.json")), /mismatch/);
  assert.throws(() => fromBundle({ ...bundle, audioSha256: "bad" }), /SHA-256/);
  assert.throws(
    () => fromBundle({ ...bundle, score: { ...bundle.score, cues: [] } }),
    /cue/,
  );
  const { execFileSync } = await import("node:child_process");
  const { fileURLToPath } = await import("node:url");
  const entry = fileURLToPath(new URL("./player.mjs", import.meta.url));
  assert.throws(
    () =>
      execFileSync(process.execPath, [entry, "show", src, "--dining"], {
        stdio: "pipe",
        timeout: 2000,
      }),
    /Bind the imported show/,
  );
});
