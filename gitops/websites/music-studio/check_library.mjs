import assert from "node:assert/strict";
import { test } from "node:test";
import { audioBlocks, decodeBlock, rehearsalAudio } from "./library.js";

test("unaligned network chunks reassemble stereo and preserve the final partial second", async (t) => {
  const pcm = new Int16Array(96004);
  pcm[0] = 16384;
  pcm[1] = -8192;
  pcm[96000] = 32767;
  const bytes = new Uint8Array(pcm.buffer);
  t.mock.method(
    globalThis,
    "fetch",
    async () =>
      new Response(
        new ReadableStream({
          start(c) {
            c.enqueue(bytes.slice(0, 1));
            c.enqueue(bytes.slice(1, 192003));
            c.enqueue(bytes.slice(192003));
            c.close();
          },
        }),
        { headers: { "content-type": "application/octet-stream" } },
      ),
  );
  const blocks = [];
  for await (const chunk of audioBlocks("id", 0)) blocks.push(chunk.slice());
  assert.equal(blocks.length, 2);
  assert.equal(blocks[1][0], 32767);
  const ctx = {
    createBuffer(n, len, rate) {
      assert.equal(rate, 48000);
      const channels = Array.from({ length: n }, () => new Float32Array(len));
      return { getChannelData: (i) => channels[i] };
    },
  };
  const { audio, mono } = decodeBlock(ctx, blocks[0]);
  assert.equal(audio.getChannelData(0)[0], 0.5);
  assert.equal(audio.getChannelData(1)[0], -0.25);
  assert.equal(mono.length, 30000);
  assert.equal(mono[0], 0.125);
});

test("rehearsal selects the matching edit and preserves PCM across blocks", async (t) => {
  const track = {
    kind: "track",
    name: "Track",
    artist: "Artist",
    duration: 1,
    id: "correct",
  };
  const samples = new Int16Array(144000);
  samples[0] = 1000;
  samples[96000] = -1234;
  const controller = new AbortController();
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    assert.equal(url, "/library");
    assert.equal(opts.signal, controller.signal);
    const data = JSON.parse(opts.body);
    if (data.action === "browse")
      return Response.json({
        items: [
          { ...track, id: "other", artist: "Someone" },
          { ...track, id: "other", name: "Track remix" },
          { ...track, id: "other", duration: 3 },
          track,
        ],
      });
    assert.deepEqual(data, { action: "audio", id: "correct", at: 0 });
    return new Response(samples, {
      headers: { "content-type": "application/octet-stream" },
    });
  });
  const file = await rehearsalAudio("Track", "Artist", 1.5, controller.signal);
  const data = await file.arrayBuffer();
  const view = new DataView(data);
  assert.equal(file.type, "audio/wav");
  assert.equal(view.getUint32(24, true), 48000);
  assert.equal(view.getUint32(40, true), samples.byteLength);
  assert.deepEqual(new Int16Array(data, 44), samples);
});

test("rehearsal rejects missing, truncated and overlong recordings", async (t) => {
  const items = [];
  let seconds = 1;
  t.mock.method(globalThis, "fetch", async (_, opts) =>
    JSON.parse(opts.body).action === "browse"
      ? Response.json({ items })
      : new Response(new Uint8Array(seconds * 192000), {
          headers: { "content-type": "application/octet-stream" },
        }),
  );
  const load = () => rehearsalAudio("X", "Y", 2);
  await assert.rejects(load(), /No matching/);
  items.push({ kind: "track", name: "X", artist: "Y", duration: 2, id: "a" });
  await assert.rejects(load(), /ended early/);
  seconds = 3;
  await assert.rejects(load(), /too long/);
});
