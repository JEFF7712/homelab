import assert from "node:assert/strict";
import { test } from "node:test";
import { audioBlocks, decodeBlock } from "./library.js";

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
