"""Cut the room's own materials out of its photos.

python bake/photos.py PHOTOS OUT [name...]   (needs numpy, scipy and OpenCV)

PHOTOS holds the full-size JPEG previews of the iPhone shots, which stay
private: only these flattened swatches are published. Floors and the rug are
seen at an angle. Their planes are solved from the known lens and from lines
that are parallel or square in the room, then resampled from straight above.
Each swatch loses its shading, is cut to repeat without a seam, and becomes a
colour map or a grey detail strip (normal x, normal y, value; see draw.js).
"""

import sys
from pathlib import Path

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter
from scipy.optimize import least_squares

photos, out = Path(sys.argv[1]), Path(sys.argv[2])
only = sys.argv[3:]
# All shots use the 24 mm-equivalent camera, 8064 x 6048 pixels.
FOCAL = 24 / 43.267 * 10080
CENTRE = np.array([4032.0, 3024.0])
rng = np.random.default_rng(5)


def photo(number):
    return cv2.imread(str(photos / f"IMG_{number}.jpg"))


class Plane:
    """A flat surface seen by the camera, in units of the camera's distance."""

    def __init__(self, across, along, start):
        def error(x):
            turn = cv2.Rodrigues(x)[0]
            parts = []
            for lines, k in ((across, 0), (along, 1)):
                for line in lines:
                    q = self.project(line, turn)[:, k]
                    parts += list(q - q.mean())
            return np.array(parts)

        self.turn = cv2.Rodrigues(least_squares(error, np.array(start), x_scale=0.1).x)[
            0
        ]

    @staticmethod
    def project(points, turn):
        p = np.asarray(points, float)
        rays = np.c_[(p - CENTRE) / FOCAL, np.ones(len(p))] @ turn
        return rays[:, :2] / rays[:, 2:]

    def cut(self, image, a, b, width, height):
        """Resample the rectangle from corner a to corner b."""
        frame = np.array(
            [
                [(b[0] - a[0]) / width, 0, a[0]],
                [0, (b[1] - a[1]) / height, a[1]],
                [0, 0, 1],
            ]
        )
        lens = np.array([[FOCAL, 0, CENTRE[0]], [0, FOCAL, CENTRE[1]], [0, 0, 1]])
        return cv2.warpPerspective(
            image,
            lens @ self.turn @ frame,
            (width, height),
            flags=cv2.INTER_CUBIC | cv2.WARP_INVERSE_MAP,
        )


def flatten(image, reach, strength=1.0):
    """Divide out slow changes of light and tint."""
    a = image.astype("f4") + 1
    slow = cv2.GaussianBlur(a, (0, 0), reach, borderType=cv2.BORDER_REFLECT)
    level = slow.mean((0, 1))
    return np.clip(a * (level / slow) ** strength, 0, 255)


def seamless(a, over, axis):
    """Lap the far end over the near one along the least visible cut."""
    a = a if axis else a.swapaxes(0, 1)
    n = a.shape[1] - over
    head, tail = a[:, :over], a[:, n:]
    cost = ((head - tail) ** 2).sum(-1)
    path = cost.copy()
    for y in range(1, len(path)):
        up = np.pad(path[y - 1], 1, constant_values=np.inf)
        path[y] += np.minimum(np.minimum(up[:-2], up[1:-1]), up[2:])
    x = int(path[-1].argmin())
    cut = np.empty(len(path))
    for y in range(len(path) - 1, -1, -1):
        cut[y] = x
        if y:
            lo = max(0, x - 1)
            x = lo + int(path[y - 1][lo : x + 2].argmin())
    ramp = np.clip((np.arange(over)[None] - cut[:, None]) / 6 + 0.5, 0, 1)[..., None]
    tile = a[:, :n].copy()
    tile[:, :over] = tail * (1 - ramp) + head * ramp
    return tile if axis else tile.swapaxes(0, 1)


def join(a, b, over):
    """Lay b against the right edge of a, along the least visible cut."""
    both = np.concatenate([b, a], 1)
    # `seamless` laps the end of its input over the start.
    lapped = seamless(both, over, 1)
    return np.concatenate([lapped[:, b.shape[1] :], lapped[:, : b.shape[1]]], 1)


def tile(a, over=0.18):
    a = seamless(a, int(a.shape[1] * over), 1)
    return seamless(a, int(a.shape[0] * over), 0)


def grey(a):
    return a @ np.array([0.11, 0.59, 0.30], "f4")


def resize(a, w, h=None):
    return cv2.resize(a, (w, h or w), interpolation=cv2.INTER_AREA)


def save(name, a, quality):
    path = out / f"{name}.webp"
    cv2.imwrite(
        str(path), np.clip(a, 0, 255).astype("u1"), [cv2.IMWRITE_WEBP_QUALITY, quality]
    )
    print(path.name, path.stat().st_size)


def detail(name, value, slope, quality=62, height=None):
    """Light threads stand proud: take relief from the value itself."""
    value = value / value.mean()
    h = value if height is None else height
    h = gaussian_filter(h, 0.7, mode="wrap")
    nx = 128 - 127 * slope * (np.roll(h, -1, 1) - np.roll(h, 1, 1))
    ny = 128 + 127 * slope * (np.roll(h, -1, 0) - np.roll(h, 1, 0))
    save(name + "-d", np.concatenate([nx, ny, 128 * value]), quality)


def rug():
    """One repeat of the field and one of the border rebuild the whole rug."""
    plane = Plane(
        [[(7290, 4450), (8064, 4850)], [(3915, 5115), (4100, 5585)]],
        [[(3294, 4738), (7290, 4450)], [(3300, 5013), (7210, 4660)]],
        (1.74, -0.19, 0.25),
    )
    k = 1869  # pixels per camera height, twice the pattern grid below
    corner = np.array([-2.1345, -1.9205])
    flat = plane.cut(
        photo(9012), corner, corner + np.array([1900, 780]) * 2 / k, 3800, 1560
    )
    flat = flatten(flat, 260, 0.7)
    # Pattern repeats, measured on the flattened photo.
    field = flat[2 * 385 : 2 * 385 + 470 + 60, 2 * 1180 : 2 * 1180 + 976 + 90]
    field = seamless(seamless(field, 90, 1), 60, 0)
    # The far end lay in shade. Level the repeat against itself.
    slow = gaussian_filter(field, (55, 55, 0), mode="wrap")
    field = field * slow.mean((0, 1)) / slow
    edge = flat[2 * 2 : 2 * 182, 2 * 1180 : 2 * 1180 + 616 + 60]
    edge = seamless(edge, 60, 1)
    # Studio's rug: 3.02 x 2.12 m, u along the room.
    w, h, scale = 2048, 1440, 2048 / 3.02 * 0.757 / 976
    field = cv2.resize(
        field.transpose(1, 0, 2), None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA
    )
    edge = cv2.resize(edge, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    m = edge.shape[0]
    yy, xx = np.mgrid[0:h, 0:w]
    fh, fw = field.shape[:2]
    a = field[(yy - h // 2) % fh, (xx - w // 2) % fw]
    ew = edge.shape[1]
    depth = np.stack([yy, w - 1 - xx, h - 1 - yy, xx])
    side = depth.argmin(0)
    run = np.where(side % 2 == 0, xx - w // 2, yy - h // 2) % ew
    d = depth.min(0)
    a = np.where((d < m)[..., None], edge[np.minimum(d, m - 1), run], a)
    # The bound edge is plain navy.
    bind = np.clip((9 - d) / 2, 0, 1)[..., None]
    a = a * (1 - bind) + np.array([52, 38, 30]) * bind
    mid = a.mean((0, 1))
    save("rug", mid + (a - mid) * 1.18, 52)


def bricks():
    """The dining rug. Half of it shows; lay flipped copies to complete it."""
    plane = Plane(
        [[(650, 4868), (1400, 4765), (2130, 4635)], [(1230, 5600), (2420, 5400)]],
        [
            [(2520, 4222), (2750, 4490), (2985, 4762)],
            [(2130, 4635), (2420, 5400), (2690, 6020)],
        ],
        (1.9, 0.8, -0.8),
    )
    scale = 2585.08
    corner = np.array([0.94503, -0.45215])
    flat = plane.cut(
        photo(9018), corner, corner + np.array([1500, 1368]) / scale, 1500, 1368
    )
    # Square up the weave, which hangs a little askew in the photo.
    source = np.array([[560, 32], [1475, 8], [1470, 1172], [560, 1300]], "f4")
    target = np.array([[0, 0], [530, 0], [530, 705], [0, 705]], "f4")
    patch = cv2.warpPerspective(
        flat,
        cv2.getPerspectiveTransform(source, target),
        (530, 705),
        flags=cv2.INTER_AREA,
    )
    patch = flatten(patch, 190, 0.85)
    lap = 90
    rows = []
    for j in range(3):
        row = None
        for i in range(3):
            piece = patch[:: 1 - 2 * ((i + j) % 2), :: 1 - 2 * (j % 2 ^ (i == 1))]
            row = piece if row is None else join(row, piece, lap)
        rows.append(row)
    whole = rows[0]
    for row in rows[1:]:
        whole = join(whole.swapaxes(0, 1), row.swapaxes(0, 1), lap).swapaxes(0, 1)
    # Long side along u.
    whole = resize(whole[:1830, :1220], 1024, 1536).swapaxes(0, 1)
    save("bricks", whole, 56)


def laminate():
    """Cut the visible planks apart and lay them again in a new order."""
    plane = Plane(
        [
            [(3942, 5317), (4076, 5232)],
            [(4562, 5036), (4696, 4954)],
            [(4506, 6018), (4585, 5956)],
        ],
        [
            [(3601, 5448), (4383, 6018)],
            [(3769, 5347), (4579, 5962)],
            [(4071, 5227), (4596, 5559)],
            [(4205, 4922), (5194, 5503)],
        ],
        (1.74, 0.73, -0.61),
    )
    a = np.array([0.60246, -1.21172])
    flat = plane.cut(photo(9010), a, a + np.array([1700, 1984]) / 3117.13, 1700, 1984)
    # Seam at the left end, at the right end, and the clean stretch of each row.
    rows = [
        (365, 375, 500, 1450),
        (585, 605, 350, 1510),
        (812, 822, 250, 1600),
        (1012, 1052, 170, 1600),
        (1245, 1290, 390, 1600),
        (1478, 1518, 700, 1600),
        (1732, 1752, 890, 1600),
    ]
    size, count = 2048, 18
    strips = []
    for (l0, r0, x0, x1), (l1, r1, *_) in zip(
        rows, [*rows[1:], (1950, 1965)], strict=True
    ):
        ends = [
            (l0 + (r0 - l0) * x / 1700, l1 + (r1 - l1) * x / 1700) for x in (x0, x1)
        ]
        src = np.array(
            [
                [x0, ends[0][0] + 3],
                [x1, ends[1][0] + 3],
                [x1, ends[1][1] - 3],
                [x0, ends[0][1] - 3],
            ],
            "f4",
        )
        w, h = int((x1 - x0) * 1.02), 114
        dst = np.array([[0, 0], [w, 0], [w, h], [0, h]], "f4")
        strip = cv2.warpPerspective(
            flat, cv2.getPerspectiveTransform(src, dst), (w, h), flags=cv2.INTER_AREA
        )
        # Even out the light along a plank, but keep planks different.
        slow = cv2.GaussianBlur(
            strip.astype("f4"), (0, 0), 170, borderType=cv2.BORDER_REFLECT
        )
        strips.append(strip * (slow.mean((0, 1)) / slow) ** 0.8)
    tone = np.mean([s.mean((0, 1)) for s in strips], 0)
    strips = [s * (tone / s.mean((0, 1))) ** 0.55 for s in strips]
    floor = np.zeros((size, size, 3), "f4")
    order = []
    for j in range(count):
        y0, y1 = round(j * size / count), round((j + 1) * size / count)
        x = start = int(rng.integers(0, size))
        while x < start + size:
            if not order:
                order = list(rng.permutation(len(strips) * 4))
            pick = order.pop()
            s = strips[pick % len(strips)]
            s = s[
                :: 1 - 2 * (pick // len(strips) % 2),
                :: 1 - 2 * (pick // len(strips) // 2),
            ]
            s = cv2.resize(s, (s.shape[1], y1 - y0), interpolation=cv2.INTER_AREA)
            left = start + size - x
            n = (
                left
                if left < s.shape[1] + 260
                else int(min(s.shape[1], rng.integers(560, 1300)))
            )
            if n > s.shape[1]:
                s = np.concatenate([s, s[:, ::-1]], 1)
            piece = s[:, :n] * rng.uniform(0.9, 1.1)
            # Bevelled butt joint and long seam.
            piece[:, :2] *= 0.62
            piece[:2] *= 0.66
            piece[2:4] *= 1.06
            floor[y0:y1, np.arange(x, x + n) % size] = piece
            x += n
    save("laminate", floor, 60)
    detail("laminate", resize(grey(floor), 1024), 0.35, 45)


def cloth():
    # The couch's velour, with its woven pin-dots.
    a = flatten(photo(9012)[4960:5480, 1960:2480], 60)
    detail("velour", resize(grey(tile(a, 0.22)), 512), 1.0)
    # Chenille throw.
    a = flatten(photo(9017)[4200:4900, 3180:3880], 50)
    detail("chenille", resize(grey(tile(a)), 768), 1.0, 55)
    # Wide-wale corduroy, 11 mm to a rib as measured on the pillows.
    x = np.arange(512) / 512 * 16
    rib = np.abs(np.sin(np.pi * x)) ** 0.55
    wobble = gaussian_filter(rng.normal(0, 1, (512, 512)).astype("f4"), 9, mode="wrap")
    fuzz = gaussian_filter(rng.normal(0, 1, (512, 512)).astype("f4"), 1.2, mode="wrap")
    height = rib[None] + 0.5 * wobble + 0.13 * fuzz
    detail(
        "cord",
        (0.42 + 0.72 * rib[None] + 0.12 * fuzz).astype("f4"),
        0.9,
        62,
        (height * 0.5).astype("f4"),
    )


def wood():
    # Zebra-striped pedestal, mirrored end to end so its stripes stay whole.
    a = flatten(photo(9016)[5180:5520, 3970:5150], 120, 0.8)
    a = seamless(np.concatenate([a, a[::-1]]), 200, 1)
    save("zebra", resize(a, 1024, 768), 62)


for make in (rug, bricks, laminate, cloth, wood):
    if not only or make.__name__ in only:
        make()
