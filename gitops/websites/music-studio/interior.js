import * as T from "/three.js";
import { random } from "/surfaces.js";

// Approximate the decor seen in the walkthrough. Coordinates are metres.
export function dress({ box, add, disk, surface }) {
  const black = surface(0x2c2930, "metal"),
    brass = surface(0xcda675, "metal"),
    porcelain = surface(0xefe9da),
    walnut = surface(0xad8569, "wood"),
    trim = surface(0xede4d6),
    steel = surface(0x99979c, "metal");
  function ball(x, y, z, w, h, d, mat) {
    const obj = add(new T.SphereGeometry(1, 16, 12), mat, x, y, z);
    obj.scale.set(w, h, d);
    return obj;
  }
  function bar(x, y, z, r, h, mat, angle = 0) {
    const obj = disk(x, y, z, r, h, mat);
    obj.rotation.z = angle;
    return obj;
  }
  function tube(points, r, m, closed = false) {
    const g = new T.TubeGeometry(
      new T.CatmullRomCurve3(
        points.map((p) => new T.Vector3(...p)),
        closed,
      ),
      points.length * 4,
      r,
      6,
      closed,
    );
    return add(g, m);
  }
  // Long low skirting, cabinet toe kick and window trim.
  for (const [x, z, w, d] of [
    [-3.55, 1.67, 3.65, 0.025],
    [-5.37, -0.3, 0.025, 3.96],
    [-3.29, -2.264, 4.07, 0.028],
    [-1.61, 2.52, 0.028, 0.98],
    [0.87, 1.288, 2.42, 0.03],
  ]) {
    box(x, 0.056, z, w, 0.11, d, trim, 0.006);
    box(x, 0.117, z, w, 0.012, d * 0.85, trim, 0.003);
  }
  for (const [x, y, w] of [
    [-4.13, 2.12, 0.72],
    [-2.43, 2.2, 0.76],
    [-0.225, 2.24, 2.05],
  ]) {
    box(x + w * 0.5, y - 0.7, -2.235, 0.028, 1.42, 0.05, trim);
    box(x - w * 0.5, y - 0.7, -2.235, 0.028, 1.42, 0.05, trim);
    box(x, y, -2.209, w + 0.07, 0.065, 0.078, trim, 0.009);
    for (const dir of [-1, 1]) {
      bar(x + dir * (w * 0.5 - 0.075), y - 0.105, -2.183, 0.002, 0.195, trim);
    }
  }
  for (const [x, width] of [
    [-4.13, 0.72],
    [-2.43, 0.76],
  ])
    box(x, 0.69, -2.19, width + 0.145, 0.032, 0.17, trim, 0.006);
  // Gathered vertical blinds on the dining slider.
  for (let i = 0; i < 16; i++)
    box(
      0.38 + i * 0.027,
      1.106,
      -2.16,
      0.084,
      2.11,
      0.008,
      trim,
      0.003,
    ).rotation.y = 1.19;
  box(-0.19, 1.06, -2.195, 0.027, 0.28, 0.039, brass, 0.009);
  for (const x of [-4.56, -2.88, -1.26]) {
    const z = -2.223;
    box(x, 2.09, z, 0.006, 0.27, 0.006, trim);
  }
  // Welts follow the rounded front of each seat and the tilted back cushion.
  function couch(x, z, count, dir, green) {
    const cord = surface(green ? 0x22514a : 0xa39f9c);
    function seam(w, h) {
      const pts = [];
      for (let corner = 0; corner < 4; corner++) {
        const a = corner * Math.PI * 0.5;
        for (let i = 0; i <= 4; i++) {
          const t = a + (i * Math.PI) / 8;
          pts.push([
            (corner === 0 || corner === 3 ? 1 : -1) * (w - 0.048) +
              0.048 * Math.cos(t),
            (corner < 2 ? 1 : -1) * (h - 0.048) + 0.048 * Math.sin(t),
            0,
          ]);
        }
      }
      return tube(pts, 0.0031, cord, true);
    }
    for (let i = 0; i < count; i++) {
      const cx = x + 0.7 * (i - (count - 1) / 2);
      const seat = seam(0.323, 0.061);
      seat.position.set(cx, 0.445, z - dir * 0.43);
      const back = seam(0.313, 0.218);
      back.position.set(cx, 0.728, z + dir * 0.142);
      back.rotation.x = dir * 0.14;
    }
    for (const side of [-1, 1])
      for (const f of [-1, 1])
        bar(x + side * count * 0.31, 0.051, z + f * 0.34, 0.043, 0.092, walnut);
  }
  couch(-3.69, 1.16, 3, 1, true);
  couch(-2.66, -1.8, 2, -1, false);
  couch(-4.13, -1.81, 1, -1, false);
  // Ribbed knitted throw draped across the arm of the chaise.
  const cloth = surface(0xe59f7e, "fabric");
  const g = new T.PlaneGeometry(0.5, 1, 36, 40);
  const path = new T.CatmullRomCurve3(
    [
      [-1.85, 0.53, 0],
      [-1.64, 0.61, 0],
      [-1.605, 0.97, 0],
      [-1.49, 1.008, 0],
      [-1.376, 0.97, 0],
      [-1.353, 0.67, 0],
      [-1.35, 0.33, 0],
    ].map((p) => new T.Vector3(...p)),
  );
  const p = g.attributes.position;
  for (let i = 0; i < p.count; i++) {
    const u = p.getX(i),
      t = p.getY(i) + 0.5,
      pt = path.getPointAt(t);
    const ripple =
      0.009 * Math.sin(67 * u + 2 * t) + 0.013 * Math.sin(29 * u - 2 * t);
    p.setXYZ(
      i,
      pt.x + ripple * (2 * t - 1),
      pt.y + ripple + 0.04 * u,
      -0.41 + u + 0.035 * Math.cos(4 * t),
    );
  }
  g.computeVertexNormals();
  add(g, cloth);
  for (let j = 0; j < 23; j++) {
    const z = -0.66 + j * 0.022;
    tube(
      [
        [-1.35, 0.33, z],
        [-1.35 + random() * 0.02, 0.301, z],
        [-1.33, 0.264 + random() * 0.015, z + 0.006],
      ],
      0.003,
      cloth,
    );
  }
  // Sofa side table, magazines and glazed ceramics.
  disk(-2.17, 0.507, 1.38, 0.24, 0.032, black);
  for (let i = 0; i < 3; i++)
    bar(
      -2.17 + 0.196 * Math.sin(i * 2.094),
      0.249,
      1.38 + 0.196 * Math.cos(i * 2.094),
      0.009,
      0.489,
      brass,
    );
  function books(x, y, z, count) {
    const covers = [0x485154, 0xa86446, 0xc2ac8e, 0x585065];
    for (let j = 0; j < count; j++) {
      const twist = (random() - 0.5) * 0.48;
      box(x, y + 0.017, z, 0.227, 0.028, 0.151, 0xe0daca).rotation.y = twist;
      for (let h of [0.002, 0.032])
        box(x, y + h, z, 0.232, 0.004, 0.155, covers[j % 4]).rotation.y = twist;
      y += 0.034;
    }
  }
  books(-3.22, 0.491, -0.55, 2);
  books(-1.19, 0.565, -1.87, 4);
  books(-2.15, 0.523, 1.37, 2);
  function cup(x, y, z) {
    disk(x, y + 0.05, z, 0.041, 0.1, porcelain);
    disk(x, y + 0.101, z, 0.037, 0.002, 0x43231a);
    add(
      new T.TorusGeometry(0.028, 0.005, 8, 20),
      porcelain,
      x + 0.043,
      y + 0.053,
      z,
    );
  }
  cup(-2.89, 0.502, -0.42);
  disk(-2.89, 0.496, -0.42, 0.077, 0.011, walnut);
  bar(-3.1, 0.053, -0.54, 0.261, 0.042, black);
  box(-3.02, 0.501, -0.78, 0.046, 0.018, 0.157, black, 0.007).rotation.y = 0.38;
  function plant(x, y, z, d) {
    add(
      new T.CylinderGeometry(0.13 * d, 0.092 * d, 0.21 * d, 28),
      porcelain,
      x,
      y + 0.106 * d,
      z,
    );
    disk(x, y + 0.211 * d, z, 0.123 * d, 0.009 * d, 0x382521);
    for (let i = 0; i < 15; i++) {
      const a = i * 2.4,
        b = 0.48 + random() * 0.88,
        r = (0.09 + random() * 0.087) * d;
      const leaf = ball(
        x + r * Math.sin(b) * Math.sin(a),
        y + 0.207 * d + r * Math.cos(b),
        z + r * Math.sin(b) * Math.cos(a),
        0.044 * d,
        r * 1.21,
        0.014 * d,
        [0x395132, 0x435838, 0x6d814e][i % 3],
      );
      leaf.rotation.set(b, a, 0, "YXZ");
    }
  }
  plant(-1.21, 1.899, -1.88, 0.79);
  plant(-1.23, 1.011, -1.82, 0.67);
  plant(-2.17, 0.628, 1.375, 0.56);
  plant(1.23, 1.144, 1.34, 0.64);
  for (const y of [0.12, 1.46])
    for (let i = 0; i < 9; i++) {
      const h = 0.2 + 0.11 * random();
      box(
        -1.481 + i * 0.054,
        y + h / 2,
        -1.82,
        0.05,
        h,
        0.21,
        [0x666779, 0xae7743, 0xb5ada4, 0x37434f][i % 4],
        0.003,
      );
    }
  // The low TV console and taller record cabinet share the west wall.
  const ebony = surface(0x302b2d, "wood");
  for (const y of [0.116, 0.278, 0.369])
    box(-4.932, y, -0.88, 0.039, 0.019, 1.06, black);
  for (const z of [-1.27, -0.5])
    box(-5.135, 0.403, z, 0.215, 0.036, 0.034, black);
  box(-5.136, 1.13, 0.012, 0.478, 0.027, 0.688, walnut, 0.007);
  for (const y of [0.17, 0.48, 0.78, 1.09])
    box(-4.891, y, 0.012, 0.082, 0.021, 0.637, walnut);
  for (const z of [-0.303, 0.327])
    box(-4.894, 0.63, z, 0.065, 0.951, 0.022, black);
  for (let i = 0; i < 13; i++) {
    const h = 0.235 + random() * 0.052;
    box(
      -4.877,
      0.492 + h / 2,
      0.278 - i * 0.017,
      0.058,
      h,
      0.014,
      [0xa74231, 0x8c804a, 0x183452, 0xa98561][i % 4],
    );
  }
  for (const z of [-0.117, 0.122]) {
    bar(-4.87, 0.325, z, 0.109, 0.043, black, Math.PI / 2);
    bar(-4.845, 0.325, z, 0.041, 0.008, steel, Math.PI / 2);
  }
  books(-4.9, 0.802, 0.063, 4);
  const leather = surface(0xb17951);
  box(-5.14, 1.21, 0.01, 0.32, 0.134, 0.472, leather, 0.016);
  box(-5.29, 1.444, 0.01, 0.033, 0.344, 0.472, leather, 0.012).rotation.z =
    0.13;
  disk(-5.143, 1.281, 0.042, 0.132, 0.012, black);
  disk(-5.143, 1.289, 0.042, 0.042, 0.008, 0x91372b);
  box(-5.13, 1.307, -0.173, 0.198, 0.014, 0.017, steel, 0.004).rotation.y =
    -0.23;
  for (const z of [-0.153, 0.173])
    box(-4.976, 1.235, z, 0.017, 0.045, 0.029, brass, 0.004);
  plant(-5.066, 1.15, 0.287, 0.56);
  plant(-4.364, 0.71, -2.182, 0.38);
  plant(-3.89, 0.71, -2.182, 0.47);
  // Sideboard drawers face the dining table. Inset X braces and brass pulls.
  box(-1.135, 0.9, -0.674, 0.478, 0.038, 1.65, ebony, 0.006);
  for (let j = 0; j < 3; j++) {
    const z = -1.2 + j * 0.526;
    for (const [y, h] of [
      [0.765, 0.185],
      [0.354, 0.588],
    ]) {
      box(-0.91, y, z, 0.035, h, 0.514, ebony, 0.005);
      ball(-0.871, y + 0.32 * h, z, 0.021, 0.016, 0.016, brass);
    }
    for (const sign of [-1, 1]) {
      box(-0.881, 0.357, z, 0.018, 0.698, 0.035, ebony, 0.004).rotation.x =
        sign * 0.725;
    }
  }
  plant(-1.133, 0.92, 0.047, 0.65);
  for (let i = 0; i < 21; i++) {
    const t = i * 0.038;
    ball(
      -1.13 + 0.053 * Math.cos(i * 2),
      0.941 - t,
      0.161 + 0.027 * Math.sin(i),
      0.039,
      0.053,
      0.012,
      0x45643b,
    ).rotation.z = i;
  }
  // Ceiling fan, wooden blades, glass shades and pull chains.
  disk(-3.52, 2.424, -0.253, 0.039, 0.173, steel);
  disk(-3.52, 2.326, -0.253, 0.137, 0.112, black);
  for (let i = 0; i < 5; i++) {
    const a = i * Math.PI * 0.4;
    box(
      -3.52 + 0.379 * Math.cos(a),
      2.317,
      -0.253 - 0.379 * Math.sin(a),
      0.548,
      0.018,
      0.119,
      ebony,
      0.008,
    ).rotation.set(0.133, a, 0, "YXZ");
  }
  for (let i = 0; i < 4; i++) {
    const a = i * Math.PI * 0.5;
    add(
      new T.CylinderGeometry(0.035, 0.072, 0.127, 24),
      porcelain,
      -3.52 + 0.107 * Math.sin(a),
      2.215,
      -0.253 + 0.107 * Math.cos(a),
    ).rotation.set(-0.62, a, 0, "YXZ");
  }
  for (const x of [-3.48, -3.56]) bar(x, 2.123, -0.25, 0.002, 0.325, brass);
  // Balcony guard rail, through-wall air conditioner and its grille.
  box(1.748, 0.721, -1.461, 0.2, 0.61, 0.92, trim, 0.021);
  for (let i = 0; i < 12; i++)
    box(1.641, 0.618 + i * 0.029, -1.461, 0.021, 0.019, 0.824, steel);
  // Record sleeves and vinyl on the side wall, like the photos.
  for (const [z, y] of [
    [0.17, 2.035],
    [-0.178, 1.871],
  ]) {
    bar(-5.355, y, z, 0.152, 0.012, black, Math.PI / 2);
    bar(-5.344, y, z, 0.046, 0.013, 0xcb9063, Math.PI / 2);
    for (const rad of [0.084, 0.105, 0.127]) {
      add(
        new T.TorusGeometry(rad, 0.0012, 4, 48),
        steel,
        -5.346,
        y,
        z,
      ).rotation.y = Math.PI / 2;
    }
  }
  // Original block prints on paper, under slim dark frames.
  function print(x, y, z, w, h, turn) {
    const el = document.createElement("canvas");
    el.width = 384;
    el.height = 544;
    const c = el.getContext("2d");
    c.fillStyle = "#eee3cb";
    c.fillRect(0, 0, 384, 544);
    c.fillStyle = turn ? "#b36b59" : "#9c8b79";
    c.fillRect(20, 20, 344, 504);
    c.fillStyle = "#eadabe";
    c.beginPath();
    c.arc(227, 168, 75, 0, 7);
    c.fill();
    for (let j = 0; j < 5; j++) {
      c.fillStyle = ["#b18e72", "#836962", "#5e5353", "#42414a", "#292f33"][j];
      c.beginPath();
      c.moveTo(20, 524);
      for (let i = 20; i <= 364; i += 2)
        c.lineTo(
          i,
          236 +
            j * 49 +
            44 * Math.sin(i * 0.017 - j) +
            14 * Math.cos(i * 0.029 + j) +
            random() * 6,
        );
      c.lineTo(364, 524);
      c.fill();
    }
    if (!turn && w > 0.45) {
      c.fillStyle = "#d6d0c6";
      c.fillRect(20, 20, 344, 504);
      for (let layer = 0; layer < 4; layer++) {
        for (let j = 0; j < 14; j++) {
          const left = 20 + j * 24.4,
            top = 100 + 60 * layer + random() * 145;
          c.fillStyle = ["#9b9597", "#746f76", "#49484e", "#25252a"][layer];
          c.fillRect(left, top, 24.7, 524 - top);
          for (let v = top + 6; v < 516; v += 12)
            for (let u = left + 5; u < left + 21; u += 9) {
              if (random() > 0.67) {
                c.fillStyle = "#e7dcc1";
                c.fillRect(u, v, 4, 6);
              }
            }
        }
      }
    }
    const map = new T.CanvasTexture(el);
    map.colorSpace = T.SRGBColorSpace;
    const poster = add(
      new T.PlaneGeometry(w, h),
      new T.MeshStandardMaterial({ map, roughness: 0.71 }),
      x,
      y,
      z,
    );
    poster.rotation.y = turn;
    box(
      x - Math.sin(turn) * 0.017,
      y,
      z - Math.cos(turn) * 0.017,
      w + 0.035,
      h + 0.035,
      0.03,
      black,
    ).rotation.y = turn;
  }
  print(-3.276, 1.358, -2.223, 0.52, 0.78, 0);
  print(-5.335, 1.952, -1.397, 0.347, 0.466, Math.PI / 2);
  print(-4.931, 1.82, -2.227, 0.245, 0.374, 0);
  // Kitchen appliances, inset joinery, sink and backsplash.
  const dark = surface(0x1c2025, "screen");
  for (let j = 0; j < 5; j++)
    for (let i = 0; i < 10; i++) {
      const x = -0.34 + i * 0.2 + (j % 2) * 0.1;
      box(x, 1.011 + j * 0.11, 3.931, 0.197, 0.107, 0.014, trim, 0.004);
    }
  box(0.544, 1.657, 3.536, 0.77, 0.429, 0.474, porcelain, 0.018);
  box(0.614, 1.658, 3.289, 0.54, 0.335, 0.02, dark, 0.012);
  box(0.284, 1.656, 3.277, 0.025, 0.327, 0.031, steel, 0.008);
  box(0.547, 0.46, 3.212, 0.732, 0.56, 0.029, dark, 0.024);
  box(0.551, 0.798, 3.183, 0.742, 0.045, 0.059, steel, 0.01);
  for (let i = 0; i < 4; i++)
    bar(0.266 + 0.19 * i, 0.899, 3.21, 0.031, 0.038, black).rotation.x =
      Math.PI / 2;
  for (const y of [0.674, 1.548]) {
    const h = y > 1 ? 0.5 : 1.224;
    box(2.031, y, 3.083, 0.696, h, 0.06, porcelain, 0.02);
    box(1.775, y > 1 ? 1.484 : 1.076, 3.031, 0.029, 0.325, 0.061, steel, 0.01);
  }
  // Double basin below the raised ledge. Faucet faces the kitchen aisle.
  box(0.533, 0.942, 1.847, 0.897, 0.017, 0.474, steel, 0.012);
  for (const x of [0.323, 0.743]) {
    box(
      x,
      0.954,
      1.847,
      0.394,
      0.017,
      0.421,
      surface(0x585755, "metal"),
      0.008,
    );
    disk(x, 0.966, 1.847, 0.039, 0.009, steel);
  }
  tube(
    [
      [0.533, 0.956, 1.594],
      [0.533, 1.202, 1.594],
      [0.533, 1.264, 1.684],
      [0.533, 1.255, 1.815],
      [0.533, 1.178, 1.838],
    ],
    0.016,
    steel,
  );
  for (const x of [0.399, 0.667]) disk(x, 0.979, 1.597, 0.027, 0.08, steel);
  for (const [x, y, z] of [
    [0.31, 0.964, 3.416],
    [0.749, 0.964, 3.416],
    [0.31, 0.964, 3.734],
    [0.749, 0.964, 3.734],
  ])
    disk(x, y, z, 0.119, 0.014, black);
  for (const [x, c] of [
    [0.386, 0xb42132],
    [0.661, 0x858651],
  ]) {
    box(x, 0.601, 3.126, 0.205, 0.418, 0.021, surface(c, "fabric"), 0.009);
    for (const y of [0.423, 0.439])
      box(x, y, 3.113, 0.205, 0.005, 0.004, porcelain);
  }
  for (let i = 0; i < 35; i++)
    box(
      3.586 + 0.03 * Math.cos(i * 1.7),
      1.128,
      2.94 + i * 0.03,
      0.052,
      2.217,
      0.04,
      surface(0xb95a39, "fabric"),
      0.015,
    );
  for (let i = 0; i < 5; i++)
    box(2.587, 0.08 + i * 0.244, 4.592, 0.34, 0.024, 0.738, black);
  for (const z of [4.24, 4.94])
    for (const x of [2.432, 2.742]) bar(x, 0.55, z, 0.014, 1.085, black);
  for (const x of [-0.18, 1.265]) {
    box(x, 0.721, 1.284, 0.085, 0.13, 0.014, porcelain);
    for (const y of [0.7, 0.74]) box(x, y, 1.275, 0.032, 0.013, 0.005, steel);
  }
  // Raised panel stiles and rails on the kitchen cupboard doors.
  for (const [x, y, z, w, h] of [
    [-0.08, 1.845, 3.529, 0.421, 0.748],
    [1.3, 1.835, 3.54, 0.645, 0.762],
    [1.305, 0.48, 3.201, 0.612, 0.846],
    [-0.105, 0.48, 3.181, 0.395, 0.834],
  ]) {
    for (const side of [-1, 1]) {
      box(x + side * (w / 2 - 0.02), y, z, 0.04, h, 0.024, walnut, 0.004);
      box(
        x,
        y + side * (h / 2 - 0.021),
        z,
        w - 0.08,
        0.042,
        0.024,
        walnut,
        0.004,
      );
    }
  }
  // Wooden door panels and brass hardware toward the hall.
  for (const [x, z, dir] of [
    [-1.62, 2.383, 1],
    [3.74, 1.265, -1],
    [3.74, 4.47, -1],
  ]) {
    for (const offset of [-0.433, 0.433])
      box(x + dir * 0.017, 1.081, z + offset, 0.066, 2.162, 0.072, trim, 0.006);
    box(x + dir * 0.017, 2.149, z, 0.066, 0.069, 0.94, trim, 0.006);
    const side = x + dir * 0.045;
    bar(side, 0.967, z + 0.295, 0.055, 0.034, brass, Math.PI / 2);
    ball(side + dir * 0.045, 0.967, z + 0.295, 0.039, 0.039, 0.039, brass);
    for (const cy of [0.51, 1.53]) {
      for (const s of [-1, 1]) {
        box(side, cy, z + 0.283 * s, 0.012, 0.763, 0.027, walnut);
        box(side, cy + 0.381 * s, z, 0.012, 0.027, 0.59, walnut);
      }
    }
  }
  // Layered linen edge binding and metal ferrules on the lamps.
  for (const y of [1.49, 1.73]) disk(-5, y, -1.88, 0.166, 0.009, brass);
  for (const x of [0.05, 1.25]) {
    disk(x, 2.497, 1.72, 0.069, 0.023, black);
    disk(x, 2.24, 1.72, 0.041, 0.052, brass);
    disk(x, 2.093, 1.72, 0.114, 0.008, brass);
  }
  disk(0.71, 2.49, -1.14, 0.07, 0.029, black);
  disk(0.71, 2.089, -1.14, 0.227, 0.009, brass);
}
