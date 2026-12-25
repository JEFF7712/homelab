// Walls, floor and ceiling from the private room scan. The browser and the
// light bake (bake/shell.mjs) run this same code, so the lightmap charts agree
// without publishing the scan.
const CEILING = 2.51;
const dot = (p, q) => p[0] * q[0] + p[1] * q[1] + p[2] * q[2];

// Triangles of one scan part grouped into flat, axis-facing charts.
function charts(name, vertices, indices) {
  const groups = new Map();
  for (let i = 0; i < indices.length; i += 3) {
    const [a, b, c] = [0, 1, 2].map((k) => vertices[indices[i + k]]);
    const u = b.map((t, k) => t - a[k]),
      v = c.map((t, k) => t - a[k]);
    const n = [
      u[1] * v[2] - u[2] * v[1],
      u[2] * v[0] - u[0] * v[2],
      u[0] * v[1] - u[1] * v[0],
    ];
    const area = Math.hypot(...n);
    if (area < 1e-7) continue;
    const normal = n.map((t) => t / area);
    const flat = Math.abs(normal[1]) > 0.7;
    // Horizontal and vertical tangents. A few walls stand at 45 degrees.
    const across = flat ? [1, 0, 0] : [normal[2], 0, -normal[0]],
      up = flat ? [0, 0, 1] : [0, 1, 0];
    const key = [...normal, dot(normal, a)].map((t) => t.toFixed(2) * 1);
    if (!groups.has(key.join()))
      groups.set(key.join(), {
        name,
        across,
        up,
        points: [],
        normals: [],
      });
    const g = groups.get(key.join());
    for (const p of [a, b, c]) {
      g.points.push(p);
      g.normals.push(normal);
    }
  }
  return [...groups.values()];
}

function measure(chart) {
  chart.flat = chart.points.map((p) => [
    dot(p, chart.across),
    dot(p, chart.up),
  ]);
  const range = (k) => {
    const t = chart.flat.map((p) => p[k]);
    return [Math.min(...t), Math.max(...t)];
  };
  [chart.a0, chart.a1] = range(0);
  [chart.b0, chart.b1] = range(1);
}

// Rooms are inside the scan's outer faces. Everything facing away gets a
// token patch of the atlas.
function hidden({ points, normals }) {
  const n = normals[0];
  const [x, y, z] = [0, 1, 2].map(
    (k) =>
      points.reduce((sum, p) => sum + p[k], 0) / points.length + 0.03 * n[k],
  );
  return (
    y < 0 ||
    y > CEILING ||
    x < -5.4 ||
    x > 3.76 ||
    z < -2.3 ||
    z > 5.03 ||
    // Beyond the bedroom walls and the angled doorway.
    (x > 1.85 && z < -0.4) ||
    (x > 2.6 && x - z > 3.08) ||
    (x < -1.65 && z > 1.7) ||
    (x < -0.36 && z > 3.06)
  );
}

// Whether a point is inside a scan part: count the faces above it.
function inside([vertices, indices], [x, y, z]) {
  let crossings = 0;
  for (let i = 0; i < indices.length; i += 3) {
    const [a, b, c] = [0, 1, 2].map((k) => vertices[indices[i + k]]);
    const side = (p, q) =>
      (q[0] - p[0]) * (z - p[2]) - (q[2] - p[2]) * (x - p[0]);
    const [u, v, w] = [side(b, c), side(c, a), side(a, b)];
    if (!((u > 0 && v > 0 && w > 0) || (u < 0 && v < 0 && w < 0))) continue;
    if ((u * a[1] + v * b[1] + w * c[1]) / (u + v + w) > y) crossings++;
  }
  return crossings % 2 === 1;
}

// A face that runs into a neighbouring wall, and is out of sight otherwise.
// The clearance below would leave a millimetre of it showing as a black line
// down the join.
function buried(chart, scan) {
  const { name, points, normals } = chart;
  const partly = hidden(chart) && Math.abs(normals[0][1]) < 0.5;
  const walls = Object.keys(scan).filter(
    (other) => other !== name && other.startsWith("Wall"),
  );
  for (let i = 0; i < points.length; i += 3)
    for (const near of [0, 1, 2, 3]) {
      // The middle of each triangle, then points toward its corners.
      const p = [0, 1, 2].map((k) => {
        const [a, b, c] = [0, 1, 2].map((j) => points[i + j][k]);
        const middle = (a + b + c) / 3;
        const corner = [middle, a, b, c][near];
        // Off the diagonals and mid-lines that other faces share.
        return middle + 0.93 * (corner - middle) + 0.011 * normals[i][k];
      });
      p[0] += 0.0013;
      p[2] += 0.0007;
      const covered = walls.some((other) => inside(scan[other], p));
      if (covered === partly) return partly;
    }
  return !partly;
}

export function buildShell(scan) {
  const list = [];
  let lift = 0;
  for (const name of Object.keys(scan).sort()) {
    if (!/^(Wall|Floor)/.test(name)) continue;
    const [vertices, indices] = scan[name];
    lift += 0.0003;
    const sides = charts(name, vertices, indices);
    const corners = new Map();
    for (const { points, normals } of sides) {
      const [n] = normals;
      for (const key of new Set(points.map((p) => p.join()))) {
        const sum = corners.get(key) ?? [0, 0, 0];
        corners.set(
          key,
          sum.map((t, k) => t + n[k]),
        );
      }
    }
    for (const chart of sides) {
      chart.buried = name.startsWith("Wall") && buried(chart, scan);
      // Neighbouring walls share planes. A hair of clearance settles which
      // one shows. Each corner moves along every face it belongs to, so the
      // wall grows without opening slits at its edges.
      chart.points = chart.points.map((p) => {
        const push = corners.get(p.join());
        return p.map((t, k) => t + lift * push[k]);
      });
      chart.finish = name.startsWith("Wall") ? "wall" : "floor";
      list.push(chart);
    }
  }
  const quad = (finish, x0, x1, z0, z1, y, up) => {
    const p = [
      [x0, y, z0],
      [x1, y, z0],
      [x1, y, z1],
      [x0, y, z1],
    ];
    const order = up ? [0, 2, 1, 0, 3, 2] : [0, 1, 2, 0, 2, 3];
    list.push({
      name: finish,
      finish,
      across: [1, 0, 0],
      up: [0, 0, 1],
      points: order.map((i) => p[i]),
      normals: order.map(() => [0, up ? 1 : -1, 0]),
    });
  };
  quad("ceiling", -5.54, 3.9, -2.44, 5.17, CEILING, false);
  // Sheet vinyl starts at the peninsula line.
  quad("tile", -1.62, 3.74, 1.5, 5.01, 0.004, true);
  for (const chart of list) {
    measure(chart);
    chart.density = hidden(chart) ? 0.06 : 1;
  }
  // Shelf-pack by height at the largest texel scale that fits.
  let scale = 0.2;
  const gap = 4 / 2048;
  const order = [...list].sort(
    (p, q) =>
      (q.b1 - q.b0) * q.density - (p.b1 - p.b0) * p.density ||
      (q.a1 - q.a0) * q.density - (p.a1 - p.a0) * p.density ||
      (p.name < q.name ? -1 : p.name > q.name ? 1 : 0),
  );
  for (; ; scale *= 0.985) {
    let x = gap,
      y = gap,
      row = 0,
      fits = true;
    for (const c of order) {
      const k = scale * c.density,
        w = (c.a1 - c.a0) * k,
        h = (c.b1 - c.b0) * k;
      if (x + w + gap > 1) {
        x = gap;
        y += row + gap;
        row = 0;
      }
      if (w + 2 * gap > 1 || y + h + gap > 1) {
        fits = false;
        break;
      }
      Object.assign(c, { u: x, v: y, k });
      x += w + gap;
      row = Math.max(row, h);
    }
    if (fits) break;
  }
  const finishes = {};
  for (const c of list) {
    if (c.buried) continue;
    const g = (finishes[c.finish] ??= {
      position: [],
      normal: [],
      uv: [],
      light: [],
    });
    c.points.forEach((p, i) => {
      g.position.push(...p);
      g.normal.push(...c.normals[i]);
      const [a, b] = c.flat[i];
      g.uv.push(a, b);
      g.light.push(c.u + (a - c.a0) * c.k, c.v + (b - c.b0) * c.k);
    });
  }
  return finishes;
}
