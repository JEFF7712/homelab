// WLED transforms the incoming controller bytes before light scatters in the
// diffuser. One channel per physical LED, with no mixing across rail ends.
const gamma = Float32Array.from({ length: 256 }, (_, i) => (i / 255) ** 2.8);
const kernel = [0.39, 0.237, 0.068];

export function emitted(frame, linear, spread, strips) {
  let current = 0;
  for (let i = 0; i < linear.length; i++) {
    linear[i] = gamma[frame[i]];
    if (i < 103 * 3) current += (linear[i] * 55) / 3;
  }
  const limit = Math.min(1, 4000 / Math.max(1, current));
  for (let i = 0; i < 103 * 3; i++) linear[i] *= limit;
  for (const { n, offset } of strips) {
    for (let i = 0; i < n; i++) {
      const base = 3 * (offset + i);
      for (let channel = 0; channel < 3; channel++) {
        const j = base + channel;
        let sum = kernel[0] * linear[j];
        for (let step = 1; step < kernel.length; step++) {
          // Reflect at each end cap so energy is conserved at the edges.
          const left = i >= step ? i - step : step - i - 1;
          const right = i + step < n ? i + step : 2 * n - 1 - i - step;
          sum +=
            kernel[step] *
            (linear[3 * (offset + left) + channel] +
              linear[3 * (offset + right) + channel]);
        }
        spread[j] = sum;
      }
    }
  }
}
