"""Encode the traced layers and zip everything the page needs.

blender -b --factory-startup --python-exit-code 1 --python bake/pack.py -- WORK MAPS
writes assets/room.zip from WORK/light, MAPS (see maps.mjs) and room.mesh.gz.
OIDN names the oidnDenoise program of Open Image Denoise.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from lamps import LAYERS

args = sys.argv[sys.argv.index("--") + 1 :]
work, maps = Path(args[0]), Path(args[1])
site = Path(__file__).resolve().parent.parent
light = work / "light"
STRIPS = LAYERS[:12]
# Atlas edge per target: how direct light is blocked, then bounced light.
SIZES = {"furniture": (2048, 1024), "shell": (1024, 384)}


def halve(a, size):
    while a.shape[0] > size and a.shape[0] % 2 == 0 and a.shape[0] // 2 >= size:
        a = (a[::2, ::2] + a[1::2, ::2] + a[::2, 1::2] + a[1::2, 1::2]) / 4
    if a.shape[0] != size:
        # Bilinear for the odd ratio (1024 to 768).
        t = (np.arange(size) + 0.5) * a.shape[0] / size - 0.5
        i = np.clip(np.floor(t).astype(int), 0, a.shape[0] - 2)
        f = (t - i)[:, None, None]
        a = a[i] * (1 - f) + a[i + 1] * f
        f = (t - i)[None, :, None]
        a = a[:, i] * (1 - f) + a[:, i + 1] * f
    return a


def flood(a, mask):
    """Fill between charts from ever coarser averages. No seams when the
    page filters, and nothing sharp for the encoder to spend bytes on."""
    levels = [(a * mask[..., None], mask.astype("f4"))]
    while levels[-1][0].shape[0] > 1 and levels[-1][0].shape[0] % 2 == 0:
        c, w = levels[-1]
        levels.append(
            tuple(
                t[::2, ::2] + t[1::2, ::2] + t[::2, 1::2] + t[1::2, 1::2]
                for t in (c, w)
            )
        )
    c, w = levels[-1]
    fill = np.broadcast_to(c.sum((0, 1)) / max(1e-6, w.sum()), c.shape)
    for c, w in reversed(levels):
        if fill.shape[0] != c.shape[0]:
            fill = fill.repeat(2, 0).repeat(2, 1)
        k = np.clip(w, 0, 1)[..., None]
        fill = np.where(
            w[..., None] > 1e-6, c / np.maximum(w, 1e-6)[..., None], 0
        ) * k + fill * (1 - k)
    return fill


def denoise(a):
    """Open Image Denoise, with its light map network."""
    h, w = a.shape[:2]
    rgb = np.repeat(a, 3, 2) if a.shape[2] == 1 else a
    source, result = work / "noisy.pfm", work / "clean.pfm"
    with source.open("wb") as f:
        f.write(f"PF\n{w} {h}\n-1.0\n".encode())
        rgb.astype("<f4").tofile(f)
    subprocess.run(
        [os.environ["OIDN"], "-f", "RTLightmap", "--hdr", source, "-o", result],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    clean = np.frombuffer(result.read_bytes()[-w * h * 12 :], "<f4").reshape(h, w, 3)
    return clean[..., :1] if a.shape[2] == 1 else clean


def webp(name, a, quality):
    h, w = a.shape[:2]
    if a.ndim == 2 or a.shape[2] == 1:
        a = np.repeat(a.reshape(h, w, 1), 3, 2)
    image = bpy.data.images.new("out", w, h, alpha=False)
    image.colorspace_settings.name = "Non-Color"
    rgba = np.concatenate([a, np.ones((h, w, 1), a.dtype)], 2).astype("f4")
    image.pixels.foreach_set(rgba.ravel())
    image.file_format = "WEBP"
    path = work / "encoded" / (name + ".webp")
    path.parent.mkdir(exist_ok=True)
    image.save(filepath=str(path), quality=quality)
    bpy.data.images.remove(image)
    return path.read_bytes()


files = {}
scales = {}
for target, (sharp, soft) in SIZES.items():
    mask = np.load(light / f"surface-{target}-2048.npz")["mask"].astype("f4")[..., None]
    fine = np.load(light / f"surface-{target}-1024.npz")["mask"].astype("f4")[..., None]

    def shrink(a, m, size):
        small = halve(m, size)
        return flood(halve(a * m, size) / np.maximum(small, 1e-4), small[..., 0] > 0.02)

    for name in LAYERS:
        z = np.load(light / f"{target}-{name}.npz")
        if name in STRIPS:
            # Divide after cleaning both. Surfaces that face away from the
            # strip get no direct light, so their share is free to fill in.
            open_ = z["open"][..., None]
            facing = mask * (open_ > 2e-5)
            share = np.clip(z["direct"][..., None] / np.maximum(open_, 2e-5), 0, 1.5)
            share = np.clip(denoise(flood(share * facing, facing[..., 0])), 0, 1)
            seen = shrink(share, facing, sharp)
            files[f"{target}-{name}-seen.webp"] = webp(
                f"{target}-{name}-seen", seen, 60
            )
        whole = z["light"]
        big = whole.shape[0] == 2048
        cover = mask if big else fine
        whole = denoise(flood(whole * cover, cover[..., 0]))
        whole = shrink(whole, cover, 1024 if big else soft)
        top = float(np.percentile(whole, 99.95))
        scales[f"{target}-{name}"] = round(top, 7)
        files[f"{target}-{name}.webp"] = webp(
            f"{target}-{name}", np.sqrt(np.clip(whole / top, 0, 1)), 84
        )
seen = sum(len(v) for k, v in files.items() if "seen" in k)
print("blocked", seen, "bounced", sum(map(len, files.values())) - seen)
for path in sorted(maps.glob("*.webp")):
    files[path.name] = path.read_bytes()
files["light.json"] = json.dumps(
    {"layers": LAYERS, "strips": STRIPS, "sizes": SIZES, "scales": scales},
    separators=(",", ":"),
).encode()
files["room.mesh"] = (work / "room.mesh.gz").read_bytes()
(site / "assets").mkdir(exist_ok=True)
with ZipFile(site / "assets/room.zip", "w", ZIP_STORED) as archive:
    for name in sorted(files):
        archive.writestr(ZipInfo(name), files[name])
print("room.zip", (site / "assets/room.zip").stat().st_size)
