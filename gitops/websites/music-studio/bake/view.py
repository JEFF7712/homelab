"""Grade one CC0 rooftop panorama into the view by day and by night.

python bake/view.py sunset_jhbcentral_4k.hdr OUT   (needs numpy, scipy, OpenCV)

It stands in for the real view, which would give away where the flat is. Both
images span 270 degrees of bearing and -38 to 32 degrees of elevation in equal
steps, so surfaces.js can look rays up directly.
"""

import sys
from pathlib import Path

import cv2
import numpy as np
from scipy import ndimage

source, out = Path(sys.argv[1]), Path(sys.argv[2])
rng = np.random.default_rng(3)
pano = cv2.imread(str(source), cv2.IMREAD_ANYDEPTH | cv2.IMREAD_COLOR)[..., ::-1]
H, W = pano.shape[:2]
top, bottom = int((0.5 - 32 / 180) * H), int((0.5 + 38 / 180) * H)
span = int(W * 270 / 360)
a = np.roll(pano, -int(W * 0.99), 1)[top:bottom, :span]
light = a @ np.array([0.2126, 0.7152, 0.0722], "f4")
horizon = int(32 / 70 * a.shape[0])

# Sky: the bright, connected region hanging from the top edge.
smooth = cv2.GaussianBlur(light, (0, 0), 1.0)
bright = smooth > 0.42 * np.median(smooth[: horizon // 2])
bright[horizon + 14 :] = False
labels, _ = ndimage.label(bright)
keep = np.unique(labels[0])
sky = np.isin(labels, keep[keep > 0])
sky = ndimage.binary_closing(sky, iterations=2) | (labels < 0)
soft = cv2.GaussianBlur(sky.astype("f4"), (0, 0), 0.8)[..., None]
y = np.linspace(32, -38, a.shape[0])[:, None, None]


def save(name, image, quality):
    path = out / f"{name}.webp"
    cv2.imwrite(
        str(path),
        np.clip(image[..., ::-1] * 255, 0, 255).astype("u1"),
        [cv2.IMWRITE_WEBP_QUALITY, quality],
    )
    print(path.name, image.shape, path.stat().st_size)


# Day: neutral winter light on the city, a pale blue sky, haze with distance.
city = a / a[~sky].mean((0,)) * np.array([0.30, 0.285, 0.27])
city = city / (1 + 0.35 * city)
city = city * 0.9 + np.array([0.66, 0.70, 0.75]) * 0.1 * np.exp(
    -np.clip(-y - 4, 0, 40) / 12
)
clouds = light[..., None] / cv2.GaussianBlur(light, (0, 0), 60)[..., None]
blue = (
    np.array([0.80, 0.87, 0.95])
    + (np.array([0.36, 0.55, 0.86]) - np.array([0.80, 0.87, 0.95]))
    * np.clip(y / 34, 0, 1) ** 0.7
)
day = city * (1 - soft) + np.clip(blue * (0.65 + 0.35 * clouds), 0, 1) * soft
save("view-day", np.clip(day, 0, 1) ** (1 / 2.2), 66)

# Night: the same city under a street glow, with its own windows lit.
base = a / a[~sky].mean((0,)) * np.array([0.0085, 0.0095, 0.0155])
glow = np.exp(-np.abs(y + 9) / 9) * np.array([0.050, 0.027, 0.011])
night = base + base.mean(-1, keepdims=True) * glow * 26
gradient = np.array([0.006, 0.009, 0.022]) + np.array([0.034, 0.022, 0.020]) * np.exp(
    -np.clip(y, 0, 40) / 9
)
night = night * (1 - soft) + gradient * (0.75 + 0.25 * clouds) * soft
# Panes are small, upright, and darker than the wall around them.
wall = np.median(light[~sky])
local = cv2.GaussianBlur(light, (0, 0), 5)
panes = (light < 0.80 * local) & ~ndimage.binary_dilation(sky, iterations=3)
panes[: horizon - 90] = panes[horizon + 190 :] = False
labels, count = ndimage.label(panes)
for i, box in enumerate(ndimage.find_objects(labels), 1):
    h, w = box[0].stop - box[0].start, box[1].stop - box[1].start
    area = int((labels[box] == i).sum())
    if not (2 <= h <= 22 and 2 <= w <= 20 and area > 0.5 * h * w):
        continue
    # Pale roofs have dark seams, not windows.
    if local[box].mean() > 1.25 * wall or rng.random() > 0.3:
        continue
    warm = rng.random()
    tint = (
        np.array([1.0, 0.62, 0.28])
        if warm < 0.72
        else np.array([0.85, 0.92, 1.0])
        if warm < 0.93
        else np.array([0.5, 0.65, 1.0])
    )
    night[box][labels[box] == i] = tint * rng.uniform(0.16, 0.95) ** 1.3
halo = cv2.GaussianBlur(np.clip(night - 0.12, 0, 1).astype("f4"), (0, 0), 3)
save("view-night", np.clip(night + 0.45 * halo, 0, 1) ** (1 / 2.2), 66)
