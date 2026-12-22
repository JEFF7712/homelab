// Reads the packed room: a stored zip of WebP layers and one geometry file.
// bake/pack.py and bake/atlas.py write these formats.
export function unzip(buffer) {
  const view = new DataView(buffer);
  let end = buffer.byteLength - 22;
  while (end >= 0 && view.getUint32(end, true) !== 0x06054b50) end--;
  if (end < 0) throw new Error("The room pack is damaged");
  const files = new Map();
  let at = view.getUint32(end + 16, true);
  for (let n = view.getUint16(end + 10, true); n > 0; n--) {
    const size = view.getUint32(at + 24, true),
      name = view.getUint16(at + 28, true),
      skip = view.getUint16(at + 30, true) + view.getUint16(at + 32, true),
      local = view.getUint32(at + 42, true);
    if (view.getUint16(at + 10, true) !== 0)
      throw new Error("The room pack must be stored, not compressed");
    const start =
      local +
      30 +
      view.getUint16(local + 26, true) +
      view.getUint16(local + 28, true);
    files.set(
      new TextDecoder().decode(new Uint8Array(buffer, at + 46, name)),
      new Uint8Array(buffer, start, size),
    );
    at += 46 + name + skip;
  }
  return files;
}

export async function inflate(bytes) {
  const stream = new Blob([bytes])
    .stream()
    .pipeThrough(new DecompressionStream("gzip"));
  return new Response(stream).arrayBuffer();
}

// Undo the byte planes, zigzag and running differences of one table.
function columns(bytes, at, rows, count) {
  const n = rows * count,
    out = Array.from({ length: count }, () => new Int32Array(rows));
  for (let c = 0; c < count; c++) {
    let value = 0;
    for (let i = 0; i < rows; i++) {
      const p = at + c * rows + i;
      const z = bytes[p] | (bytes[p + n] << 8) | (bytes[p + 2 * n] << 16);
      value += (z >>> 1) ^ -(z & 1);
      out[c][i] = value;
    }
  }
  return out;
}

export function readMesh(buffer) {
  const size = new DataView(buffer).getUint32(0, true);
  const header = JSON.parse(
    new TextDecoder().decode(new Uint8Array(buffer, 4, size)),
  );
  const bytes = new Uint8Array(buffer);
  let at = 4 + size;
  const groups = header.groups.map(({ finish, vertices, indices }) => {
    const t = columns(bytes, at, vertices, 9);
    at += vertices * 9 * 3;
    const [index] = columns(bytes, at, indices, 1);
    at += indices * 3;
    const position = new Float32Array(vertices * 3),
      normal = new Float32Array(vertices * 3),
      uv = new Float32Array(vertices * 2),
      light = new Float32Array(vertices * 2);
    for (let i = 0; i < vertices; i++) {
      for (let k = 0; k < 3; k++)
        position[3 * i + k] =
          header.origin[k] + (t[k][i] / 32767) * header.span;
      let x = t[3][i] / 255,
        y = t[4][i] / 255;
      const z = 1 - Math.abs(x) - Math.abs(y);
      if (z < 0)
        [x, y] = [
          (1 - Math.abs(y)) * (x >= 0 ? 1 : -1),
          (1 - Math.abs(x)) * (y >= 0 ? 1 : -1),
        ];
      const length = Math.hypot(x, y, z);
      normal.set([x / length, y / length, z / length], 3 * i);
      uv.set([t[5][i] / 4096, t[6][i] / 4096], 2 * i);
      light.set([t[7][i] / 8191, t[8][i] / 8191], 2 * i);
    }
    return {
      finish,
      position,
      normal,
      uv,
      light,
      index: new Uint32Array(index),
    };
  });
  if (at !== buffer.byteLength) throw new Error("The room mesh is damaged");
  return { ...header, groups };
}

const bitmap = (bytes) =>
  createImageBitmap(new Blob([bytes], { type: "image/webp" }), {
    premultiplyAlpha: "none",
    colorSpaceConversion: "none",
  });
export async function pixels(bytes) {
  const image = await bitmap(bytes);
  const canvas = document.createElement("canvas");
  canvas.width = image.width;
  canvas.height = image.height;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  context.drawImage(image, 0, 0);
  image.close();
  return context.getImageData(0, 0, canvas.width, canvas.height);
}
