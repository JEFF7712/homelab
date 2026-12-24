"""Model the furnished room in Blender from hand measurements and photos.

blender -b --factory-startup --python-exit-code 1 --python bake/model.py -- WORK
writes WORK/room.blend: the furnishings, with metre UVs and named finishes.
The private RoomPlan scan supplies only the bare shell (see light.py).
"""

import json
import sys
from math import cos, pi, sin, sqrt
from pathlib import Path

import bpy
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import itertools

import kit
from kit import (
    at,
    ball,
    bl,
    box,
    card,
    cushion,
    cut,
    cyl,
    emit,
    lathe,
    material,
    pillow,
    proxy_box,
    settle,
    smooth_path,
    surface,
    tube,
)

bpy.ops.wm.read_factory_settings(use_empty=True)
work = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
kit.CACHE = work / "cache"
kit.CACHE.mkdir(exist_ok=True)
rng = np.random.default_rng(12)

# Finishes. `map` names a packed texture, `tile` its size in metres.
for name, color, rough, extra in [
    ("wall", 0xDCD4C8, 0.86, {"map": "plaster", "tile": 0.7, "relief": 0.16}),
    ("ceiling", 0xE2DCD2, 0.93, {"map": "plaster", "tile": 0.55, "relief": 0.22}),
    ("floor", 0x8C6748, 0.3, {"map": "laminate", "tile": 2.07, "relief": 0.5}),
    ("tile", 0xA79A87, 0.42, {"map": "vinyl", "tile": 1.22, "relief": 0.5}),
    (
        "rug",
        0x70727B,
        0.97,
        {
            "map": "rug",
            "fit": [3.02, 2.12],
            "detail": "chenille",
            "tile": 0.22,
            "relief": 0.7,
            "sheen": 0.35,
        },
    ),
    (
        "bricks",
        0x936A45,
        0.97,
        {
            "map": "bricks",
            "fit": [1.83, 1.22],
            "detail": "chenille",
            "tile": 0.22,
            "relief": 0.9,
            "sheen": 0.35,
        },
    ),
    (
        "teal",
        0x1E4749,
        0.84,
        {"map": "velour", "tile": 0.156, "relief": 1.0, "sheen": 0.9},
    ),
    (
        "grey",
        0x868892,
        0.92,
        {"map": "weave", "tile": 0.2, "relief": 1.1, "sheen": 0.4},
    ),
    (
        "rust",
        0xB63E17,
        0.88,
        {"map": "cord", "tile": 0.176, "relief": 1.3, "sheen": 0.7},
    ),
    (
        "throw",
        0xBE7355,
        0.95,
        {"map": "chenille", "tile": 0.19, "relief": 1.0, "sheen": 0.6},
    ),
    ("cream", 0xE0D2B8, 0.5, {"map": "leather", "tile": 0.4, "relief": 0.35}),
    ("ebony", 0x1D1C1F, 0.42, {"map": "ashgrain", "tile": 0.9, "relief": 0.9}),
    ("oak", 0xA9683A, 0.36, {"map": "oak", "tile": 1.0, "relief": 0.4, "turn": True}),
    ("elm", 0x8E6343, 0.45, {"map": "zebra", "tile": [0.41, 0.283], "turn": True}),
    (
        "bronze",
        0x6A5030,
        0.38,
        {"map": "ashgrain", "tile": 0.8, "relief": 0.5, "metal": 0.35},
    ),
    ("black", 0x17171A, 0.45, {}),
    ("matte", 0x222226, 0.8, {}),
    ("yellow", 0xD9A62A, 0.5, {}),
    ("gloss", 0x0A0B0E, 0.07, {}),
    ("trim", 0xE4DFD5, 0.5, {}),
    ("almond", 0xCFC4A9, 0.45, {}),
    ("blind", 0xE9E4D8, 0.55, {}),
    ("nickel", 0xB9B5AC, 0.28, {"metal": 1}),
    ("steel", 0xB4B6B8, 0.32, {"metal": 0.72}),
    ("brass", 0xD6A848, 0.22, {"metal": 1}),
    ("porcelain", 0xE9E6DF, 0.18, {}),
    ("appliance", 0xE6E5E0, 0.25, {}),
    ("laminate", 0xC3B399, 0.36, {"map": "plaster", "tile": 0.16, "relief": 0.12}),
    ("terracotta", 0xB8694A, 0.85, {"map": "plaster", "tile": 0.3, "relief": 0.6}),
    ("soil", 0x2E211B, 1.0, {}),
    ("leaf", 0x46603A, 0.5, {}),
    ("ivy", 0x2F5A2C, 0.5, {}),
    ("lime", 0x66793A, 0.5, {}),
    ("leather", 0xA85F36, 0.5, {"map": "leather", "tile": 0.5, "relief": 0.6}),
    ("birch", 0xD6B27F, 0.5, {"map": "oak", "tile": 0.6, "relief": 0.2, "turn": True}),
    (
        "curtain",
        0x9A3F2A,
        0.9,
        {"map": "weave", "tile": 0.25, "relief": 0.4, "sheen": 0.4},
    ),
    ("vinyl", 0x101013, 0.24, {}),
    ("red", 0xB0202A, 0.45, {}),
    ("green", 0x7E9A48, 0.9, {"map": "weave", "tile": 0.16, "relief": 1}),
    ("check", 0x6B635C, 0.9, {"map": "weave", "tile": 0.16, "relief": 1}),
    ("sage", 0x7FA9A0, 0.3, {}),
    ("paper", 0xDDD8CC, 0.8, {}),
    ("print", 0xFFFFFF, 0.42, {"map": "art"}),
    (
        "shade",
        0xE9E1D2,
        0.9,
        {"map": "weave", "tile": 0.3, "relief": 0.5, "glow": "lamp"},
    ),
    ("tulip", 0xF1ECE2, 0.35, {"glow": "tulip"}),
    ("neon", 0xE6E4EA, 0.4, {"glow": "sign"}),
    ("milk", 0xE7E3D6, 0.3, {}),
    ("smoke", 0x0B0D10, 0.05, {"glass": 0.62}),
    ("clear", 0xBFD0CC, 0.06, {"glass": 0.16}),
    ("aluminium", 0xB4B7BB, 0.3, {"metal": 1}),
    ("cable", 0x141416, 0.5, {}),
    ("ivory", 0xDAD4C6, 0.5, {}),
    ("kraft", 0xA9825A, 0.85, {"map": "plaster", "tile": 0.3, "relief": 0.3}),
    ("mat", 0x7E7A72, 0.9, {"map": "plaster", "tile": 0.12, "relief": 1.2}),
    (
        "stain",
        0x70452A,
        0.4,
        {"map": "oak", "tile": 1.0, "relief": 0.4, "turn": True},
    ),
    ("blue", 0x2C5AA0, 0.4, {}),
]:
    material(name, color, rough, **extra)

ART = 1024


def art(x, y, w, h):
    return (x / ART, 1 - (y + h) / ART, (x + w) / ART, 1 - y / ART)


# --- Soft furniture -----------------------------------------------------------


def sofa():
    """The deep teal three-seater under the bars, facing the windows (-z)."""
    with at(-3.68, 0, 1.175, yaw=pi):
        # Local frame: +z is the front.
        box("teal", (0, 0.2, 0.02), (2.0, 0.34, 0.86), 0.03, 4, grain="x")
        box("teal", (0, 0.5, -0.36), (2.0, 0.56, 0.2), 0.07, 5, grain="x")
        for x in (-0.62, 0, 0.62):
            cushion(
                "teal",
                (x, 0.445, 0.115),
                (0.635, 0.205, 0.80),
                seed=int(x * 10) + 20,
                step=0.036,
                corner=0.07,
                shrink=-0.1,
                bend=0.4,
                welt=((4, 5), "teal", 0.003),
            )
            cushion(
                "teal",
                (x * 1.01, 0.70, -0.2),
                (0.66, 0.50, 0.33),
                seed=int(x * 10) + 40,
                step=0.021,
                corner=0.12,
                shrink=-0.27,
                pressure=1.15,
                bend=0.05,
                stiff=10,
                gravity=0.9,
                pitch=-0.24,
                frames=26,
                post=1,
            )
        for s in (-1, 1):
            # Rolled arm: an upholstered slab under a soft roll.
            box("teal", (s * 1.03, 0.27, 0.0), (0.17, 0.5, 0.93), 0.035, 4, grain="z")
            cushion(
                "teal",
                (s * 1.035, 0.545, 0.015),
                (0.235, 0.18, 0.97),
                seed=60 + s,
                step=0.035,
                corner=0.088,
                shrink=-0.03,
            )
            for z in (-0.38, 0.38):
                box("black", (s * 0.95, 0.018, z), (0.06, 0.036, 0.06), 0.004)


def sectional():
    """Grey L: a chaise-like corner under the windows, its return along x."""
    # Bases sit almost on the floor.
    box("grey", (-2.98, 0.17, -1.76), (1.0, 0.27, 0.98), 0.055, 5, grain="x")
    box("grey", (-1.955, 0.17, -0.985), (1.03, 0.27, 2.53), 0.055, 5, grain="z")
    box("grey", (-2.44, 0.42, -2.175), (1.9, 0.62, 0.15), 0.05, 4, grain="x")
    box("grey", (-1.515, 0.42, -0.98), (0.15, 0.62, 2.5), 0.05, 4, grain="z")
    # End arm nearest the walkway.
    box("grey", (-1.95, 0.335, 0.265), (1.03, 0.56, 0.16), 0.05, 5, grain="x")
    seats = [
        ((-2.985, 0.395, -1.68), (1.0, 0.205, 1.0), 1),
        ((-2.05, 0.395, -1.66), (0.86, 0.2, 0.84), 2),
        ((-2.02, 0.395, -0.82), (0.9, 0.2, 0.80), 3),
        ((-2.02, 0.395, -0.155), (0.9, 0.2, 0.62), 4),
    ]
    for c, size, seed in seats:
        cushion(
            "grey",
            c,
            size,
            seed=seed,
            step=0.046,
            corner=0.085,
            shrink=-0.025,
            pressure=2.6,
            bend=1.2,
            name="Seat",
            welt=((4, 5), "grey", 0.0022),
        )
    for x, w, seed, lean in [(-2.98, 0.86, 7, -0.22), (-2.08, 0.9, 8, -0.2)]:
        cushion(
            "grey",
            (x, 0.715, -2.01),
            (w, 0.47, 0.235),
            seed=seed,
            step=0.04,
            corner=0.1,
            shrink=-0.08,
            pressure=2.4,
            bend=0.5,
            pitch=lean,
            name="Back",
            welt=((2, 3), "grey", 0.0022),
        )
    for z, w, seed in [(-1.52, 0.72, 9), (-0.82, 0.74, 10), (-0.12, 0.68, 11)]:
        cushion(
            "grey",
            (-1.68, 0.715, z),
            (w, 0.47, 0.235),
            seed=seed,
            step=0.04,
            corner=0.1,
            shrink=-0.08,
            pressure=2.4,
            bend=0.5,
            yaw=-pi / 2,
            pitch=-0.2,
            name="Back",
            welt=((2, 3), "grey", 0.0022),
        )
    for x, z in [
        (-3.4, -1.36),
        (-2.44, 0.2),
        (-1.5, 0.2),
        (-3.4, -2.15),
        (-1.5, -2.15),
    ]:
        cyl("black", (x, 0.02, z), 0.024, 0.04, 12)
    # Corduroy pair leaning in the corner.
    pillow(
        "rust",
        (-2.79, 0.665, -1.80),
        0.47,
        0.47,
        0.2,
        1,
        pitch=-0.42,
        roll=0.62,
        yaw=0.2,
    )
    pillow(
        "rust",
        (-2.40, 0.65, -1.72),
        0.46,
        0.46,
        0.2,
        2,
        pitch=-0.55,
        roll=-0.5,
        yaw=-0.12,
    )


def throw():
    """A chenille blanket dropped over the return's back cushions."""
    # Collide with the couch itself, plus the sideboard that stops the back
    # hem from swinging out.
    couch = [
        ob
        for ob in bpy.data.objects
        if ob.get("part") == "sectional"
        and ob.name[:4] in ("Back", "Seat", "Box.", "Box")
    ]
    colliders = []
    for ob in couch:
        copy = bpy.data.objects.new("proxy", ob.data.copy())
        copy.data.transform(ob.matrix_world)
        bpy.context.scene.collection.objects.link(copy)
        colliders.append(copy)
    colliders.append(proxy_box((-1.17, 0.45, -0.67), (0.42, 0.9, 1.65), 0.01))
    w, l = 1.12, 1.18
    nu, nv = 62, 66
    verts, faces, uvs = [], [], []
    for j in range(nv + 1):
        for i in range(nu + 1):
            u, v = i / nu, j / nv
            # Start as a tent over the ridge, slightly skewed.
            s = (v - 0.55) * l
            x = -1.60 + s * 0.93
            y = 1.16 - abs(s) * 0.5 + 0.012 * sin(9 * u * pi) * sin(5 * v * pi + 1)
            z = -1.13 + u * w + 0.05 * (v - 0.5)
            verts.append(bl((x, y, z)))
            uvs.append((u * w, v * l))
            if i and j:
                k = j * (nu + 1) + i
                faces.append((k - nu - 2, k - nu - 1, k, k - 1))
    mesh = bpy.data.meshes.new("Throw")
    mesh.from_pydata([tuple(v) for v in verts], [], faces)
    layer = mesh.uv_layers.new(name="metres").data
    for loop, l_ in zip(mesh.loops, layer):
        l_.uv = uvs[loop.vertex_index]
    settle(mesh, "throw", 70, colliders, mass=0.5, bend=0.35, stiff=12, post=1)
    for c in colliders:
        bpy.data.objects.remove(c)
    co = np.empty(len(mesh.vertices) * 3, "f4")
    mesh.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    emit("Throw", mesh, "throw", sharp=0)
    # Knotted fringe along the two short ends.
    for i in range(nu + 1):
        for row, inner in ((0, 1), (nv, nv - 1)):
            a, b = co[row * (nu + 1) + i], co[inner * (nu + 1) + i]
            d = (a - b) / max(1e-5, float(np.linalg.norm(a - b)))
            p = [
                a,
                a + d * 0.018 + (0, 0, -0.004),
                a + d * 0.03 + (*rng.normal(0, 0.004, 2), -0.022),
                a + d * 0.034 + (*rng.normal(0, 0.008, 2), -0.05),
            ]
            tube("throw", [(q[0], q[2], -q[1]) for q in p], 0.0034, 4, 1, name="Fringe")


def armchair():
    """Low swivel chair with channel-stitched cream upholstery."""
    with at(-3.92, 0, -1.66, yaw=0.12):

        def shell(w, length, thick):
            def fn(u, v):
                # A closed superellipse section swept along the profile.
                a = 2 * pi * u
                c, s = cos(a), sin(a)
                x = w / 2 * np.sign(c) * abs(c) ** 0.38
                t = thick / 2 * np.sign(s) * abs(s) ** 0.6
                edge = min(1.0, sqrt(max(0.0, 1 - abs(2 * v - 1) ** 9)))
                x *= (0.9 + 0.1 * sin(pi * v)) * (0.86 + 0.14 * edge)
                t *= edge
                rib = (
                    0.0045 * (abs(sin(x / w * pi * 11)) ** 0.5 - 0.6)
                    if abs(c) < 0.93
                    else 0
                )
                t += np.sign(s) * rib * edge
                return x, t, v * length

            return fn

        seat = shell(0.69, 0.6, 0.13)
        back = shell(0.65, 0.56, 0.11)

        def seat_at(u, v):
            x, t, s = seat(u, v)
            return (x, 0.435 + t + 0.035 * (2 * v - 1) ** 2 + 0.03 * v, -0.24 + s)

        def back_at(u, v):
            x, t, s = back(u, v)
            curve = 0.05 * (2 * v - 1) ** 2 + 0.11 * (abs(x) / 0.33) ** 2 * 0.35
            lean = 0.27
            y = 0.49 + s * cos(lean) + t * sin(lean)
            return (x, y, -0.23 - s * sin(lean) + t * cos(lean) + curve)

        surface("cream", seat_at, 88, 22, "Chair seat", close_u=True, sharp=60)
        surface("cream", back_at, 88, 22, "Chair back", close_u=True, sharp=60)
        box("black", (0, 0.374, 0.02), (0.3, 0.03, 0.26), 0.005)
        tube("black", [(0, 0.37, -0.12), (0, 0.4, -0.27), (0, 0.6, -0.355)], 0.017, 8)
        lathe(
            "black",
            (0, 0, 0),
            [(0.034, 0.045), (0.034, 0.2), (0.024, 0.205), (0.024, 0.365)],
            20,
        )
        for k in range(4):
            with at(yaw=k * pi / 2 + pi / 4):
                box("black", (0.16, 0.052, 0), (0.31, 0.03, 0.05), 0.008, roll=0.06)
                cyl("black", (0.3, 0.02, 0), 0.02, 0.04, 12)


# --- Casework and tables ------------------------------------------------------


def coffee_table():
    with at(-3.1, 0, -0.42):
        lathe(
            "ebony",
            (0, 0.45, 0),
            [
                (0.44, -0.014),
                (0.482, -0.013),
                (0.49, -0.006),
                (0.49, 0.008),
                (0.484, 0.014),
                (0.44, 0.0145),
            ],
            72,
            name="Coffee table",
            grain="x",
        )
        for k in range(4):
            a = k * pi / 2 + 0.6
            tube(
                "black",
                [
                    (0.27 * cos(a), 0.44, 0.27 * sin(a)),
                    (0.41 * cos(a), 0.0, 0.41 * sin(a)),
                ],
                lambda t: 0.021 - 0.006 * t,
                12,
                1,
            )
        lathe("matte", (0, 0.2, 0), [(0.335, -0.008), (0.342, 0), (0.335, 0.008)], 48)
        # Slotted wooden trivet, remote and a boxed deck of cards.
        with at(-0.2, 0.471, -0.17, yaw=0.5):
            lathe(
                "birch",
                (0, 0, 0),
                [(0.085, -0.006), (0.09, -0.003), (0.09, 0.004), (0.086, 0.007)],
                48,
                grain="x",
            )
            for i in range(5):
                box(
                    "matte",
                    (0, 0.0066, (i - 2) * 0.026),
                    (0.1 - 0.018 * abs(i - 2), 0.0012, 0.008),
                    0,
                )
        remote(0.12, 0.468, 0.22, 0.35)
        with at(0.3, 0.478, 0.02, yaw=-0.5):
            box("sage", (0, 0, 0), (0.092, 0.022, 0.066), 0.002)
            card(
                "print",
                (0, 0.0112, 0),
                0.088,
                0.062,
                art(880, 150, 140, 90),
                pitch=-pi / 2,
            )


def remote(x, y, z, yaw):
    with at(x, y, z, yaw=yaw):
        box("matte", (0, 0.008, 0), (0.17, 0.016, 0.042), 0.006, 3)
        for i in range(8):
            for j in range(3):
                cyl(
                    "black" if (i + j) % 5 else "red",
                    (-0.066 + i * 0.017, 0.0172, (j - 1) * 0.011),
                    0.0035,
                    0.002,
                    8,
                )


def tv_wall():
    x = -5.12
    box("matte", (x, 0.45, -0.92), (0.44, 0.022, 1.08), 0.003)
    for y in (0.055, 0.25):
        box("matte", (x, y, -0.92), (0.42, 0.02, 1.04), 0.002)
    for z in (-1.448, -0.392):
        box("matte", (x, 0.245, z), (0.44, 0.43, 0.024), 0.003)
        for dx in (-0.18, 0.18):
            cyl("black", (x + dx, 0.018, z), 0.022, 0.036, 14)
    box("matte", (-5.33, 0.245, -0.92), (0.012, 0.4, 1.04), 0)
    # Soundbar, console, a stack of cases and the subwoofer.
    box("matte", (-5.06, 0.488, -0.92), (0.1, 0.055, 0.86), 0.014, 4)
    box("black", (-5.07, 0.286, -0.68), (0.2, 0.05, 0.27), 0.006)
    box("gloss", (-4.968, 0.286, -0.68), (0.002, 0.03, 0.24), 0)
    for i, m in enumerate(["red", "yellow", "sage", "paper"]):
        box(
            m,
            (-5.02, 0.268 + i * 0.013, -1.12),
            (0.13, 0.012, 0.17),
            0.001,
            yaw=0.1 * (i % 2),
        )
    box("black", (-5.05, 0.13, -1.05), (0.19, 0.12, 0.3), 0.02, 4)
    ball("steel", (-4.95, 0.13, -1.12), (0.004, 0.035, 0.035))
    box("matte", (-5.14, 0.2, -1.6), (0.34, 0.38, 0.19), 0.012, 3)
    lathe(
        "black",
        (-4.968, 0.13, -1.6),
        [(0.045, 0), (0.05, 0.004), (0.04, 0.005), (0.03, -0.02)],
        28,
        roll=-pi / 2,
    )
    # 43 inch panel on two feet.
    box("black", (-5.2, 0.80, -0.92), (0.045, 0.565, 0.965), 0.006)
    box("gloss", (-5.1765, 0.806, -0.92), (0.002, 0.53, 0.94), 0)
    for z in (-1.25, -0.59):
        box("black", (-5.17, 0.49, z), (0.2, 0.012, 0.03), 0.004)
        box("black", (-5.2, 0.505, z), (0.03, 0.04, 0.03), 0.004)


def record_cabinet():
    """Oak pedestal cabinet behind smoked glass, with the suitcase player."""
    with at(-5.14, 0, 0.0):
        box("elm", (0.02, 0.03, 0), (0.42, 0.045, 0.62), 0.004, grain="z")
        box("elm", (0, 0.13, 0), (0.24, 0.17, 0.4), 0.004, grain="y")
        box("elm", (0, 0.235, 0), (0.44, 0.03, 0.66), 0.008, 3, grain="z")
        box("elm", (0, 1.125, 0), (0.46, 0.036, 0.7), 0.012, 4, grain="z")
        for z in (-0.316, 0.316):
            box("elm", (-0.01, 0.68, z), (0.4, 0.86, 0.02), 0.002, grain="y")
        box("matte", (-0.205, 0.68, 0), (0.01, 0.86, 0.62), 0)
        for y in (0.54, 0.83):
            box("matte", (-0.01, y, 0), (0.37, 0.016, 0.615), 0.002)
        # A wide door and a narrow door, frameless.
        box("smoke", (0.205, 0.68, 0.105), (0.006, 0.865, 0.43), 0.001, solid=False)
        box("smoke", (0.205, 0.68, -0.217), (0.006, 0.865, 0.205), 0.001, solid=False)
        for z in (0.305, -0.3):
            for y in (0.27, 1.09):
                box("black", (0.208, y, z), (0.016, 0.03, 0.026), 0.002)
        for i in range(9):
            box(
                "red",
                (0.09, 0.93, 0.275 - i * 0.0145),
                (0.11, 0.18, 0.0125),
                0.001,
                name="Case",
            )
        for z, m in ((0.05, "red"), (-0.1, "porcelain")):
            box(m, (0.08, 0.862, z), (0.09, 0.035, 0.12), 0.016, 4, name="Pad")
            for s in (-1, 1):
                ball(m, (0.1, 0.857, z + s * 0.055), (0.05, 0.018, 0.022))
                cyl("black", (0.07, 0.884, z + s * 0.03), 0.009, 0.014, 12)
        lathe(
            "sage",
            (0.07, 0.548, 0.17),
            [(0.03, 0), (0.036, 0.01), (0.036, 0.1), (0.014, 0.13), (0.014, 0.155)],
            20,
        )
        box("paper", (0.06, 0.60, 0.26), (0.1, 0.1, 0.07), 0.002)
        lathe(
            "porcelain",
            (0.05, 0.25, 0.18),
            [(0.07, 0), (0.08, 0.02), (0.03, 0.035), (0.03, 0.08)],
            28,
        )
        with at(0.05, 0.41, 0.18, roll=-pi / 2):
            for r in (0.04, 0.07, 0.1, 0.118):
                pts = [
                    (r * cos(a), 0.045, r * sin(a))
                    for a in np.linspace(0, 2 * pi, 24, endpoint=False)
                ]
                tube("porcelain", pts, 0.0035, 6, 1, closed=True)
            lathe(
                "porcelain",
                (0, 0, 0),
                [(0.05, -0.05), (0.125, -0.03), (0.128, 0.045), (0.12, 0.05)],
                32,
            )
        box("matte", (0.05, 0.40, -0.06), (0.2, 0.28, 0.1), 0.004)
        # Open suitcase turntable.
        with at(0.02, 1.1315, 0.02):
            box("leather", (0, 0.065, 0), (0.3, 0.105, 0.42), 0.012, 4)
            box("matte", (0.0, 0.1185, 0), (0.27, 0.004, 0.39), 0.002)
            cyl("steel", (0.0, 0.126, 0.035), 0.127, 0.012, 48)
            cyl("vinyl", (0.0, 0.134, 0.035), 0.148, 0.003, 64)
            card(
                "print",
                (0, 0.1362, 0.035),
                0.098,
                0.098,
                art(880, 0, 140, 140),
                pitch=-pi / 2,
                yaw=pi / 2,
            )
            cyl("steel", (0, 0.14, 0.035), 0.0035, 0.014, 10)
            tube(
                "nickel",
                [(-0.09, 0.15, -0.14), (0.02, 0.152, -0.135), (0.075, 0.143, -0.06)],
                0.0036,
                8,
            )
            cyl("black", (-0.09, 0.14, -0.14), 0.02, 0.03, 18)
            with at(-0.15, 0.12, 0, roll=0.16):
                box("leather", (0.0, 0.15, 0), (0.055, 0.30, 0.42), 0.01, 4)
                card(
                    "print",
                    (0.0285, 0.15, 0),
                    0.385,
                    0.265,
                    art(0, 760, 420, 260),
                    yaw=pi / 2,
                )
            tube(
                "leather",
                [
                    (0.155, 0.065, 0.06),
                    (0.176, 0.07, 0.04),
                    (0.176, 0.07, -0.04),
                    (0.155, 0.065, -0.06),
                ],
                0.008,
                8,
            )
            for z in (-0.12, 0.12):
                box("brass", (0.152, 0.09, z), (0.006, 0.034, 0.03), 0.002)
            for z in (-0.2, 0.2):
                for y in (0.022, 0.108):
                    ball("brass", (0.143, y, z), 0.013, seg=10)
        trailing(
            0.12,
            1.143,
            0.31,
            "lime",
            0.62,
            7,
            pot="matte",
            size=0.032,
            drift=(0.05, 0.02),
        )


def sideboard():
    """Black oak buffet behind the return; its doors face the dining table."""
    with at(-1.17, 0, -0.66):
        w, d, h = 1.62, 0.40, 0.9
        box("ebony", (0, h - 0.014, 0), (d + 0.03, 0.03, w + 0.03), 0.004, grain="z")
        for z in (-w / 2 + 0.02, w / 2 - 0.02):
            box("ebony", (0, h / 2 - 0.015, z), (d, h - 0.03, 0.04), 0.003, grain="y")
        box(
            "ebony", (-d / 2 + 0.01, h / 2, 0), (0.016, h - 0.1, w - 0.06), 0, grain="z"
        )
        box("ebony", (0, 0.08, 0), (d - 0.02, 0.03, w - 0.06), 0.002, grain="z")
        f = d / 2 - 0.012
        for y, t in ((0.065, 0.05), (0.845, 0.05), (0.655, 0.03)):
            box("ebony", (f, y, 0), (0.022, t, w - 0.07), 0.002, grain="z")
        for z in (-w / 2 + 0.045, 0, w / 2 - 0.045):
            box("ebony", (f, 0.45, z), (0.022, 0.80, 0.045), 0.002, grain="y")
        half = (w - 0.09 - 0.045) / 2
        for s in (-1, 1):
            zc = s * (half / 2 + 0.0225)
            box("ebony", (f, 0.745, zc), (0.02, 0.145, half - 0.008), 0.003, grain="z")
            for q in (-1, 1):
                knob(f + 0.012, 0.745, zc + q * half * 0.3)
                door(f, 0.365, zc + q * half / 4, half / 2 - 0.006, 0.535, q)
        for z in (-w / 2 + 0.02, w / 2 - 0.02):
            for x in (-d / 2 + 0.03, d / 2 - 0.03):
                box("ebony", (x, 0.02, z), (0.05, 0.04, 0.04), 0.003)
        trailing(
            -0.08,
            h,
            0.70,
            "ivy",
            0.74,
            11,
            pot="matte",
            size=0.021,
            drift=(0.03, 0.075),
        )
        trailing(
            -0.06,
            h,
            -0.70,
            "ivy",
            0.4,
            13,
            pot="matte",
            size=0.019,
            drift=(0.16, -0.02),
        )
        # Tray of stones, reed diffuser and a candle.
        with at(0.02, h, -0.42, yaw=0.2):
            box("black", (0, 0.008, 0), (0.2, 0.01, 0.3), 0.004)
            for i in range(26):
                a, r = rng.uniform(0, 6.28), sqrt(rng.uniform(0, 1))
                s = rng.uniform(0.008, 0.015)
                ball(
                    ["birch", "paper", "terracotta"][i % 3],
                    (0.075 * r * cos(a), 0.018, 0.12 * r * sin(a) + 0.01),
                    (s, s * 0.6, s * 1.2),
                    seg=8,
                    yaw=a,
                )
            lathe(
                "sage",
                (-0.03, 0.013, -0.1),
                [
                    (0.028, 0),
                    (0.038, 0.02),
                    (0.036, 0.05),
                    (0.014, 0.075),
                    (0.014, 0.09),
                ],
                24,
            )
            for i in range(5):
                a = i * 1.3
                tube(
                    "birch",
                    [
                        (-0.03, 0.05, -0.1),
                        (-0.03 + 0.05 * cos(a), 0.29, -0.1 + 0.05 * sin(a)),
                    ],
                    0.0016,
                    5,
                    1,
                )
            cyl("clear", (0.035, 0.045, -0.02), 0.03, 0.062, 24, solid=False)
            cyl("paper", (0.035, 0.036, -0.02), 0.027, 0.04, 24)
        remote(0.02, h, 0.33, 0.7)


def knob(x, y, z, mat="brass"):
    lathe(
        mat,
        (x, y, z),
        [
            (0.005, 0),
            (0.005, 0.012),
            (0.013, 0.018),
            (0.0145, 0.024),
            (0.011, 0.029),
            (0.004, 0.0305),
        ],
        16,
        roll=-pi / 2,
        grain=None,
    )


def door(x, y, z, w, h, side):
    """One barn-style door: rails, stiles, recessed panel and a diagonal."""
    box("ebony", (x - 0.006, y, z), (0.012, h - 0.02, w - 0.02), 0, grain="y")
    for s in (-1, 1):
        box(
            "ebony",
            (x, y, z + s * (w / 2 - 0.022)),
            (0.022, h, 0.044),
            0.002,
            grain="y",
        )
        box(
            "ebony",
            (x, y + s * (h / 2 - 0.022), z),
            (0.022, 0.044, w - 0.09),
            0.002,
            grain="z",
        )
    iw, ih = w - 0.09, h - 0.09
    angle = np.arctan2(ih, iw)
    box(
        "ebony",
        (x + 0.002, y, z),
        (0.014, 0.042, sqrt(iw * iw + ih * ih) - 0.035),
        0.002,
        pitch=-side * angle,
        grain="z",
    )
    knob(x + 0.012, y + 0.02, z - side * (w / 2 - 0.022))


def utility_shelf():
    """Five-tier resin rack with yellow end caps, and tidy crockery."""
    with at(-1.14, 0, -1.86):
        w, d = 0.76, 0.42
        for n, y in enumerate((0.09, 0.54, 0.98, 1.42, 1.86)):
            box("matte", (0, y, 0), (d, 0.055, w), 0.006)
            for z in (-w / 2, w / 2):
                box("yellow", (0, y, z), (d + 0.004, 0.057, 0.05), 0.006)
            for i in range(9):
                box(
                    "black",
                    (0, y + 0.0285, (i - 4) * 0.072),
                    (d - 0.06, 0.002, 0.03),
                    0,
                )
        for x in (-d / 2 + 0.035, d / 2 - 0.035):
            for z in (-w / 2 + 0.05, w / 2 - 0.05):
                cyl("matte", (x, 0.93, z), 0.022, 1.86, 16)
        y = 1.45
        for i, (m, r, h) in enumerate(
            [
                ("red", 0.034, 0.2),
                ("porcelain", 0.037, 0.21),
                ("steel", 0.036, 0.19),
                ("sage", 0.034, 0.17),
            ]
        ):
            z = 0.26 - i * 0.1
            lathe(
                m,
                (0.05, y, z),
                [
                    (r * 0.85, 0),
                    (r * 0.9, 0.005),
                    (r, h * 0.8),
                    (r * 0.9, h * 0.86),
                    (r * 0.72, h),
                ],
                24,
            )
            cyl("black", (0.05, y + h + 0.01, z), r * 0.75, 0.024, 20)
        for i in range(5):
            tumbler(-0.06 + 0.09 * (i % 2), y, -0.14 - 0.045 * i, 0.033, 0.11)
        for i in range(3):
            tumbler(-0.1, y, 0.22 - i * 0.09, 0.036, 0.13)
        y = 1.01
        for i in range(4):
            bowl("porcelain", (0.03, y + i * 0.024, 0.2), 0.082, 0.052)
        for i in range(6):
            plate((0.02, y + i * 0.008, -0.04), 0.125)
        for i in range(3):
            bowl("porcelain", (0.04, y + i * 0.026, -0.26), 0.076, 0.06)
        y = 0.57
        box("matte", (0, y + 0.08, 0.16), (0.3, 0.15, 0.32), 0.012)
        for i in range(7):
            box(
                ["porcelain", "sage", "paper", "red"][i % 4],
                (0, y + 0.15, 0.05 + i * 0.036),
                (0.2, 0.17, 0.012),
                0.008,
                3,
                pitch=0.12,
            )
        for i in range(3):
            tub(0, y + i * 0.055, -0.18, 0.2, 0.05, 0.16)
        y = 0.12
        for i in range(4):
            tub(0, y + i * 0.06, 0.19, 0.27, 0.055, 0.2)
        lathe(
            "steel",
            (0, y, -0.2),
            [(0.11, 0), (0.12, 0.01), (0.12, 0.13), (0.124, 0.135)],
            32,
        )
        cyl("black", (0, y + 0.145, -0.2), 0.12, 0.014, 32)
        y = 1.89
        for i, (z, s) in enumerate([(0.22, 1.0), (0.0, 0.85), (-0.2, 0.9)]):
            for k in range(2):
                tub(0, y + k * 0.05 * s, z, 0.22 * s, 0.05 * s, 0.16 * s)
            box("red", (0, y + 0.105 * s, z), (0.225 * s, 0.008, 0.165 * s), 0.004)


def tumbler(x, y, z, r, h):
    lathe(
        "clear",
        (x, y, z),
        [(r * 0.82, 0), (r * 0.85, 0.004), (r, h), (r * 0.94, h), (r * 0.8, 0.01)],
        20,
        solid=False,
    )


def tub(x, y, z, w, h, d):
    box("clear", (x, y + h / 2, z), (w, h, d), 0.012, 3, solid=False)


def bowl(mat, c, r, h):
    lathe(
        mat,
        c,
        [
            (r * 0.42, 0),
            (r * 0.45, 0.004),
            (r * 0.8, h * 0.45),
            (r, h),
            (r * 0.96, h),
            (r * 0.74, h * 0.45),
            (r * 0.3, 0.01),
        ],
        32,
    )


def plate(c, r):
    lathe(
        "porcelain",
        c,
        [
            (r * 0.6, 0),
            (r * 0.66, 0.002),
            (r, 0.014),
            (r * 0.99, 0.017),
            (r * 0.64, 0.006),
            (r * 0.2, 0.005),
        ],
        40,
    )


def dining():
    x0, z0 = 0.715, -1.135

    def outline(u, grow=0.0):
        a = 2 * pi * u
        c, s = cos(a), sin(a)
        return (0.825 + grow) * np.sign(c) * abs(c) ** 0.86, (0.6 + grow) * np.sign(
            s
        ) * abs(s) ** 0.86

    profile = [
        (-0.1, 0.0),
        (-0.03, 0.002),
        (-0.012, 0.008),
        (-0.018, 0.02),
        (0, 0.03),
        (0, 0.04),
        (-0.008, 0.045),
        (-0.1, 0.046),
        (-0.55, 0.046),
    ]

    def top(u, v):
        k = v * (len(profile) - 1)
        i = min(len(profile) - 2, int(k))
        t = k - i
        g = profile[i][0] * (1 - t) + profile[i + 1][0] * t
        y = profile[i][1] * (1 - t) + profile[i + 1][1] * t
        x, z = outline(u, g)
        return (x0 + x, 0.735 + y, z0 + z)

    surface(
        "bronze",
        top,
        96,
        len(profile) - 1,
        "Dining top",
        close_u=True,
        sharp=30,
        grain="x",
    )
    # Close the middle of the top with a flat ellipse, and add the apron.
    lathe(
        "bronze",
        (x0, 0.7805, z0),
        [(0.29, 0), (0.2, 0.0004)],
        48,
        scale=(1.0, 0.35),
        grain="x",
    )
    surface(
        "bronze",
        lambda u, v: (
            x0 + outline(u, -0.1)[0],
            0.675 + 0.062 * v,
            z0 + outline(u, -0.1)[1],
        ),
        72,
        1,
        "Apron",
        close_u=True,
        grain="x",
    )
    for s in (-1, 1):
        x = x0 + s * 0.36
        lathe(
            "bronze",
            (x, 0.1, z0),
            [
                (0.07, 0.0),
                (0.085, 0.03),
                (0.085, 0.09),
                (0.07, 0.11),
                (0.082, 0.13),
                (0.06, 0.15),
                (0.052, 0.19),
                (0.078, 0.26),
                (0.1, 0.33),
                (0.1, 0.38),
                (0.085, 0.4),
                (0.1, 0.42),
                (0.085, 0.44),
                (0.1, 0.46),
                (0.07, 0.49),
                (0.07, 0.53),
                (0.11, 0.57),
                (0.12, 0.6),
                (0.13, 0.677),
            ],
            32,
            name="Pedestal",
        )
        for a in (-0.95, 0.95) if s > 0 else (pi - 0.95, pi + 0.95):
            c, q = cos(a), sin(a)
            tube(
                "bronze",
                [
                    (x + r * c, y, z0 + r * q)
                    for r, y in [
                        (0.05, 0.24),
                        (0.14, 0.235),
                        (0.24, 0.13),
                        (0.33, 0.055),
                        (0.41, 0.04),
                        (0.44, 0.03),
                    ]
                ],
                lambda t: 0.036 - 0.012 * t + (0.012 if t > 0.9 else 0),
                10,
                5,
                name="Claw",
            )
        # A low stretcher ties the pedestals.
    box("bronze", (x0, 0.24, z0), (0.62, 0.05, 0.05), 0.012, 3, grain="x")
    chair(0.72, -1.86, 0)
    chair(0.72, -0.40, pi)
    chair(-0.36, -1.13, pi / 2)
    # Placemat, fruit bowl and a stack of post.
    bowl("porcelain", (x0 + 0.12, 0.782, z0), 0.14, 0.07)
    for i in range(5):
        a = i * 1.26
        ball(
            ["lime", "yellow", "red", "yellow", "lime"][i],
            (x0 + 0.12 + 0.055 * cos(a), 0.835, z0 + 0.055 * sin(a)),
            0.034,
        )
    for i in range(4):
        box(
            "paper",
            (x0 - 0.42, 0.7835 + i * 0.0022, z0 + 0.12),
            (0.21, 0.0016, 0.28),
            0,
            yaw=0.3 - 0.11 * i,
        )


def chair(x, z, yaw):
    """Arrow-back side chair; +z is the front before turning."""
    with at(x, 0, z, yaw=yaw):

        def seat(u, v):
            a = 2 * pi * u
            c, s = cos(a), sin(a)
            r = [
                (0.90, -0.03),
                (1.0, -0.018),
                (1.0, 0.0),
                (0.95, 0.008),
                (0.55, -0.006),
                (0.12, -0.002),
            ][round(v * 5)]
            wx = 0.225 * np.sign(c) * abs(c) ** 0.72 * (1 + 0.09 * s)
            wz = 0.215 * np.sign(s) * abs(s) ** 0.72
            return (wx * r[0], 0.455 + r[1], wz * r[0] + 0.02)

        surface("bronze", seat, 48, 5, "Chair seat", close_u=True, sharp=50, grain="z")
        lathe("bronze", (0, 0.452, 0.02), [(0.03, 0), (0.01, 0.0005)], 16)
        for sx in (-1, 1):
            # Turned front leg, sabre back post running up to the crest.
            lathe(
                "bronze",
                (sx * 0.175, 0, 0.18),
                [
                    (0.012, 0),
                    (0.017, 0.03),
                    (0.013, 0.06),
                    (0.021, 0.16),
                    (0.018, 0.2),
                    (0.024, 0.215),
                    (0.017, 0.235),
                    (0.02, 0.33),
                    (0.024, 0.4),
                    (0.019, 0.44),
                ],
                14,
                name="Leg",
                pitch=-0.05,
                roll=sx * 0.04,
            )
            tube(
                "bronze",
                [
                    (sx * 0.19, 0, -0.26),
                    (sx * 0.18, 0.25, -0.2),
                    (sx * 0.178, 0.46, -0.175),
                    (sx * 0.2, 0.7, -0.215),
                    (sx * 0.213, 0.98, -0.31),
                ],
                lambda t: 0.021 - 0.005 * abs(2 * t - 0.9),
                10,
                4,
                name="Post",
            )
            tube(
                "bronze",
                [
                    (sx * 0.18, 0.2, 0.17),
                    (sx * 0.178, 0.21, -0.01),
                    (sx * 0.18, 0.22, -0.2),
                ],
                lambda t: 0.0075 + 0.006 * sin(pi * t),
                8,
            )
        tube(
            "bronze",
            [(-0.178, 0.21, 0.0), (0, 0.213, 0.0), (0.178, 0.21, 0.0)],
            lambda t: 0.0075 + 0.006 * sin(pi * t),
            8,
        )

        def crest(u, v):
            a = 2 * pi * v
            s = 2 * u - 1
            arch = 0.055 * (1 - s * s) ** 1.0
            h = 0.045 + 0.012 * (1 - s * s)
            return (
                0.235 * s,
                0.985 + arch + h * sin(a),
                -0.313 - 0.022 * (1 - s * s) + 0.012 * cos(a) - 0.33 * h * sin(a) * 0.5,
            )

        surface("bronze", crest, 24, 12, "Crest", solid_form=True, sharp=60, grain="x")
        for i in range(7):
            s = (i - 3) / 3
            top = (
                0.155 * s,
                0.955 + 0.05 * (1 - (s * 0.75) ** 2),
                -0.316 - 0.02 * (1 - s * s),
            )
            foot = (0.115 * s, 0.455, -0.172)
            path = [
                tuple(
                    np.array(foot) * (1 - t)
                    + np.array(top) * t
                    + (0, 0, -0.012 * sin(pi * t))
                )
                for t in np.linspace(0, 1, 9)
            ]
            # Arrow spindles: flat paddles that swell above the middle.
            tube(
                "bronze",
                path,
                lambda t: 0.0072 + 0.0085 * np.exp(-(((t - 0.68) / 0.15) ** 2)),
                8,
                2,
                name="Spindle",
                flat=0.62,
            )


# --- Lamps, plants, walls -----------------------------------------------------


def floor_lamp():
    x, z = -4.98, -1.9
    lathe(
        "black",
        (x, 0, z),
        [(0.13, 0), (0.135, 0.004), (0.135, 0.014), (0.12, 0.022), (0.015, 0.026)],
        40,
    )
    cyl("black", (x, 0.76, z), 0.0085, 1.5, 12)
    with at(x + 0.02, 1.56, z + 0.02, roll=-0.05):
        r = 0.162
        surface(
            "shade",
            lambda u, v: (r * cos(2 * pi * u), 0.24 * (v - 0.5), r * sin(2 * pi * u)),
            64,
            6,
            "Shade",
            close_u=True,
            uv=lambda u, v: (u * 1.0, v * 0.24),
            sharp=0,
            solid=False,
        )
        for y in (-0.12, 0.12):
            pts = [
                (r * cos(a), y, r * sin(a))
                for a in np.linspace(0, 2 * pi, 40, endpoint=False)
            ]
            tube("paper", pts, 0.0032, 6, 1, closed=True)
        for k in range(3):
            a = k * 2.094
            tube("black", [(0, 0.1, 0), (r * cos(a), 0.118, r * sin(a))], 0.0018, 5, 1)
    tube("black", [(x, 1.5, z), (x, 1.62, z), (x + 0.02, 1.665, z + 0.02)], 0.0085, 10)


def tulip_lamp():
    x, y, z = -5.42, 0.71, 0.99
    lathe(
        "porcelain",
        (x, y, z),
        [(0.045, 0), (0.048, 0.005), (0.048, 0.03), (0.03, 0.036), (0.026, 0.055)],
        32,
    )
    lathe(
        "tulip",
        (x, y + 0.05, z),
        [
            (0.026, 0),
            (0.052, 0.015),
            (0.064, 0.05),
            (0.06, 0.095),
            (0.048, 0.125),
            (0.044, 0.126),
        ],
        36,
        solid=False,
    )


def neon():
    """`good vibes` as one bent tube per word, on clips."""
    words = [
        [
            (0.10, 0.06),
            (0.06, 0.09),
            (0.01, 0.06),
            (0.01, 0.01),
            (0.05, -0.01),
            (0.09, 0.02),
            (0.10, 0.07),
            (0.09, -0.05),
            (0.05, -0.10),
            (0.0, -0.07),
            (0.04, -0.03),
            (0.13, 0.01),
            (0.16, 0.06),
            (0.20, 0.08),
            (0.23, 0.04),
            (0.21, 0.0),
            (0.17, 0.0),
            (0.155, 0.04),
            (0.19, 0.075),
            (0.25, 0.065),
            (0.29, 0.08),
            (0.33, 0.05),
            (0.31, 0.0),
            (0.27, 0.0),
            (0.255, 0.04),
            (0.29, 0.08),
            (0.36, 0.06),
            (0.42, 0.075),
            (0.38, 0.08),
            (0.355, 0.03),
            (0.385, 0.0),
            (0.43, 0.03),
            (0.455, 0.12),
            (0.46, 0.18),
            (0.44, 0.08),
            (0.45, 0.01),
            (0.49, 0.01),
        ],
        [
            (0.0, 0.07),
            (0.03, 0.075),
            (0.045, 0.01),
            (0.055, 0.0),
            (0.09, 0.07),
            (0.12, 0.06),
            (0.14, 0.07),
            (0.135, 0.01),
            (0.16, 0.0),
            (0.20, 0.08),
            (0.225, 0.17),
            (0.205, 0.16),
            (0.20, 0.03),
            (0.225, 0.0),
            (0.26, 0.03),
            (0.25, 0.07),
            (0.22, 0.06),
            (0.27, 0.045),
            (0.31, 0.03),
            (0.345, 0.06),
            (0.325, 0.085),
            (0.30, 0.04),
            (0.325, 0.0),
            (0.37, 0.02),
            (0.405, 0.085),
            (0.395, 0.05),
            (0.425, 0.02),
            (0.405, -0.005),
            (0.37, 0.005),
        ],
    ]
    for word, (dz, dy) in zip(words, [(-1.66, 1.985), (-1.76, 1.80)]):
        k = 0.82
        # Reads left to right for a viewer facing the wall (-z is right).
        pts = [(-5.352, dy + q * k, dz - p * k) for p, q in word]
        tube("neon", pts, 0.0052, 8, 4, name="Neon", solid=False)
        for i in range(0, len(pts), 9):
            tube(
                "clear",
                [pts[i], (-5.379, pts[i][1], pts[i][2])],
                0.004,
                6,
                1,
                solid=False,
            )


def leaf(mat, c, size, yaw, pitch, roll=0.0, slim=0.42):
    """A folded, pointed leaf of eight triangles."""
    pts = [
        (0, 0, 0),
        (-slim, 0.10, 0.4),
        (0, 0, 0.42),
        (slim, 0.10, 0.4),
        (-slim * 0.6, 0.02, 0.75),
        (0, -0.05, 0.75),
        (slim * 0.6, 0.02, 0.75),
        (0, -0.16, 1.0),
    ]
    mesh = bpy.data.meshes.new("Leaf")
    mesh.from_pydata(
        [tuple(bl([t * size for t in p])) for p in pts],
        [],
        [(0, 2, 1), (0, 3, 2), (1, 2, 5, 4), (2, 3, 6, 5), (4, 5, 7), (5, 6, 7)],
    )
    with at(*c, yaw, pitch, roll):
        emit("Leaf", mesh, mat, sharp=0)


def trailing(x, y, z, mat, length, seed, pot="matte", size=0.03, drift=(0.0, 0.0)):
    """A potted trailer: stems arch over the rim, then hang."""
    r = np.random.default_rng(seed)
    lathe(
        pot,
        (x, y, z),
        [
            (0.036, 0),
            (0.038, 0.004),
            (0.05, 0.09),
            (0.052, 0.095),
            (0.046, 0.095),
            (0.045, 0.08),
        ],
        28,
    )
    cyl("soil", (x, y + 0.078, z), 0.044, 0.008, 20)
    dx, dz = drift
    for s in range(6):
        a = r.uniform(0, 6.28)
        hang = length * r.uniform(0.55, 1.0) if s < 4 else 0.05
        side = np.array([dx, dz]) + r.normal(0, 0.012, 2)
        u = side / max(1e-6, np.linalg.norm(side))
        pts = [
            (x + 0.012 * cos(a), y + 0.08, z + 0.012 * sin(a)),
            (x + u[0] * 0.04, y + 0.135, z + u[1] * 0.04),
            (
                x + u[0] * 0.075 + side[0] * 0.5,
                y + 0.095,
                z + u[1] * 0.075 + side[1] * 0.5,
            ),
        ]
        for t in np.linspace(0.25, 1, 5):
            pts.append(
                (
                    x + u[0] * 0.08 + side[0] + r.normal(0, 0.006),
                    y + 0.09 - hang * t,
                    z + u[1] * 0.08 + side[1] + r.normal(0, 0.01),
                )
            )
        path = smooth_path(pts, 6)
        tube(mat, [tuple(p) for p in path], 0.0013, 4, 1, name="Stem")
        total = 0.0
        for a_, b_ in itertools.pairwise(path):
            total += (b_ - a_).length
            while total > size * 0.55:
                total -= size * 0.55
                leaf(
                    mat if r.random() < 0.75 else ("lime" if mat != "ivy" else "leaf"),
                    tuple(b_),
                    size * r.uniform(0.7, 1.15),
                    r.uniform(0, 6.28),
                    r.uniform(0.1, 0.9),
                    slim=0.3,
                )
    for _ in range(26):
        a = r.uniform(0, 6.28)
        q = r.uniform(0.005, 0.045)
        leaf(
            mat,
            (x + q * cos(a), y + 0.09 + r.uniform(0, 0.05), z + q * sin(a)),
            size * r.uniform(0.8, 1.3),
            pi / 2 - a,
            -r.uniform(0.0, 0.9),
            slim=0.3,
        )


def sprig(x, y, z, seed, k=1.0, pot="matte"):
    r = np.random.default_rng(seed)
    lathe(
        pot,
        (x, y, z),
        [
            (0.028 * k, 0),
            (0.036 * k, 0.055 * k),
            (0.032 * k, 0.055 * k),
            (0.03 * k, 0.045 * k),
        ],
        20,
    )
    for _ in range(46):
        a, b = r.uniform(0, 6.28), r.uniform(0, 1.1)
        h = r.uniform(0.045, 0.085) * k
        leaf(
            ["leaf", "lime"][int(r.random() < 0.4)],
            (
                x + 0.5 * h * sin(b) * cos(a),
                y + 0.045 * k + h * cos(b) * 0.7,
                z + 0.5 * h * sin(b) * sin(a),
            ),
            0.034 * k,
            pi / 2 - a,
            -0.9 + b * 0.7,
            slim=0.22,
        )


def side_table():
    with at(-2.36, 0, 1.45):
        for y, r in ((0.51, 0.19), (0.06, 0.19)):
            lathe(
                "matte",
                (0, y, 0),
                [
                    (r - 0.01, -0.004),
                    (r, -0.004),
                    (r + 0.004, 0.022),
                    (r, 0.022),
                    (r - 0.003, 0.002),
                    (r - 0.02, 0.001),
                ],
                48,
            )
        for k in range(3):
            a = k * 2.094 + 0.5
            cyl("matte", (0.196 * cos(a), 0.28, 0.196 * sin(a)), 0.008, 0.56, 10)
        lathe(
            "terracotta",
            (0.0, 0.063, 0.0),
            [(0.085, 0), (0.095, 0.01), (0.103, 0.17), (0.097, 0.175), (0.09, 0.16)],
            40,
        )
        cyl("soil", (0, 0.21, 0), 0.09, 0.01, 28)
        remote(-0.04, 0.513, 0.05, 0.8)
        r = np.random.default_rng(5)
        for s in range(3):
            a0 = 0.8 + s * 1.9
            pts = [
                (0.155 * cos(a0 + t), 0.545 + 0.012 * sin(7 * t), 0.155 * sin(a0 + t))
                for t in np.linspace(0, 1.0, 5)
            ]
            e = a0 + 1.12
            pts += [
                (0.215 * cos(e), 0.53, 0.215 * sin(e)),
                (0.222 * cos(e), 0.4, 0.222 * sin(e)),
                (0.215 * cos(e + 0.1), 0.22 - 0.05 * s, 0.215 * sin(e + 0.1)),
            ]
            path = smooth_path(pts, 5)
            tube("ivy", [tuple(p) for p in path], 0.0014, 4, 1, name="Stem")
            for p in path[::2]:
                leaf(
                    "ivy",
                    tuple(p),
                    r.uniform(0.032, 0.046),
                    r.uniform(0, 6.28),
                    r.uniform(-0.3, 0.9),
                    slim=0.5,
                )


def framed(x, y, z, w, h, rect, yaw):
    with at(x, y, z, yaw=yaw):
        for s in (-1, 1):
            box(
                "black",
                (s * (w / 2 + 0.006), 0, 0.011),
                (0.016, h + 0.028, 0.022),
                0.002,
            )
            box("black", (0, s * (h / 2 + 0.006), 0.011), (w, 0.016, 0.022), 0.002)
        card("print", (0, 0, 0.008), w, h, rect)


def walls():
    framed(-5.379, 1.86, -1.35, 0.33, 0.44, art(512, 0, 360, 480), pi / 2)
    framed(-4.86, 1.64, -2.279, 0.29, 0.388, art(512, 490, 320, 428), 0)
    # Unframed poster, its lower corners lifting slightly.
    surface(
        "print",
        lambda u, v: (
            -3.29 + 0.6 * (u - 0.5),
            1.36 + 0.9 * (v - 0.5),
            -2.276 + 0.012 * (1 - v) ** 3 * (2 * u - 1) ** 2,
        ),
        8,
        10,
        "Poster",
        uv=lambda u, v: (u * 500 / ART, 1 - (1 - v) * 750 / ART),
    )
    for z, y in ((0.19, 1.99), (-0.21, 1.86)):
        with at(-5.374, y, z, roll=-pi / 2):
            lathe(
                "vinyl",
                (0, 0, 0),
                [(0.15, 0), (0.151, 0.0015), (0.15, 0.003), (0.052, 0.0025)],
                72,
            )
            card(
                "print",
                (0, 0.0036, 0),
                0.1,
                0.1,
                art(880, 0, 140, 140),
                pitch=-pi / 2,
                yaw=pi / 2,
            )
    # Outlets and switch plates.
    for x, y, z, yaw in [
        (-5.379, 0.36, 0.44, pi / 2),
        (-5.379, 0.36, -1.75, pi / 2),
        (-2.1, 0.36, 1.679, pi),
        (-1.95, 1.17, 1.679, pi),
        (1.819, 1.12, -0.72, -pi / 2),
    ]:
        with at(x, y, z, yaw=yaw):
            box("trim", (0, 0, 0.003), (0.072, 0.116, 0.006), 0.002)
            for s in (-1, 1):
                box("almond", (0, s * 0.02, 0.0065), (0.034, 0.028, 0.003), 0.004)


def fan():
    with at(-3.52, 0, -0.25):
        lathe("nickel", (0, 2.42, 0), [(0.03, 0), (0.055, 0.03), (0.062, 0.088)], 32)
        cyl("nickel", (0, 2.4, 0), 0.013, 0.09, 12)
        lathe(
            "nickel",
            (0, 2.262, 0),
            [
                (0.05, 0),
                (0.095, 0.014),
                (0.118, 0.045),
                (0.118, 0.075),
                (0.09, 0.105),
                (0.04, 0.122),
            ],
            40,
        )
        for i in range(5):
            with at(yaw=i * 2 * pi / 5 + 0.35):
                box("nickel", (0.14, 2.292, 0), (0.12, 0.006, 0.036), 0.002)
                with at(0.4, 2.295, 0, pitch=0.2):

                    def blade(u, v):
                        s = 2 * v - 1
                        half = 0.056 + 0.018 * u
                        end = sqrt(max(0.0, 1 - abs(2 * u - 1) ** 12))
                        return ((u - 0.5) * 0.52, 0, s * half * max(0.35, end))

                    ob = surface("ebony", blade, 20, 4, "Blade", grain="x")
                    m = ob.modifiers.new("Thickness", "SOLIDIFY")
                    m.thickness = 0.007
        lathe(
            "nickel",
            (0, 2.2, 0),
            [(0.03, 0), (0.06, 0.02), (0.065, 0.05), (0.05, 0.062)],
            32,
        )
        for i in range(3):
            with at(yaw=i * 2 * pi / 3 + 0.4):
                tube(
                    "nickel",
                    [(0.04, 2.225, 0), (0.09, 2.232, 0), (0.115, 2.21, 0)],
                    0.009,
                    8,
                )
                lathe(
                    "milk",
                    (0.112, 2.213, 0),
                    [
                        (0.02, 0),
                        (0.032, -0.012),
                        (0.046, -0.045),
                        (0.057, -0.095),
                        (0.054, -0.096),
                        (0.042, -0.045),
                        (0.02, -0.01),
                    ],
                    28,
                    roll=-0.5,
                    cap=False,
                )
                ball("milk", (0.135, 2.165, 0), 0.026, seg=12)
        for x in (-0.03, 0.035):
            tube("brass", [(x, 2.2, 0.02), (x, 2.02, 0.02)], 0.0012, 5, 1)
            ball("brass", (x, 2.013, 0.02), 0.006, seg=8)


def pendants():
    x, z = 0.71, -1.14
    lathe("nickel", (x, 2.485, z), [(0.062, 0.024), (0.064, 0.008), (0.03, 0)], 32)
    tube("nickel", [(x, 2.49, z), (x, 2.33, z)], 0.004, 8, 1)
    cyl("nickel", (x, 2.155, z), 0.014, 0.39, 14)
    lathe(
        "milk",
        (x, 1.985, z),
        [
            (0.03, 0),
            (0.12, 0.016),
            (0.19, 0.055),
            (0.226, 0.108),
            (0.232, 0.112),
            (0.222, 0.112),
            (0.18, 0.062),
            (0.1, 0.026),
            (0.02, 0.018),
        ],
        56,
        cap=False,
    )
    lathe(
        "nickel",
        (x, 1.95, z),
        [(0.004, 0), (0.014, 0.012), (0.02, 0.034), (0.034, 0.04)],
        20,
    )
    for k in range(3):
        a = k * 2.094
        tube(
            "nickel",
            [
                (x + 0.015 * cos(a), 1.985, z + 0.015 * sin(a)),
                (x + 0.075 * cos(a), 1.978, z + 0.075 * sin(a)),
                (x + 0.11 * cos(a), 1.99, z + 0.11 * sin(a)),
            ],
            0.004,
            6,
        )
        tube(
            "nickel",
            [
                (x + 0.01 * cos(a), 2.06, z + 0.01 * sin(a)),
                (x + 0.008 * cos(a), 2.3, z + 0.008 * sin(a)),
            ],
            0.004,
            6,
            1,
        )
    for x in (0.25, 1.15):
        z = 1.42
        lathe("nickel", (x, 2.488, z), [(0.058, 0.022), (0.06, 0.006), (0.02, 0)], 32)
        cyl("nickel", (x, 2.29, z), 0.006, 0.4, 10)
        lathe(
            "nickel",
            (x, 2.06, z),
            [(0.026, 0), (0.03, 0.02), (0.02, 0.04), (0.008, 0.05)],
            24,
        )
        lathe(
            "milk",
            (x, 1.935, z),
            [
                (0.077, 0),
                (0.072, 0.035),
                (0.055, 0.085),
                (0.03, 0.125),
                (0.026, 0.128),
                (0.05, 0.085),
                (0.068, 0.035),
                (0.073, 0),
            ],
            36,
            cap=False,
        )
        ball("milk", (x, 1.985, z), 0.028, seg=12)


def windows():
    """Double-hung units set deep in drywall returns, blinds drawn up."""

    def unit(cx, y0, y1, w):
        # Local frame: +z into the room, wall face at z = 0.
        h = y1 - y0
        for s in (-1, 1):
            box(
                "almond",
                (cx + s * (w / 2 - 0.02), y0 + h / 2, -0.075),
                (0.04, h, 0.07),
                0.003,
            )
        for y in (y0 + 0.02, y1 - 0.02):
            box("almond", (cx, y, -0.075), (w - 0.08, 0.04, 0.07), 0.003)
        mid = y0 + h * 0.47
        for a, b, z in (
            (y0 + 0.04, mid + 0.02, -0.062),
            (mid - 0.02, y1 - 0.04, -0.088),
        ):
            for s in (-1, 1):
                box(
                    "almond",
                    (cx + s * (w / 2 - 0.058), (a + b) / 2, z),
                    (0.036, b - a, 0.024),
                    0.003,
                )
            for y in (a + 0.018, b - 0.018):
                box("almond", (cx, y, z), (w - 0.152, 0.036, 0.024), 0.003)
        box(
            "almond",
            (cx, (mid + y1) / 2, -0.088),
            (0.014, y1 - mid - 0.08, 0.012),
            0.001,
        )
        box("almond", (cx, (mid + y1) / 2, -0.088), (w - 0.152, 0.014, 0.012), 0.001)
        for s in (-1, 1):
            box(
                "nickel",
                (cx + s * w * 0.2, mid + 0.028, -0.052),
                (0.05, 0.014, 0.02),
                0.003,
            )
        box("trim", (cx, y0 - 0.013, 0.018), (w + 0.08, 0.026, 0.15), 0.006, 3)
        # Mini blind: headrail, a tight stack of slats, and cords.
        box("blind", (cx, y1 - 0.016, -0.012), (w - 0.012, 0.034, 0.03), 0.003)
        for i in range(8):
            box(
                "blind",
                (cx, y1 - 0.042 - i * 0.0118, -0.012),
                (w - 0.02, 0.004, 0.026),
                0,
                pitch=0.12 * (-1) ** i,
            )
        box("blind", (cx, y1 - 0.14, -0.012), (w - 0.02, 0.012, 0.027), 0.003)
        for s in (-1, 1):
            tube(
                "trim",
                [
                    (cx + s * (w / 2 - 0.09), y1 - 0.03, 0.004),
                    (cx + s * (w / 2 - 0.09), y1 - 0.62, 0.004),
                ],
                0.0011,
                5,
                1,
            )

    with at(0, 0, -2.28):
        unit(-4.13, 0.68, 2.12, 0.72)
        unit(-2.43, 0.71, 2.2, 0.76)
    with at(-5.38, 0, 0.785, yaw=pi / 2):
        unit(0, 0.68, 2.05, 0.83)
    sprig(-4.36, 0.68, -2.25, 1)
    sprig(-3.88, 0.68, -2.25, 2, 0.85)
    # Slim ledges that carry the window and dining strips.
    for x, w in ((-4.13, 0.86), (-2.43, 0.9)):
        box("trim", (x, 2.215, -2.225), (w, 0.012, 0.11), 0.002)
    box("trim", (-0.2247, 2.262, -2.222), (2.1, 0.03, 0.09), 0.004)


def slider():
    """Stained patio door with its balcony rail and gathered vertical blinds."""
    x0, x1, top = -1.25, 0.8, 2.24
    z = -2.28
    for x in (x0 - 0.03, x1 + 0.03):
        box("stain", (x, 1.12, z + 0.01), (0.075, 2.25, 0.024), 0.004, grain="y")
    for x in (x0 + 0.02, x1 - 0.02):
        box("stain", (x, 1.11, z - 0.06), (0.04, 2.22, 0.12), 0.003, grain="y")
    box("stain", (-0.225, top - 0.02, z - 0.06), (2.0, 0.04, 0.12), 0.003, grain="x")
    box("stain", (-0.225, 0.015, z - 0.06), (2.0, 0.03, 0.14), 0.003, grain="x")
    for a, b, dz in ((x0 + 0.04, -0.19, -0.035), (-0.26, x1 - 0.04, -0.085)):
        for x in (a + 0.04, b - 0.04):
            box("stain", (x, 1.115, z + dz), (0.08, 2.15, 0.038), 0.004, grain="y")
        for y in (0.085, 2.145):
            box(
                "stain",
                ((a + b) / 2, y, z + dz),
                (b - a - 0.16, 0.11, 0.038),
                0.004,
                grain="x",
            )
    tube(
        "black",
        [
            (x0 + 0.08, 1.0, z - 0.01),
            (x0 + 0.08, 0.98, z + 0.03),
            (x0 + 0.08, 1.12, z + 0.03),
            (x0 + 0.08, 1.1, z - 0.01),
        ],
        0.009,
        8,
    )
    # Gathered vanes.
    for i in range(20):
        with at(0.47 + i * 0.024, 0, z + 0.075, yaw=1.25 + 0.06 * sin(i * 2.3)):
            surface(
                "blind",
                lambda u, v: (
                    0.088 * (u - 0.5),
                    0.03 + 2.2 * v,
                    0.006 * (1 - (2 * u - 1) ** 2),
                ),
                4,
                1,
                "Vane",
            )
    # Balcony guard.
    for i in range(17):
        box("black", (-1.3 + i * 0.13, 0.525, -3.42), (0.014, 1.09, 0.014), 0)
    for y in (0.08, 1.07):
        box("black", (-0.26, y, -3.42), (2.2, 0.03, 0.03), 0.002)
    box("matte", (-0.26, -0.03, -2.95), (2.2, 0.05, 1.05), 0)


def air_conditioner():
    with at(1.33, 0.66, -2.279):
        box("almond", (0, 0, 0.07), (0.66, 0.42, 0.14), 0.014, 4)
        box("matte", (0, 0.125, 0.1405), (0.56, 0.06, 0.002), 0)
        box("matte", (0, -0.075, 0.1405), (0.56, 0.22, 0.002), 0)
        for i in range(5):
            box("almond", (0, 0.1 + i * 0.0125, 0.142), (0.56, 0.003, 0.008), 0)
        for i in range(17):
            box(
                "almond",
                (0, -0.18 + i * 0.0131, 0.143),
                (0.56, 0.0045, 0.008),
                0,
                pitch=0.4,
            )
        for i in range(4):
            box("almond", (-0.28 + i * 0.1867, -0.075, 0.143), (0.006, 0.22, 0.01), 0)


def rug():
    w, d = 3.02, 2.12

    def fn(u, v):
        return (
            -3.42 + w * (u - 0.5),
            0.011 + 0.0016 * sin(u * 31) * sin(v * 23),
            -0.36 + d * (0.5 - v),
        )

    surface("rug", fn, 24, 16, "Rug", uv=lambda u, v: (u, v), sharp=0)
    for s in (-1, 1):
        box("matte", (-3.42 + s * w / 2, 0.006, -0.36), (0.008, 0.011, d), 0.002)
        box("matte", (-3.42, 0.006, -0.36 + s * d / 2), (w, 0.011, 0.008), 0.002)


def dining_rug():
    """Tan rug with rust and beige bricks, lying between the table and the bar."""
    x0, x1, z0, z1 = 0.01, 1.84, -0.25, 0.97

    def fn(u, v):
        lift = 0.0012 * sin(u * 29) * sin(v * 17)
        return (x0 + (x1 - x0) * u, 0.012 + lift, z1 + (z0 - z1) * v)

    surface("bricks", fn, 20, 14, "Rug", uv=lambda u, v: (u, v), sharp=0)
    for x in (x0, x1):
        box("kraft", (x, 0.0065, (z0 + z1) / 2), (0.008, 0.012, z1 - z0), 0.002)
    for z in (z0, z1):
        box("kraft", ((x0 + x1) / 2, 0.0065, z), (x1 - x0, 0.012, 0.008), 0.002)


def skirting():
    """Honey oak base trim on the visible wall runs."""

    def run(x0, z0, x1, z1):
        w, d = abs(x1 - x0), abs(z1 - z0)
        c = ((x0 + x1) / 2, 0.04, (z0 + z1) / 2)
        along = w > d
        box(
            "oak",
            c,
            (max(w, 0.013), 0.08, max(d, 0.013)),
            0.003,
            grain="x" if along else "z",
        )

    for r in [
        (-5.373, -2.28, -5.373, 1.68),
        (-5.37, -2.273, -1.3, -2.273),
        (0.86, -2.273, 1.82, -2.273),
        (1.813, -2.28, 1.813, -0.38),
        (-5.37, 1.673, -1.62, 1.673),
        (-1.613, 1.68, -1.613, 1.9),
        (-1.613, 2.87, -1.613, 3.04),
        (-1.62, 3.033, -0.5, 3.033),
        (-0.507, 3.04, -0.507, 3.95),
        (-0.49, 1.293, 2.22, 1.293),
        (-0.497, 1.3, -0.497, 2.08),
        (1.82, -0.373, 2.67, -0.373),
        (3.733, 0.69, 3.733, 0.8),
        (3.733, 1.73, 3.733, 4.07),
        (2.3, 5.003, 2.6, 5.003),
    ]:
        run(*r)
    for x, z, length, yaw in [(3.576, 0.526, 0.42, -pi / 4), (2.355, 1.44, 0.4, -0.84)]:
        box(
            "oak",
            (x - 0.005, 0.04, z + 0.005),
            (length, 0.08, 0.013),
            0.003,
            yaw=yaw,
            grain="x",
        )


def interior_doors():
    """Oak slabs and casings. Local frame: +z faces the room, hinge at left."""

    def leaf_and_case(x, z, w, yaw, h=2.05, open_=0.0):
        with at(x, 0, z, yaw=yaw):
            for s in (-1, 1):
                box(
                    "oak",
                    (s * (w / 2 + 0.028), h / 2 + 0.02, 0.006),
                    (0.058, h + 0.06, 0.02),
                    0.004,
                    grain="y",
                )
            box(
                "oak", (0, h + 0.045, 0.006), (w + 0.114, 0.058, 0.02), 0.004, grain="x"
            )
            # The scanned openings are taller than the slabs. Close the reveal.
            box("matte", (0, 1.1, -0.052), (w + 0.12, 2.24, 0.012), 0)
            box("oak", (0, h + 0.02, -0.02), (w, 0.03, 0.05), 0, grain="x")
            with at(-w / 2, 0, -0.02, yaw=open_):
                box(
                    "oak",
                    (w / 2, h / 2 + 0.008, 0),
                    (w - 0.003, h, 0.036),
                    0.002,
                    grain="y",
                )
                for sgn in (-1, 1):
                    lathe(
                        "nickel",
                        (w - 0.07, 0.96, sgn * 0.018),
                        [
                            (0.03, 0),
                            (0.03, 0.006),
                            (0.01, 0.012),
                            (0.01, 0.03),
                            (0.024, 0.042),
                            (0.027, 0.055),
                            (0.014, 0.066),
                        ],
                        24,
                        pitch=sgn * pi / 2,
                    )

    leaf_and_case(3.735, 4.475, 0.73, -pi / 2)
    leaf_and_case(3.735, 1.265, 0.85, -pi / 2)
    leaf_and_case(-1.615, 2.385, 0.89, pi / 2)
    leaf_and_case(3.085, 5.005, 0.91, pi)
    # The bedroom door sits in the wall that cuts the corner at 45 degrees.
    leaf_and_case(3.075, 0.025, 0.78, -pi / 4, h=2.16)


# --- Kitchen ------------------------------------------------------------------


def shaker(x, y, z, w, h, knob_at, d=0.02, facing=-1):
    """An oak frame-and-panel door in the x/y plane."""
    f = facing
    box("oak", (x, y, z), (w - 0.09, h - 0.09, d * 0.5), 0, grain="y")
    for s in (-1, 1):
        box(
            "oak",
            (x + s * (w / 2 - 0.028), y, z + f * 0.004),
            (0.054, h, d),
            0.003,
            grain="y",
        )
        box(
            "oak",
            (x, y + s * (h / 2 - 0.028), z + f * 0.004),
            (w - 0.112, 0.054, d),
            0.003,
            grain="x",
        )
    if knob_at:
        with at(x + knob_at[0], y + knob_at[1], z + f * 0.013, pitch=f * pi / 2):
            lathe(
                "nickel",
                (0, 0, 0),
                [
                    (0.006, 0),
                    (0.006, 0.012),
                    (0.015, 0.018),
                    (0.0165, 0.024),
                    (0.012, 0.03),
                    (0.004, 0.0315),
                ],
                18,
            )


def cabinets():
    # Back run, facing the peninsula (-z).
    for x0, x1, y0, y1, front, back in [
        (-0.34, 0.13, 0.1, 0.9, 3.27, 3.95),
        (0.97, 1.65, 0.1, 0.9, 3.27, 3.95),
        (-0.34, 0.17, 1.42, 2.27, 3.60, 3.95),
        (0.18, 0.93, 1.83, 2.27, 3.60, 3.95),
        (0.94, 1.66, 1.42, 2.27, 3.60, 3.95),
        (1.67, 2.39, 1.84, 2.27, 3.60, 3.95),
    ]:
        w = x1 - x0
        box(
            "oak",
            ((x0 + x1) / 2, (y0 + y1) / 2, (front + back) / 2 + 0.002),
            (w, y1 - y0, back - front - 0.004),
            0.002,
            grain="y",
        )
        doors = 1 if w < 0.55 else 2
        dw = w / doors
        low = y0 < 1
        for i in range(doors):
            cx = x0 + dw * (i + 0.5)
            side = 1 if (i == 0) == (doors == 2) else -1
            top = y1 - (0.17 if low else 0.01)
            bottom = y0 + 0.01
            shaker(
                cx,
                (top + bottom) / 2,
                front,
                dw - 0.012,
                top - bottom,
                (
                    side * (dw / 2 - 0.035),
                    (1 if low else -1) * ((top - bottom) / 2 - 0.05),
                ),
            )
            if low:
                box(
                    "oak",
                    (cx, y1 - 0.08, front - 0.002),
                    (dw - 0.012, 0.14, 0.022),
                    0.004,
                    grain="x",
                )
                with at(cx, y1 - 0.08, front - 0.013, pitch=-pi / 2):
                    lathe(
                        "nickel",
                        (0, 0, 0),
                        [
                            (0.006, 0),
                            (0.006, 0.012),
                            (0.015, 0.018),
                            (0.0165, 0.024),
                            (0.012, 0.03),
                            (0.004, 0.0315),
                        ],
                        18,
                    )
        if low:
            box("matte", ((x0 + x1) / 2, 0.05, front + 0.09), (w, 0.1, 0.02), 0)
            box(
                "laminate",
                ((x0 + x1) / 2, 0.925, 3.595),
                (w, 0.045, 0.71),
                0.008,
                3,
                grain="x",
            )
            box(
                "laminate",
                ((x0 + x1) / 2, 0.985, 3.94),
                (w, 0.08, 0.02),
                0.004,
                grain="x",
            )
    # Wall cabinet beyond the peninsula: one door, facing the aisle (+z), with a
    # milk-glass lamp on top.
    box("oak", (1.865, 1.83, 1.6), (0.67, 0.76, 0.3), 0.002, grain="y")
    shaker(1.865, 1.83, 1.757, 0.655, 0.74, (-0.295, -0.32), facing=1)
    lathe(
        "milk",
        (1.80, 2.21, 1.6),
        [
            (0.05, 0),
            (0.055, 0.01),
            (0.045, 0.05),
            (0.04, 0.07),
            (0.115, 0.075),
            (0.118, 0.1),
            (0.1, 0.17),
            (0.055, 0.215),
            (0.01, 0.225),
        ],
        36,
    )
    # Peninsula: ledge on a half wall, lower worktop, base units to the aisle.
    box("wall", (0.72, 0.53, 1.385), (2.32, 1.06, 0.16), 0.004)
    box("wall", (-0.425, 0.53, 1.71), (0.15, 1.06, 0.74), 0.004)
    box("trim", (0.72, 1.07, 1.30), (2.32, 0.035, 0.03), 0.006)
    box("trim", (-0.507, 1.07, 1.70), (0.03, 0.035, 0.76), 0.006)
    box("laminate", (0.605, 1.115, 1.33), (2.33, 0.04, 0.44), 0.012, 4, grain="x")
    box("laminate", (-0.415, 1.1149, 1.82), (0.29, 0.04, 0.56), 0.012, 4, grain="z")
    # The base units are open behind their doors, so the sink can hang inside.
    box("oak", (0.85, 0.40, 1.76), (2.38, 0.60, 0.55), 0, grain="y")
    box("oak", (0.85, 0.79, 2.033), (2.38, 0.18, 0.018), 0, grain="x")
    for x in (-0.33, 2.03):
        box("oak", (x, 0.79, 1.76), (0.018, 0.18, 0.55), 0, grain="y")
    box("matte", (0.85, 0.05, 1.98), (2.38, 0.1, 0.02), 0)
    top = box("laminate", (0.85, 0.915, 1.79), (2.4, 0.045, 0.66), 0.01, 4, grain="x")
    cut(top, (SINK[0], 0.915, SINK[1]), (0.80, 0.2, 0.50), 0.05)
    box("laminate", (0.85, 0.975, 1.475), (2.4, 0.08, 0.018), 0.004, grain="x")
    for i in range(5):
        if i == 0:
            continue
        cx = -0.1 + i * 0.475
        shaker(cx, 0.42, 2.05, 0.462, 0.6, ((0.19 if i % 2 else -0.19), 0.25), facing=1)
        box("oak", (cx, 0.81, 2.052), (0.462, 0.14, 0.022), 0.004, grain="x")
    box("steel", (-0.1, 0.47, 2.055), (0.46, 0.74, 0.03), 0.008)
    box("black", (-0.1, 0.8, 2.072), (0.46, 0.09, 0.012), 0.003)


# Centre of the cutout in the peninsula worktop.
SINK = (0.72, 1.80)


def sink():
    """Drop-in steel sink: a rim lapping the worktop and two deep bowls."""
    x, z = SINK
    deck = box("steel", (x, 0.9405, z), (0.84, 0.007, 0.54), 0.003, 3)
    bowl_w, bowl_d, dz = 0.345, 0.37, 0.045
    for s in (-1, 1):
        cx = x + s * 0.193
        cut(deck, (cx, 0.94, z + dz), (bowl_w, 0.1, bowl_d), 0.06)

        def basin(u, v, cx=cx):
            # Walls run down, round into the floor and slope to the drain.
            a = 2 * pi * u
            c, q = cos(a), sin(a)
            wall = min(1.0, v / 0.6)
            floor = max(0.0, (v - 0.6) / 0.4)
            k = (0.93 + 0.07 * (1 - wall**6)) * (1 - 0.94 * floor)
            soft = 0.32 + 0.68 * floor
            return (
                cx + (bowl_w / 2 + 0.002) * k * np.sign(c) * abs(c) ** soft,
                0.9435 - 0.172 * wall - 0.008 * floor,
                z + dz + (bowl_d / 2 + 0.002) * k * np.sign(q) * abs(q) ** soft,
            )

        surface(
            "steel", basin, 56, 20, "Basin", close_u=True, solid_form="bowl", sharp=0
        )
        lathe(
            "nickel",
            (cx, 0.7635, z + dz),
            [(0.043, 0), (0.044, 0.003), (0.034, 0.002), (0.004, 0.0)],
            28,
        )
        cyl("matte", (cx, 0.7665, z + dz), 0.026, 0.002, 20)
    # Single-lever tap on the deck behind the bowls.
    back = z - 0.205
    lathe(
        "nickel",
        (x, 0.944, back),
        [(0.032, 0), (0.033, 0.006), (0.025, 0.012), (0.024, 0.07), (0.02, 0.085)],
        28,
    )
    tube(
        "nickel",
        [
            (x, 0.985, back),
            (x, 1.03, back + 0.03),
            (x, 1.065, back + 0.09),
            (x, 1.066, back + 0.16),
            (x, 1.045, back + 0.2),
        ],
        0.0115,
        12,
    )
    cyl("nickel", (x, 1.034, back + 0.203), 0.014, 0.024, 20)
    tube(
        "nickel",
        [
            (x, 1.02, back),
            (x + 0.012, 1.06, back - 0.012),
            (x + 0.05, 1.105, back - 0.022),
        ],
        lambda t: 0.014 - 0.006 * t,
        10,
    )
    # Rice cooker, toaster and a mug along the splash.
    lathe(
        "steel",
        (1.40, 0.937, 1.65),
        [(0.12, 0), (0.135, 0.02), (0.135, 0.17), (0.13, 0.18)],
        40,
    )
    lathe(
        "black",
        (1.40, 1.117, 1.65),
        [
            (0.132, 0),
            (0.13, 0.03),
            (0.09, 0.06),
            (0.03, 0.068),
            (0.03, 0.085),
            (0.01, 0.09),
        ],
        40,
    )
    box("steel", (1.74, 1.03, 1.62), (0.27, 0.18, 0.17), 0.02, 4)
    for s in (-1, 1):
        box("black", (1.74, 1.1205, 1.62 + s * 0.035), (0.2, 0.002, 0.022), 0)
    # Flip waffle maker on its stand at the far end.
    with at(1.97, 0.937, 1.64, yaw=-0.5):
        box("black", (0, 0.01, 0), (0.17, 0.02, 0.2), 0.008, 3)
        box("black", (0, 0.095, -0.05), (0.05, 0.17, 0.05), 0.008, 3)
        lathe(
            "steel",
            (0, 0.15, -0.035),
            [(0.07, 0), (0.086, 0.012), (0.086, 0.058), (0.07, 0.07)],
            36,
            pitch=pi / 2 - 0.25,
        )
        box("black", (0, 0.245, -0.02), (0.075, 0.03, 0.06), 0.01, 3)
    mug(1.22, 0.937, 1.90)
    lathe(
        "paper",
        (-0.42, 1.136, 1.95),
        [(0.055, 0), (0.056, 0.002), (0.056, 0.26), (0.02, 0.262)],
        32,
    )


def mug(x, y, z):
    lathe(
        "porcelain",
        (x, y, z),
        [(0.03, 0), (0.036, 0.004), (0.04, 0.09), (0.036, 0.09), (0.032, 0.01)],
        28,
    )
    tube(
        "porcelain",
        [
            (x + 0.036, y + 0.075, z),
            (x + 0.066, y + 0.07, z),
            (x + 0.066, y + 0.03, z),
            (x + 0.035, y + 0.02, z),
        ],
        0.005,
        8,
    )


def appliances():
    # Range.
    x, z = 0.55, 3.6
    box("appliance", (x, 0.46, z), (0.755, 0.92, 0.66), 0.006)
    box("appliance", (x, 0.93, z - 0.015), (0.765, 0.03, 0.69), 0.01, 4)
    box("gloss", (x, 0.55, z - 0.335), (0.745, 0.5, 0.03), 0.008)
    box("appliance", (x, 0.18, z - 0.335), (0.745, 0.2, 0.025), 0.008)
    tube(
        "black",
        [
            (x - 0.33, 0.79, z - 0.35),
            (x - 0.32, 0.79, z - 0.39),
            (x + 0.32, 0.79, z - 0.39),
            (x + 0.33, 0.79, z - 0.35),
        ],
        0.012,
        10,
        3,
    )
    box("black", (x, 1.045, z + 0.295), (0.755, 0.215, 0.06), 0.01, 3, pitch=-0.16)
    with at(x, 1.065, z + 0.256, yaw=pi, pitch=0):
        card("print", (0, 0, 0.004), 0.15, 0.05, art(840, 490, 180, 60), pitch=-0.16)
    for i in (-0.31, -0.23, 0.31):
        lathe(
            "matte",
            (x + i, 1.06, z + 0.262),
            [(0.024, 0), (0.024, 0.012), (0.018, 0.016), (0.018, 0.026)],
            20,
            pitch=-pi / 2 - 0.16,
        )
    for dx, dz, r in [
        (-0.19, -0.16, 0.1),
        (0.19, -0.16, 0.078),
        (-0.19, 0.13, 0.078),
        (0.19, 0.13, 0.1),
    ]:
        lathe(
            "steel",
            (x + dx, 0.944, z + dz),
            [(r + 0.018, 0), (r + 0.016, 0.004), (r, 0.001), (0.02, -0.001)],
            40,
        )
        turns = 4 if r > 0.09 else 3
        pts = [
            (
                (0.02 + (r - 0.022) * t) * cos(t * turns * 2 * pi),
                0,
                (0.02 + (r - 0.022) * t) * sin(t * turns * 2 * pi),
            )
            for t in np.linspace(0, 1, turns * 16)
        ]
        with at(x + dx, 0.953, z + dz):
            tube("matte", pts, 0.0062, 6, 1, name="Coil")
    # Folded towels on the oven rail.
    for dx, m, h in [(0.17, "green", 0.36), (0.0, "check", 0.4), (-0.17, "red", 0.42)]:

        def towel(u, v, dx=dx, h=h):
            fold = 0.004 * sin(u * 14 + dx * 30) * min(1.0, 3 * abs(v - 0.4))
            s = (v - 0.4) * (h / 0.6)
            r = 0.0165
            arc = max(-pi / 2, min(pi / 2, s / r))
            drop = max(0, abs(s) - r * pi / 2)
            return (
                x + dx + 0.145 * (u - 0.5),
                0.79 + r * cos(arc) - drop,
                z - 0.39 - r * sin(arc) + fold,
            )

        surface(m, towel, 16, 40, "Towel", sharp=0)
    # Microwave.
    box("appliance", (x, 1.61, 3.74), (0.755, 0.41, 0.4), 0.012, 4)
    box("trim", (x + 0.09, 1.62, 3.538), (0.54, 0.38, 0.018), 0.01, 3)
    box("steel", (x + 0.12, 1.62, 3.5285), (0.4, 0.2, 0.003), 0.001)
    tube(
        "appliance",
        [
            (x - 0.135, 1.78, 3.53),
            (x - 0.135, 1.77, 3.49),
            (x - 0.135, 1.47, 3.49),
            (x - 0.135, 1.46, 3.53),
        ],
        0.011,
        10,
        3,
    )
    with at(x - 0.27, 1.62, 3.5385, yaw=pi):
        card("print", (0, 0, 0.0), 0.16, 0.32, art(880, 250, 140, 220))
    # Fridge.
    x = 2.03
    box("appliance", (x, 0.87, 3.59), (0.72, 1.7, 0.66), 0.012, 4)
    for y, h in ((0.59, 1.06), (1.43, 0.58)):
        box("appliance", (x, y, 3.225), (0.715, h, 0.07), 0.018, 5)
    for y0, y1 in ((0.72, 1.09), (1.17, 1.55)):
        tube(
            "appliance",
            [
                (x - 0.29, y0, 3.19),
                (x - 0.29, y0 + 0.03, 3.15),
                (x - 0.29, y1 - 0.03, 3.15),
                (x - 0.29, y1, 3.19),
            ],
            0.013,
            10,
            4,
        )
    # Bottles, crock and utensils by the range.
    for i, (m, h) in enumerate([("yellow", 0.12), ("lime", 0.1)]):
        lathe(
            "clear",
            (1.10 + i * 0.085, 0.948, 3.80),
            [(0.027, 0), (0.028, h + 0.02), (0.012, h + 0.05), (0.012, h + 0.065)],
            20,
            solid=False,
        )
        cyl(m, (1.10 + i * 0.085, 0.95 + h / 2, 3.80), 0.025, h, 18)
    lathe(
        "steel",
        (1.36, 0.948, 3.80),
        [(0.05, 0), (0.052, 0.13), (0.049, 0.13), (0.047, 0.02)],
        28,
    )
    for i in range(4):
        a = i * 1.6
        tube(
            "black",
            [(1.36, 0.97, 3.80), (1.36 + 0.05 * cos(a), 1.19, 3.80 + 0.03 * sin(a))],
            0.005,
            6,
            1,
        )
        ball(
            "black",
            (1.36 + 0.055 * cos(a), 1.215, 3.80 + 0.033 * sin(a)),
            (0.026, 0.036, 0.008),
            seg=12,
        )
    # Air-fryer oven on the other side, controls toward the wall.
    box("steel", (-0.11, 1.081, 3.70), (0.42, 0.25, 0.34), 0.014, 4)
    box("gloss", (-0.06, 1.055, 3.527), (0.29, 0.17, 0.006), 0.002)
    tube(
        "nickel",
        [
            (-0.18, 1.155, 3.525),
            (-0.18, 1.155, 3.495),
            (0.06, 1.155, 3.495),
            (0.06, 1.155, 3.525),
        ],
        0.007,
        8,
        2,
    )
    for i in range(3):
        lathe(
            "nickel",
            (-0.272, 1.02 + i * 0.06, 3.529),
            [(0.017, 0), (0.017, 0.01), (0.012, 0.016)],
            18,
            pitch=-pi / 2,
        )
    for dx in (-0.17, 0.17):
        for dz in (-0.12, 0.12):
            cyl("black", (-0.11 + dx, 0.952, 3.70 + dz), 0.014, 0.012, 12)


def hall():
    """The staircase to the upper bedroom, behind its curtain, and the door."""

    # Rust curtain from ceiling to floor across the opening.
    def curtain(u, v):
        fold = 0.026 * sin(u * 2 * pi * 8 + 0.6 * sin(3 * v)) * (0.65 + 0.35 * (1 - v))
        fold += 0.008 * sin(u * 47 + 3 * v)
        return (
            3.655 + fold,
            0.02 + 2.36 * v,
            2.93 + 1.08 * u + 0.012 * sin(5 * v + 9 * u),
        )

    surface("curtain", curtain, 120, 10, "Curtain", sharp=0)
    tube("black", [(3.655, 2.4, 2.88), (3.655, 2.4, 4.04)], 0.008, 8, 1)
    for z in (2.89, 4.03):
        box("black", (3.70, 2.4, z), (0.09, 0.014, 0.014), 0.002)
    # Enclosed flight rising away from the kitchen; the scan took it for a
    # window. Only its first steps show past the curtain's edge.
    for i in range(6):
        y = 0.19 * (i + 1)
        x = 3.93 + 0.255 * i
        box("mat", (x + 0.13, y - 0.02, 3.455), (0.285, 0.04, 0.80), 0.012, 3)
        box("trim", (x + 0.012, y - 0.115, 3.455), (0.02, 0.15, 0.80), 0)
    for z in (3.035, 3.875):
        box("wall", (4.67, 1.25, z), (1.56, 2.5, 0.04), 0)
        box(
            "oak",
            (4.68, 1.02, z + (0.034 if z < 3.4 else -0.034)),
            (1.5, 0.05, 0.035),
            0.012,
            3,
            roll=0.64,
        )
    box("wall", (5.46, 1.25, 3.455), (0.04, 2.5, 0.88), 0)
    # Entrance: exit sign over the door and a mat in front of it.
    box("ivory", (3.085, 2.27, 4.98), (0.31, 0.19, 0.05), 0.008, 3)
    with at(3.085, 2.27, 4.953, yaw=pi):
        card("print", (0, 0, 0), 0.28, 0.14, art(840, 560, 180, 90))
    box("matte", (3.06, 0.008, 4.62), (0.76, 0.014, 0.46), 0.004)
    with at(3.06, 0.0158, 4.62, yaw=pi):
        card("print", (0, 0, 0), 0.72, 0.42, art(840, 660, 180, 105), pitch=-pi / 2)
    # Ceiling panel light and detectors.
    box("trim", (0.75, 2.49, 2.65), (1.25, 0.04, 0.33), 0.004)
    box("milk", (0.75, 2.469, 2.65), (1.19, 0.004, 0.27), 0)
    for x, z in ((2.4, 0.6), (-1.0, 0.2)):
        lathe("trim", (x, 2.478, z), [(0.03, 0), (0.06, 0.008), (0.066, 0.032)], 32)


def cord(points, r=0.0028, mat="cable", steps=6):
    tube(mat, points, r, 6, steps, name="Cord")


def plug(x, y, z, mat="cable", size=(0.028, 0.036, 0.04)):
    box(mat, (x, y, z), size, 0.006, 2, name="Plug")


def snaking(start, end, sag, wander, seed, n=9, y=0.006):
    """A slack cable lying on the floor between two points."""
    r = np.random.default_rng(seed)
    a, b = np.array(start), np.array(end)
    side = np.array([-(b - a)[1], (b - a)[0]])
    side = side / max(1e-6, np.linalg.norm(side))
    out = []
    for t in np.linspace(0, 1, n):
        p = (
            a
            + (b - a) * t
            + side * (sag * sin(pi * t) + wander * r.normal() * sin(pi * t))
        )
        out.append((p[0], y, p[1]))
    return out


def cables():
    """What powers everything: the giveaway of a room people live in."""
    # Window lamp: over the sill, down the wall, along the skirting.
    cord(
        [
            (-5.42, 0.72, 0.93),
            (-5.36, 0.715, 0.86),
            (-5.31, 0.69, 0.82),
            (-5.35, 0.5, 0.72),
            (-5.362, 0.36, 0.56),
            (-5.365, 0.345, 0.46),
        ],
        mat="ivory",
    )
    plug(-5.36, 0.345, 0.44, "ivory")
    # Power strip beside the floor lamp with its knot of leads.
    with at(-4.62, 0.02, -2.03, yaw=0.12):
        box("ivory", (0, 0, 0), (0.32, 0.034, 0.055), 0.006, 2)
        for i in range(4):
            box(
                "cable" if i % 3 else "ivory",
                (-0.11 + i * 0.065, 0.032, 0),
                (0.034, 0.04, 0.042),
                0.007,
                2,
            )
    for i, (end, sag) in enumerate(
        [
            ((-4.96, -1.92), 0.10),
            ((-5.14, -1.72), -0.16),
            ((-5.18, -1.25), 0.12),
            ((-4.95, -2.2), 0.05),
        ]
    ):
        cord(
            [
                (-4.7 + i * 0.05, 0.05, -2.03),
                (-4.7 + i * 0.05, 0.075, -2.0),
                *snaking((-4.72 + i * 0.05, -1.95), end, sag, 0.05, 40 + i),
            ],
            0.0032,
        )
    loop = [
        (-4.42 + 0.075 * cos(a) + 0.01 * a, 0.008 + 0.0035 * a, -1.93 + 0.06 * sin(a))
        for a in np.linspace(0, 15, 34)
    ]
    tube("cable", loop, 0.003, 6, 2, name="Cord")
    cord(
        [
            (-4.47, 0.022, -2.03),
            *snaking((-4.4, -2.05), (-3.72, -2.24), -0.05, 0.03, 9),
        ],
        0.004,
        "ivory",
    )
    cord(
        [(-3.72, 0.02, -2.24), (-3.7, 0.2, -2.262), (-3.695, 0.35, -2.27)],
        0.004,
        "ivory",
    )
    plug(-3.695, 0.36, -2.262, "ivory")
    # Window strip: receiver, supply and drooping lead, as in the photo.
    box("ivory", (-4.58, 1.96, -2.268), (0.05, 0.14, 0.022), 0.004)
    cord(
        [(-4.555, 2.215, -2.2), (-4.575, 2.16, -2.255), (-4.58, 2.02, -2.262)],
        0.0022,
        "ivory",
    )
    cord(
        [
            (-4.58, 1.9, -2.266),
            (-4.592, 1.6, -2.268),
            (-4.57, 1.3, -2.268),
            (-4.585, 1.05, -2.268),
        ],
        0.0022,
    )
    box("cable", (-4.585, 0.98, -2.262), (0.044, 0.13, 0.032), 0.006, 2)
    cord(
        [
            (-4.585, 0.92, -2.266),
            (-4.62, 0.7, -2.262),
            (-4.70, 0.48, -2.25),
            (-4.66, 0.33, -2.24),
            (-4.56, 0.30, -2.25),
            (-4.53, 0.36, -2.268),
        ],
        0.003,
    )
    plug(-4.53, 0.36, -2.262)
    # Fine lead bridging the two window strips.
    cord(
        [
            (-3.7, 2.21, -2.2),
            (-3.55, 2.24, -2.266),
            (-3.29, 2.215, -2.268),
            (-3.03, 2.24, -2.266),
            (-2.88, 2.215, -2.2),
        ],
        0.0018,
        "sage",
    )
    # Couch bars: one feed drops behind the cushions.
    cord(
        [
            (-4.6, 1.23, 1.645),
            (-4.62, 1.12, 1.668),
            (-4.63, 0.98, 1.67),
            (-4.62, 0.8, 1.665),
        ],
        0.003,
        "ivory",
    )
    box("ivory", (-4.62, 1.13, 1.668), (0.06, 0.03, 0.018), 0.004)
    # Counter strip supply on the outer half wall.
    cord([(-0.545, 1.09, 2.02), (-0.512, 1.03, 2.0), (-0.508, 0.92, 2.0)], 0.0022)
    box("cable", (-0.52, 0.85, 2.0), (0.028, 0.12, 0.044), 0.006, 2)
    cord(
        [
            (-0.512, 0.79, 2.0),
            (-0.51, 0.5, 1.98),
            (-0.55, 0.12, 1.94),
            (-0.62, 0.008, 1.86),
            (-0.60, 0.007, 1.74),
        ],
        0.003,
    )
    # Television aerial and leads.
    with at(-5.2, 0.392, -1.6):
        lathe(
            "cable",
            (0, 0, 0),
            [(0.045, 0), (0.05, 0.004), (0.045, 0.02), (0.015, 0.026)],
            24,
        )
        for dz in (-0.05, 0.03):
            tube("nickel", [(0, 0.02, dz * 0.2), (0.0, 0.52, dz)], 0.0016, 5, 1)
        tube(
            "nickel",
            [
                (0.0, 0.1 + 0.075 * sin(a), 0.075 * cos(a) + 0.07)
                for a in np.linspace(0, 2 * pi, 18, endpoint=False)
            ],
            0.0016,
            5,
            2,
            closed=True,
        )
    cord(
        [
            (-5.27, 0.6, -0.7),
            (-5.33, 0.45, -0.72),
            (-5.35, 0.3, -0.62),
            (-5.345, 0.12, -0.52),
            (-5.3, 0.008, -0.38),
            (-5.34, 0.007, -0.2),
        ]
    )


def lived_in():
    """Tidy, but not staged."""

    # Half-eaten bag of crisps on the return: puffed middle, crimped ends.
    def bag_of(u, v):
        a = 2 * pi * u
        c, q = cos(a), sin(a)
        puff = 0.030 * max(0.0, sin(pi * v)) ** 0.55 * (1.15 - 0.5 * v) + 0.0012
        crease = (
            0.003 * sin(26 * u + 9 * v) * sin(19 * v + 2) * min(1.0, 6 * min(v, 1 - v))
        )
        half = 0.105 - 0.012 * sin(pi * v)
        return (
            half * np.sign(c) * abs(c) ** 0.75,
            puff * q + crease + puff,
            0.31 * (v - 0.5),
        )

    def label(u, v):
        # Front and back both carry the whole design.
        across = 0.5 + 0.5 * cos(2 * pi * u)
        r0 = art(840, 780, 180, 240)
        return (r0[0] + (r0[2] - r0[0]) * across, r0[1] + (r0[3] - r0[1]) * (1 - v))

    with at(-2.02, 0.512, -0.36, yaw=1.15, pitch=0.03):
        surface("print", bag_of, 40, 26, "Snack bag", close_u=True, uv=label, sharp=0)
    # Coffee table: glass, coaster and a mug.
    with at(-3.1, 0.465, -0.42):
        cyl("kraft", (0.12, 0.003, -0.27), 0.047, 0.006, 32)
        mug(0.12, 0.007, -0.27)
        tumbler(-0.33, 0, 0.1, 0.034, 0.12)
        cyl("terracotta", (-0.33, 0.028, 0.1), 0.029, 0.05, 20)
    # Phone and a folded receipt on the couch arm.
    box("gloss", (-4.71, 0.634, 0.97), (0.075, 0.008, 0.155), 0.003, 2, yaw=0.35)
    # Bins at the end of the breakfast bar.
    for x, w, d, h, lid in (
        (-0.18, 0.40, 0.29, 0.62, True),
        (0.19, 0.25, 0.27, 0.56, False),
    ):

        def side(u, v, w=w, d=d, h=h, x=x):
            a = 2 * pi * u
            c, q = cos(a), sin(a)
            k = 0.86 + 0.14 * v
            return (
                x + w / 2 * k * np.sign(c) * abs(c) ** 0.35,
                h * v,
                1.283 - 0.52 * d + d / 2 * k * np.sign(q) * abs(q) ** 0.35,
            )

        surface("matte", side, 40, 6, "Bin", close_u=True, sharp=0)
        if lid:

            def dome(u, v, w=w, d=d, h=h, x=x):
                a = 2 * pi * u
                c, q = cos(a), sin(a)
                k = 1.04 * (1 - v**3) + 0.001
                return (
                    x + w / 2 * k * np.sign(c) * abs(c) ** 0.4,
                    h - 0.02 + 0.075 * sin(pi / 2 * min(1, v * 1.4)),
                    1.283 - 0.52 * d + d / 2 * k * np.sign(q) * abs(q) ** 0.4,
                )

            surface("black", dome, 40, 7, "Bin lid", close_u=True, sharp=50)
    pillow("paper", (0.19, 0.57, 1.143), 0.24, 0.25, 0.10, 33, step=0.02, pitch=-pi / 2)

    # A paper bag for the recycling, slightly slumped.
    def bag(u, v):
        a = 2 * pi * u
        c, q = cos(a), sin(a)
        crease = 0.006 * sin(9 * a + 6 * v) + 0.004 * sin(23 * v + 3 * a)
        return (
            -0.56 + (0.135 + crease) * np.sign(c) * abs(c) ** 0.25 + 0.02 * v * v,
            0.40 * v,
            1.19 + (0.085 + crease) * np.sign(q) * abs(q) ** 0.25,
        )

    surface("kraft", bag, 48, 16, "Bag", close_u=True, sharp=35)
    # Dining table: post, a woven caddy and spray cleaner.
    y = 0.781
    for i in range(7):
        box(
            ["paper", "ivory", "paper", "kraft"][i % 4],
            (0.24, y + 0.002 + i * 0.0034, -0.95),
            (0.23 - 0.012 * (i % 3), 0.0028, 0.17 + 0.02 * (i % 2)),
            0,
            yaw=0.5 + 0.13 * sin(i * 2.4),
        )
    with at(0.92, y, -1.38, yaw=-0.2):
        for s in (-1, 1):
            box("mat", (0, 0.05, s * 0.09), (0.28, 0.1, 0.007), 0.002)
            box("mat", (s * 0.14, 0.05, 0), (0.007, 0.1, 0.18), 0.002)
        box("mat", (0, 0.005, 0), (0.28, 0.008, 0.18), 0)
        for i, m in enumerate(["red", "sage", "ivory", "blue"]):
            box(
                m,
                (-0.09 + i * 0.058, 0.075, 0.01 * (-1) ** i),
                (0.045, 0.12, 0.10),
                0.004,
                yaw=0.1 * i,
            )
    lathe(
        "yellow",
        (1.17, y, -0.98),
        [(0.034, 0), (0.038, 0.01), (0.038, 0.11), (0.016, 0.16), (0.014, 0.185)],
        24,
    )
    box("ivory", (1.165, y + 0.2, -0.98), (0.075, 0.032, 0.022), 0.006, 2)
    box("red", (1.145, y + 0.175, -0.98), (0.012, 0.04, 0.012), 0.003)
    # Kitchen: cereal and noodle boxes above the cabinets, bread on the fridge.
    for i in range(5):
        box(
            ["green", "red", "yellow", "green", "blue"][i],
            (0.99 + i * 0.13, 2.36, 3.76),
            (0.115, 0.17, 0.2),
            0.002,
            yaw=0.05 * sin(i * 3),
        )
    pillow("kraft", (1.92, 1.79, 3.5), 0.30, 0.16, 0.13, 35, step=0.018, pitch=-pi / 2)
    box("red", (2.18, 1.80, 3.55), (0.17, 0.15, 0.2), 0.003)
    # Dish rack, soap and a sponge by the sink.
    with at(0.0, 0.9275, 1.83):
        for i in range(9):
            tube(
                "cable",
                [
                    (-0.16 + i * 0.04, 0.012, -0.14),
                    (-0.16 + i * 0.04, 0.012, 0.14),
                    (-0.16 + i * 0.04, 0.1, 0.16),
                ],
                0.0017,
                5,
                1,
            )
        for x_ in (-0.18, 0.18):
            tube(
                "cable",
                [
                    (x_, 0.012, -0.14),
                    (x_, 0.1, -0.15),
                    (x_, 0.1, 0.16),
                    (x_, 0.012, 0.14),
                ],
                0.0025,
                5,
                1,
            )
        tube("cable", [(-0.18, 0.1, -0.15), (0.18, 0.1, -0.15)], 0.0025, 5, 1)
        for z_ in (-0.14, 0.16):
            tube(
                "cable",
                [
                    (-0.18, 0.1 if z_ > 0 else 0.012, z_),
                    (0.18, 0.1 if z_ > 0 else 0.012, z_),
                ],
                0.0025,
                5,
                1,
            )
        for i in range(4):
            with at(-0.1 + i * 0.045, 0.115, 0.0, roll=pi / 2 - 0.16):
                plate((0, 0, 0), 0.1)
        mug(0.12, 0.016, -0.05)
    lathe(
        "blue",
        (0.28, 0.938, 1.6),
        [(0.027, 0), (0.03, 0.01), (0.028, 0.13), (0.012, 0.16), (0.012, 0.18)],
        20,
    )
    box("yellow", (0.42, 0.95, 1.585), (0.1, 0.028, 0.066), 0.006, 2)
    box("mat", (0.6, 0.008, 2.92), (0.98, 0.016, 0.46), 0.007, 2)


def lighting_rails():
    """Aluminium channels behind the opal covers in installation.js."""
    for x in (-2.78, -3.04, -3.3, -3.56, -3.82, -4.08, -4.34, -4.6):
        box("aluminium", (x, 1.73, 1.654), (0.026, 1.0, 0.026), 0.003, name="Rail")
        for y in (1.42, 2.04):
            box("aluminium", (x, y, 1.673), (0.02, 0.05, 0.016), 0.002)
        for y in (1.2325, 2.2275):
            box("aluminium", (x, y, 1.643), (0.026, 0.006, 0.048), 0.002, name="Rail")
    for a, b in ((-4.55, -3.71), (-2.87, -1.99)):
        box(
            "aluminium",
            ((a + b) / 2, 2.2185, -2.166),
            (b - a + 0.012, 0.005, 0.024),
            0.001,
        )
    box("aluminium", (-0.2247, 2.273, -2.17), (2.055, 0.006, 0.024), 0.001)


for build in (
    sofa,
    sectional,
    throw,
    armchair,
    coffee_table,
    tv_wall,
    record_cabinet,
    sideboard,
    utility_shelf,
    dining,
    floor_lamp,
    tulip_lamp,
    neon,
    side_table,
    walls,
    fan,
    pendants,
    windows,
    slider,
    air_conditioner,
    rug,
    dining_rug,
    skirting,
    interior_doors,
    cabinets,
    sink,
    appliances,
    hall,
    cables,
    lived_in,
    lighting_rails,
):
    before = len(bpy.data.objects)
    build()
    for ob in bpy.data.objects:
        if "part" not in ob:
            ob["part"] = build.__name__
    print(f"{build.__name__}: {len(bpy.data.objects) - before} parts", flush=True)

(work / "materials.json").write_text(json.dumps(kit.MATERIALS, indent=1))
tris = sum(len(p.vertices) - 2 for ob in bpy.data.objects for p in ob.data.polygons)
print("triangles", tris)
bpy.ops.wm.save_as_mainfile(filepath=str(work / "room.blend"), compress=True)
