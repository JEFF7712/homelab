// First-order directional irradiance. Grid in metres matches bounce.py.
// Plane 0 stores total energy, planes 1–3 the incoming directional moments.
export const width = 15,
  height = 5,
  depth = 10;
const count = width * height * depth;
export function mixer(bytes, strips) {
  const baked = new Uint8Array(bytes);
  const names = [
    "left",
    "right",
    "dining",
    "counter",
    ...Array.from({ length: 8 }, (_, i) => "bar" + i),
  ];
  if (
    baked.length !== count * 6 * names.length ||
    strips.length !== names.length ||
    names.some((id, i) => strips[i].id !== id)
  )
    throw new Error("Lighting probes do not match the room layout");
  const sums = new Float32Array(count * 4 * 3);
  const pixels = new Uint8Array(count * 4 * 4);
  function update(rgb) {
    sums.fill(0);
    for (let rail = 0; rail < strips.length; rail++) {
      const { core, n, offset } = strips[rail];
      if (!core.visible) continue;
      for (let c = 0; c < 3; c++) {
        let power = 0;
        for (let j = 0; j < n; j++) power += rgb[(offset + j) * 3 + c];
        if (!power) continue;
        const scale = power / (n * 255 * 255);
        for (let p = 0, k = rail * count * 6; p < count; p++, k += 6) {
          const energy = scale * baked[k + c] * baked[k + c];
          const i = p * 3 + c;
          sums[i] += energy;
          for (let axis = 0; axis < 3; axis++)
            sums[i + (axis + 1) * count * 3] +=
              energy * (baked[k + 3 + axis] / 127.5 - 1);
        }
      }
    }
    for (let p = 0; p < count; p++)
      for (let c = 0; c < 3; c++) {
        const i = p * 3 + c;
        const total = sums[i];
        pixels[p * 4 + c] = Math.min(255, Math.round(180 * Math.sqrt(total)));
        for (let axis = 1; axis < 4; axis++) {
          const ratio = total ? sums[i + axis * count * 3] / total : 0;
          pixels[(p + axis * count) * 4 + c] = Math.round(127.5 * (1 + ratio));
        }
      }
  }
  return { pixels, update };
}
