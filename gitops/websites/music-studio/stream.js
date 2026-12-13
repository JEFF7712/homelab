// Keep LedFx sampling at 60 Hz even when the GPU is busy with a frame.
let samples,
  bpm = 120,
  duration = 32,
  origin = 0,
  tick = 0,
  playing = false,
  meter = 0;
const blocks = new Map();
const socket = new WebSocket(
  new URL("/frames", location.href).href.replace(/^http/, "ws"),
);
socket.binaryType = "arraybuffer";
socket.onmessage = ({ data }) => {
  if (typeof data === "string") postMessage(JSON.parse(data));
  else postMessage({ frame: data, meter }, [data]);
};
socket.onclose = () => postMessage({ disconnected: true });
self.onmessage = ({ data }) => {
  if ("samples" in data) {
    samples = data.samples;
    blocks.clear();
  }
  if (data.block) {
    blocks.set(data.second, data.block);
    for (const second of blocks.keys())
      if (second < data.second - 16) blocks.delete(second);
  }
  if (data.config) {
    bpm = data.config.bpm;
    socket.send(JSON.stringify(data.config));
  }
  if ("position" in data) {
    const delta = data.position - (performance.now() - origin) / 1000;
    if (data.reset || Math.abs(delta) > 0.05 || playing !== data.playing) {
      origin = performance.now() - 1000 * data.position;
      tick = Math.max(0, Math.floor(data.position * 60));
    }
    playing = data.playing;
    duration = data.duration;
    if (!playing && data.preview) send(tick);
  }
};
function send(at) {
  const packet = new ArrayBuffer(1004);
  new DataView(packet).setUint32(0, at, true);
  const pcm = new Int16Array(packet, 4);
  let sum = 0;
  for (let i = 0; i < 500; i++) {
    const index = at * 500 + i;
    let v;
    if (samples === "stream")
      v = blocks.get(Math.floor(at / 60))?.[index % 30000] || 0;
    else if (samples) v = samples[index] || 0;
    else {
      const t = index / 30000,
        b = (t * bpm) / 60;
      v =
        0.75 * Math.sin(t * 2 * Math.PI * 62) * Math.exp(-8 * (b % 1)) +
        0.19 * Math.sin(t * 2 * Math.PI * (Math.floor(b / 4) % 2 ? 440 : 330)) +
        0.1 * Math.sin(t * 2 * Math.PI * 3300) * Math.exp(-13 * ((b * 2) % 1));
    }
    pcm[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
    sum += v * v;
  }
  meter = Math.min(1, Math.sqrt(sum / 500) * 3);
  socket.send(packet);
}

setInterval(() => {
  if (!playing || socket.readyState !== 1) return;
  const now = Math.floor((performance.now() - origin) * 0.06);
  if (tick < now - 12) tick = now;
  while (
    tick < Math.min(now + 14, Math.ceil(duration * 60)) &&
    socket.bufferedAmount < 32000
  )
    send(tick++);
}, 10);
