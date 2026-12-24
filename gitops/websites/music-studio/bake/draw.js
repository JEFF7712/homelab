// The drawings and scan conversions behind bake/maps.mjs. Finishes the room
// photos show well come from photos.py instead.
let seed = 71;
const random = () => {
  seed = (Math.imul(1664525, seed) + 1013904223) >>> 0;
  return seed / 4294967296;
};
const between = (a, b) => a + (b - a) * random();
const canvas = (w, h = w) => {
  const c = document.createElement("canvas");
  c.width = w;
  c.height = h;
  return c.getContext("2d", { willReadFrequently: true });
};
const image = async (name) =>
  createImageBitmap(await (await fetch("/" + name)).blob());

// Tileable value noise, summed over octaves. Returns values around 0..1.
function noise(size, cells, octaves, gain = 0.5, stretch = 1) {
  const out = new Float32Array(size * size);
  let total = 0,
    amp = 1;
  for (let o = 0; o < octaves; o++, amp *= gain) {
    const nx = cells << o,
      ny = Math.max(1, Math.round(nx * stretch));
    const grid = Float32Array.from({ length: nx * ny }, random);
    const ease = (t) => t * t * (3 - 2 * t);
    for (let y = 0; y < size; y++) {
      const v = (y / size) * ny,
        j = Math.floor(v),
        fy = ease(v - j);
      for (let x = 0; x < size; x++) {
        const u = (x / size) * nx,
          i = Math.floor(u),
          fx = ease(u - i);
        const g = (a, b) => grid[((b + ny) % ny) * nx + ((a + nx) % nx)];
        out[y * size + x] +=
          amp *
          ((g(i, j) * (1 - fx) + g(i + 1, j) * fx) * (1 - fy) +
            (g(i, j + 1) * (1 - fx) + g(i + 1, j + 1) * fx) * fy);
      }
    }
    total += amp;
  }
  return out.map((t) => t / total);
}

// Stack normal x, normal y and value as one grey image.
function strip(size, nx, ny, value) {
  const c = canvas(size, size * 3),
    im = c.createImageData(size, size * 3);
  [nx, ny, value].forEach((plane, k) => {
    for (let i = 0; i < size * size; i++) {
      const p = 4 * (k * size * size + i);
      im.data[p] = im.data[p + 1] = im.data[p + 2] = plane[i];
      im.data[p + 3] = 255;
    }
  });
  c.putImageData(im, 0, 0);
  return c;
}
function relief(size, height, slope, value) {
  const nx = new Float32Array(size * size),
    ny = new Float32Array(size * size);
  const at = (x, y) => height[((y + size) % size) * size + ((x + size) % size)];
  for (let y = 0; y < size; y++)
    for (let x = 0; x < size; x++) {
      const i = y * size + x;
      nx[i] = 128 - 127 * slope * (at(x + 1, y) - at(x - 1, y));
      ny[i] = 128 + 127 * slope * (at(x, y + 1) - at(x, y - 1));
    }
  return strip(size, nx, ny, value ?? height.map(() => 128));
}
// Mean-normalised value around 128, so the finish colour stays in charge.
async function scanDetail(id, size, { gain = 1, invert = false } = {}) {
  const read = async (kind) => {
    const c = canvas(size);
    c.imageSmoothingQuality = "high";
    c.drawImage(await image(`${id}-${kind}.jpg`), 0, 0, size, size);
    return c.getImageData(0, 0, size, size).data;
  };
  const [color, normal] = [await read("color"), await read("normal")];
  const n = size * size,
    nx = new Float32Array(n),
    ny = new Float32Array(n),
    v = new Float32Array(n);
  let mean = 0;
  for (let i = 0; i < n; i++) {
    nx[i] = normal[4 * i];
    ny[i] = normal[4 * i + 1];
    v[i] = color[4 * i] * 0.3 + color[4 * i + 1] * 0.6 + color[4 * i + 2] * 0.1;
    mean += v[i] / n;
  }
  for (let i = 0; i < n; i++)
    v[i] = 128 * Math.max(0, 1 + (invert ? -1 : 1) * gain * (v[i] / mean - 1));
  return strip(size, nx, ny, v);
}
async function scanColor(id, w, h = w) {
  const c = canvas(w, h);
  c.imageSmoothingQuality = "high";
  c.drawImage(await image(`${id}-color.jpg`), 0, 0, w, h);
  return c;
}

// --- Wall art ------------------------------------------------------------------

function art() {
  const c = canvas(1024);
  c.fillStyle = "#777";
  c.fillRect(0, 0, 1024, 1024);
  const area = (x, y, w, h, draw) => {
    c.save();
    c.beginPath();
    c.rect(x, y, w, h);
    c.clip();
    c.translate(x, y);
    draw(w, h);
    c.restore();
  };
  area(0, 0, 500, 750, cyclist);
  area(512, 0, 360, 480, lobster);
  area(512, 490, 320, 428, hound);
  area(0, 760, 420, 260, mandala);
  area(880, 0, 140, 140, label);
  area(880, 150, 140, 90, deck);
  area(880, 250, 140, 220, keypad);
  area(840, 490, 180, 60, (w, h) => {
    c.fillStyle = "#0a0b0d";
    c.fillRect(0, 0, w, h);
    c.fillStyle = "#3dff86";
    c.font = "bold 40px monospace";
    c.textAlign = "center";
    c.fillText("11:55", w / 2, 44);
  });
  area(840, 560, 180, 90, (w, h) => {
    c.fillStyle = "#e9e2cf";
    c.fillRect(0, 0, w, h);
    c.fillStyle = "#c0262c";
    c.font = "bold 66px Arial, sans-serif";
    c.textAlign = "center";
    c.fillText("EXIT", w / 2, 69, 128);
    c.font = "bold 34px Arial, sans-serif";
    c.fillText("‹", 14, 58);
    c.fillText("›", w - 14, 58);
  });
  area(840, 660, 180, 105, (w, h) => {
    c.fillStyle = "#292322";
    c.fillRect(0, 0, w, h);
    c.fillStyle = "#a39a89";
    c.fillRect(12, 12, w - 24, h - 24);
    c.strokeStyle = "#8a8172";
    for (let i = 16; i < w; i += 4) c.strokeRect(i, 12, 0.5, h - 24);
    c.fillStyle = "#2c2625";
    c.font = "bold 25px Georgia, serif";
    c.textAlign = "center";
    c.fillText("WELCOME", w / 2, h / 2 + 9, 130);
    c.fillRect(34, 28, w - 68, 2);
    c.fillRect(34, h - 30, w - 68, 2);
  });
  area(840, 780, 180, 240, (w, h) => {
    // A made-up brand of crisps.
    c.fillStyle = "#e8b522";
    c.fillRect(0, 0, w, h);
    c.fillStyle = "#f4ead2";
    c.fillRect(0, 66, w, 104);
    c.fillStyle = "#b9281f";
    c.beginPath();
    c.ellipse(w / 2, 58, 66, 34, -0.12, 0, 7);
    c.fill();
    c.fillStyle = "#fff6dc";
    c.font = "bold 34px Georgia, serif";
    c.textAlign = "center";
    c.fillText("Crisps", w / 2, 69, 112);
    for (const [x, y, t] of [
      [66, 132, 0.3],
      [102, 124, -0.5],
      [122, 146, 0.8],
      [84, 152, -0.2],
    ]) {
      c.fillStyle = "#e3b04c";
      c.strokeStyle = "#a8742a";
      c.lineWidth = 2;
      c.beginPath();
      c.ellipse(x, y, 25, 17, t, 0, 7);
      c.fill();
      c.stroke();
    }
    c.fillStyle = "#b9281f";
    c.font = "bold 13px Arial, sans-serif";
    c.fillText("SEA SALT", w / 2, 196);
    c.fillStyle = "#c99a18";
    c.fillRect(0, 0, w, 9);
    c.fillRect(0, h - 9, w, 9);
  });
  return c;

  function cyclist(w, h) {
    const g = c.createLinearGradient(0, 0, 0, h);
    g.addColorStop(0, "#a5a39d");
    g.addColorStop(1, "#c5c3bc");
    c.fillStyle = g;
    c.fillRect(0, 0, w, h);
    // A deep archway on the left, trees on the right, open gravel in front.
    c.fillStyle = "#77756f";
    c.fillRect(0, 0, 320, 520);
    c.fillStyle = "#262523";
    c.beginPath();
    c.moveTo(38, 520);
    c.lineTo(38, 160);
    c.arc(158, 160, 120, Math.PI, 0);
    c.lineTo(278, 520);
    c.fill();
    for (let i = 0; i < 1500; i++) {
      const a = between(0, 6.28),
        r = Math.sqrt(random());
      const [x, y, q] = [
        [365, 300, 62],
        [440, 240, 74],
        [470, 360, 60],
      ][i % 3];
      c.fillStyle = `rgba(${random() > 0.55 ? "30,30,28" : "92,90,84"},.55)`;
      c.beginPath();
      c.ellipse(
        x + q * r * Math.cos(a),
        y + q * 1.25 * r * Math.sin(a),
        between(4, 11),
        between(3, 8),
        a,
        0,
        7,
      );
      c.fill();
    }
    c.fillStyle = "#34322f";
    for (const x of [368, 436, 474]) c.fillRect(x, 350, 9, 170);
    const ground = c.createLinearGradient(0, 505, 0, h);
    ground.addColorStop(0, "#5c5a55");
    ground.addColorStop(1, "#86847d");
    c.fillStyle = ground;
    c.fillRect(0, 505, w, h);
    for (let i = 0; i < 5200; i++) {
      c.fillStyle = random() > 0.5 ? "#1b1a1833" : "#ffffff2b";
      c.fillRect(random() * w, between(508, h), between(1, 4), between(1, 2.4));
    }
    // Long shadow, then the machine and rider, seen three-quarters on.
    c.save();
    c.translate(230, 690);
    c.transform(1, 0, 0.9, 0.2, 0, 0);
    c.globalAlpha = 0.6;
    bicycle("#151413", "#151413", "#151413");
    c.restore();
    c.save();
    c.translate(215, 690);
    bicycle("#1a1918", "#d8d5cc", "#4c4a46");
    c.restore();
    grain(w, h, 26);

    function bicycle(frame, light, mid) {
      c.lineCap = c.lineJoin = "round";
      const wheel = (x, y, rx, ry) => {
        c.strokeStyle = frame;
        c.lineWidth = 7;
        c.beginPath();
        c.ellipse(x, y, rx, ry, 0, 0, 7);
        c.stroke();
        c.lineWidth = 0.8;
        for (let i = 0; i < 18; i++) {
          const a = (i * Math.PI) / 9;
          c.beginPath();
          c.moveTo(x, y);
          c.lineTo(x + rx * Math.cos(a), y + ry * Math.sin(a));
          c.stroke();
        }
      };
      const limb = (points, width, colour) => {
        c.strokeStyle = colour;
        c.lineWidth = width;
        c.beginPath();
        points.forEach((p) => c.lineTo(...p));
        c.stroke();
      };
      wheel(48, -76, 38, 66);
      wheel(-34, -64, 32, 62);
      limb(
        [
          [-34, -64],
          [6, -78],
          [30, -178],
          [-8, -170],
          [6, -78],
        ],
        6,
        frame,
      );
      limb(
        [
          [-34, -64],
          [-8, -170],
          [-12, -188],
        ],
        6,
        frame,
      );
      limb(
        [
          [48, -76],
          [30, -186],
          [26, -204],
        ],
        6,
        frame,
      );
      limb(
        [
          [-6, -206],
          [24, -214],
          [66, -204],
          [72, -190],
        ],
        6,
        light,
      );
      limb(
        [
          [-28, -190],
          [6, -190],
        ],
        12,
        frame,
      );
      limb(
        [
          [-14, -204],
          [30, -150],
          [8, -84],
        ],
        34,
        mid,
      );
      limb(
        [
          [8, -84],
          [30, -78],
        ],
        15,
        frame,
      );
      limb(
        [
          [-10, -204],
          [-2, -148],
          [-18, -96],
        ],
        30,
        "#3a3835",
      );
      limb(
        [
          [-12, -210],
          [10, -300],
        ],
        66,
        light,
      );
      limb(
        [
          [-20, -230],
          [-12, -296],
        ],
        20,
        mid,
      );
      limb(
        [
          [30, -300],
          [52, -252],
          [56, -212],
        ],
        21,
        light,
      );
      limb(
        [
          [-14, -298],
          [-20, -250],
          [6, -214],
        ],
        21,
        "#bbb8ae",
      );
      c.fillStyle = "#cbc7bc";
      c.beginPath();
      c.ellipse(20, -350, 22, 28, 0.1, 0, 7);
      c.fill();
      c.fillStyle = "#3b3935";
      c.beginPath();
      c.ellipse(20, -371, 29, 13, 0.06, 0, 7);
      c.fill();
      c.fillRect(24, -374, 32, 7);
    }
  }
  function lobster(w, h) {
    c.fillStyle = "#c8281f";
    c.fillRect(0, 0, w, h);
    const sheen = c.createLinearGradient(0, 0, w, h);
    ["#ffffff14", "#00000026", "#ffffff12", "#0000001c"].forEach((t, i) =>
      sheen.addColorStop(i / 3, t),
    );
    c.fillStyle = sheen;
    c.fillRect(0, 0, w, h);
    c.translate(178, 268);
    c.rotate(0.72);
    c.scale(0.95, 0.95);
    c.lineCap = "round";
    const dark = "#1c0d0d",
      red = "#e4513a";
    const shape = (draw) => {
      c.beginPath();
      draw();
      c.fillStyle = red;
      c.fill();
      c.strokeStyle = dark;
      c.lineWidth = 5;
      c.stroke();
    };
    for (const s of [-1, 1]) {
      c.save();
      c.scale(s, 1);
      c.strokeStyle = dark;
      for (let i = 0; i < 4; i++) {
        c.lineWidth = 6;
        c.beginPath();
        c.moveTo(24, -18 + i * 17);
        c.quadraticCurveTo(66, -30 + i * 23, 84, 6 + i * 25);
        c.stroke();
      }
      c.lineWidth = 3;
      c.beginPath();
      c.moveTo(10, -84);
      c.bezierCurveTo(24, -150, 92, -152, 104, -58);
      c.stroke();
      c.lineWidth = 11;
      c.beginPath();
      c.moveTo(24, -46);
      c.quadraticCurveTo(66, -62, 62, -104);
      c.stroke();
      shape(() => {
        c.moveTo(56, -100);
        c.bezierCurveTo(24, -132, 40, -186, 66, -206);
        c.bezierCurveTo(62, -180, 68, -166, 76, -160);
        c.bezierCurveTo(82, -176, 92, -184, 100, -186);
        c.bezierCurveTo(108, -150, 92, -112, 56, -100);
      });
      c.restore();
    }
    shape(() => {
      c.moveTo(0, -96);
      c.bezierCurveTo(38, -70, 38, 10, 22, 42);
      c.lineTo(-22, 42);
      c.bezierCurveTo(-38, 10, -38, -70, 0, -96);
    });
    for (let i = 0; i < 6; i++)
      shape(() => c.ellipse(0, 50 + i * 17, 25 - i * 2, 11, 0, 0, 7));
    for (let i = -2; i <= 2; i++) {
      c.save();
      c.translate(0, 146);
      c.rotate(i * 0.42);
      shape(() => c.ellipse(0, 24, 10, 25, 0, 0, 7));
      c.restore();
    }
    c.fillStyle = dark;
    for (const s of [-1, 1]) {
      c.beginPath();
      c.arc(s * 13, -80, 5, 0, 7);
      c.fill();
    }
  }
  function hound(w, h) {
    c.fillStyle = "#c9b8a2";
    c.fillRect(0, 0, w, h);
    c.fillStyle = "#b52a26";
    c.font = "88px Georgia, 'Times New Roman', serif";
    c.textAlign = "center";
    c.fillText("WOOF", w / 2, 82, w - 24);
    const coat = c.createLinearGradient(60, 90, 240, 330);
    coat.addColorStop(0, "#6b4a35");
    coat.addColorStop(1, "#1f1511");
    // Roll-neck, throat, then the head in profile with a hanging ear.
    c.fillStyle = "#54564a";
    c.beginPath();
    c.moveTo(34, h);
    c.bezierCurveTo(54, 330, 92, 308, 104, 276);
    c.lineTo(212, 276);
    c.bezierCurveTo(232, 326, 268, 350, 286, h);
    c.fill();
    c.strokeStyle = "#3b3d33";
    c.lineWidth = 3;
    for (let x = 110; x < 212; x += 9) {
      c.beginPath();
      c.moveTo(x, 278);
      c.quadraticCurveTo(x - 4 + (x - 160) * 0.2, 320, x + (x - 160) * 0.6, h);
      c.stroke();
    }
    c.fillStyle = coat;
    c.beginPath();
    c.moveTo(108, 288);
    c.bezierCurveTo(112, 220, 96, 170, 132, 126);
    c.bezierCurveTo(168, 96, 208, 118, 216, 150);
    c.bezierCurveTo(246, 164, 276, 176, 280, 194);
    c.bezierCurveTo(280, 214, 236, 222, 212, 220);
    c.bezierCurveTo(200, 244, 206, 262, 210, 288);
    c.fill();
    c.fillStyle = "#2b1b14";
    c.beginPath();
    c.moveTo(140, 142);
    c.bezierCurveTo(96, 156, 88, 230, 108, 262);
    c.bezierCurveTo(140, 262, 168, 200, 160, 150);
    c.fill();
    c.fillStyle = "#0b0808";
    c.beginPath();
    c.ellipse(274, 188, 11, 9, 0.2, 0, 7);
    c.fill();
    c.beginPath();
    c.arc(203, 152, 5.5, 0, 7);
    c.fill();
    c.fillStyle = "#fff9";
    c.fillRect(203, 149, 2.5, 2.5);
    grain(w, h, 16);
  }
  function mandala(w, h) {
    c.fillStyle = "#96532f";
    c.fillRect(0, 0, w, h);
    c.strokeStyle = c.fillStyle = "#3d1f13";
    c.translate(w / 2, h / 2);
    for (const [r, n, q] of [
      [20, 8, 14],
      [44, 16, 17],
      [72, 24, 20],
      [104, 32, 22],
      [142, 40, 26],
      [182, 48, 28],
    ]) {
      c.lineWidth = 2;
      c.beginPath();
      c.arc(0, 0, r, 0, 7);
      c.stroke();
      for (let i = 0; i < n; i++) {
        c.save();
        c.rotate((i * 2 * Math.PI) / n);
        c.translate(0, -r);
        c.beginPath();
        c.moveTo(0, 0);
        c.bezierCurveTo(-q * 0.5, -q * 0.4, -q * 0.3, -q, 0, -q);
        c.bezierCurveTo(q * 0.3, -q, q * 0.5, -q * 0.4, 0, 0);
        i % 2 ? c.fill() : c.stroke();
        c.restore();
      }
    }
    c.lineWidth = 7;
    c.strokeRect(-w / 2 + 8, -h / 2 + 8, w - 16, h - 16);
  }
  function label(w, h) {
    c.fillStyle = "#101012";
    c.fillRect(0, 0, w, h);
    c.fillStyle = "#c9bfa9";
    c.beginPath();
    c.arc(w / 2, h / 2, w / 2 - 1, 0, 7);
    c.fill();
    c.fillStyle = "#1d1c1b";
    c.beginPath();
    c.arc(w / 2, h / 2, w / 2 - 6, 0, 7);
    c.fill();
    c.fillStyle = "#c9bfa9";
    c.textAlign = "center";
    c.font = "bold 15px Georgia, serif";
    c.fillText("SIDE A", w / 2, 42);
    for (let i = 0; i < 5; i++)
      c.fillRect(w / 2 - 28 + 4 * (i % 2), 88 + i * 7, 56 - 8 * (i % 2), 2);
    c.beginPath();
    c.arc(w / 2, h / 2, 4, 0, 7);
    c.fill();
  }
  function deck(w, h) {
    c.fillStyle = "#24453f";
    c.fillRect(0, 0, w, h);
    c.strokeStyle = "#b9d6c8";
    c.lineWidth = 2;
    c.strokeRect(5, 5, w - 10, h - 10);
    c.translate(w / 2, h / 2);
    for (let i = 0; i < 18; i++) {
      c.rotate(Math.PI / 9);
      c.beginPath();
      c.ellipse(18, 0, 18, 7, 0, 0, 7);
      c.stroke();
    }
  }
  function keypad(w, h) {
    c.fillStyle = "#e7e6e1";
    c.fillRect(0, 0, w, h);
    c.fillStyle = "#15171a";
    c.fillRect(34, 12, 72, 28);
    c.fillStyle = "#cfe7e2";
    c.font = "bold 20px monospace";
    c.textAlign = "center";
    c.fillText("11:54", w / 2, 33);
    for (let j = 0; j < 8; j++)
      for (let i = 0; i < 3; i++) {
        c.fillStyle = j < 3 ? "#d3d5d6" : "#c9ccce";
        c.fillRect(16 + i * 38, 54 + j * 19, 32, 14);
        c.fillStyle = "#7b8084";
        c.fillRect(24 + i * 38, 60 + j * 19, 16, 2);
      }
  }
  function grain(w, h, amount) {
    for (let i = 0; i < w * h * 0.16; i++) {
      const v = random() > 0.5 ? 255 : 0;
      c.fillStyle = `rgba(${v},${v},${v},${(amount / 255) * random()})`;
      c.fillRect(random() * w, random() * h, 1.6, 1.6);
    }
  }
}

function vinyl() {
  // Four by four stone-look tiles with soft veining and shallow joints.
  const n = 1024,
    c = canvas(n),
    im = c.createImageData(n, n);
  const cloud = noise(n, 6, 6, 0.6),
    vein = noise(n, 9, 5, 0.6);
  const tone = Array.from({ length: 16 }, () => between(-0.07, 0.07));
  for (let y = 0; y < n; y++)
    for (let x = 0; x < n; x++) {
      const p = 4 * (y * n + x),
        t = tone[(y >> 8) * 4 + (x >> 8)];
      const edge = Math.min(x % 256, 255 - (x % 256), y % 256, 255 - (y % 256));
      const crack = Math.max(0, 1 - Math.abs(vein[y * n + x] - 0.5) * 26);
      const v =
        0.86 +
        t +
        0.75 * (cloud[y * n + x] - 0.5) -
        0.12 * crack -
        0.16 * Math.exp(-edge / 1.6);
      [178, 163, 141].forEach((q, k) => (im.data[p + k] = q * v));
      im.data[p + 3] = 255;
    }
  c.putImageData(im, 0, 0);
  return c;
}
const plaster = () => {
  // Orange peel: rounded spatter over a broad trowel swell.
  const n = 512,
    fine = noise(n, 40, 2, 0.4),
    broad = noise(n, 5, 3);
  const height = fine.map(
    (t, i) => Math.max(0, t - 0.44) * 1.7 + broad[i] * 0.5,
  );
  return relief(
    n,
    height,
    2.6,
    height.map((_, i) => 128 + 14 * (broad[i] - 0.5)),
  );
};
const webp = (c, q) => c.canvas.toDataURL("image/webp", q).split(",")[1];
export const maps = {
  oak: async () => ({
    "oak.webp": webp(await scanColor("oak_veneer_01", 768), 0.66),
    "oak-d.webp": webp(await scanDetail("oak_veneer_01", 512), 0.5),
  }),
  ashgrain: async () => ({
    "ashgrain-d.webp": webp(
      await scanDetail("black_oak_veneer", 768, { gain: 1.4 }),
      0.6,
    ),
  }),
  weave: async () => ({
    "weave-d.webp": webp(
      await scanDetail("rough_linen", 512, { gain: 1.2 }),
      0.6,
    ),
  }),
  leather: async () => ({
    "leather-d.webp": webp(await scanDetail("leather_white", 512), 0.6),
  }),
  plaster: () => ({ "plaster-d.webp": webp(plaster(), 0.7) }),
  vinyl: () => ({ "vinyl.webp": webp(vinyl(), 0.6) }),
  art: () => ({ "art.webp": webp(art(), 0.8) }),
};
window.maps = maps;
window.make = async (name) => {
  seed = 71;
  return maps[name]();
};
