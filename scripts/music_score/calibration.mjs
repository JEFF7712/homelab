// Both the audio samples and the spatial markers use this same time base.
const rate = 16000;
export const duration = 16;
export const markers = [2, 8, 14];

export function recording() {
  const length = rate * duration * 2;
  const wav = Buffer.alloc(44 + length);
  wav.write("RIFF");
  wav.writeUInt32LE(36 + length, 4);
  wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(rate, 24);
  wav.writeUInt32LE(rate * 2, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write("data", 36);
  wav.writeUInt32LE(length, 40);
  for (const start of markers) {
    for (let i = 0; i < rate / 8; i++) {
      const t = i / rate;
      const tone = Math.sin(2 * Math.PI * 880 * t) * Math.exp(-48 * t);
      wav.writeInt16LE(Math.round(5200 * tone), 44 + 2 * (start * rate + i));
    }
  }
  return wav;
}

export function sweep(t, pixels) {
  const rgb = new Uint8Array(pixels * 3);
  const last = markers.at(-1);
  if (t < markers[0] || t >= last + 0.5) return rgb;
  const center =
    Math.min(1, (t - markers[0]) / (last - markers[0])) * (pixels - 1);
  const accent = markers.some((start) => t >= start && t < start + 0.25);
  for (let i = 0; i < pixels; i++) {
    const distance = Math.abs(i - center);
    if (accent && distance <= 6) rgb.set([255, 175, 56], 3 * i);
    else if (distance <= 4) rgb.set([20, 140, 170], 3 * i);
  }
  return rgb;
}
