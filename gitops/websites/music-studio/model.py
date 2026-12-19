"""Build Studio's editable furnishing collections in Blender (see the runbook)."""

import gzip
import json
import sys
from math import cos, exp, pi, sin, sqrt
from pathlib import Path

import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
site = Path(__file__).parent
private = Path(sys.argv[sys.argv.index("--") + 1]).resolve()
materials = {}
templates = {}


def collection(name):
    group = bpy.data.collections.new(name)
    scene.collection.children.link(group)
    return group


def xyz(p):
    # Studio uses metres with +Y up. Blender uses +Z up.
    x, y, z = p
    return (x, -z, y)


def material(name, hexcode):
    m = bpy.data.materials.new(name)
    m.diffuse_color = tuple(
        ((hexcode >> shift & 255) / 255) ** 2.2 for shift in (16, 8, 0)
    ) + (1,)
    m.roughness = 0.91 if name.startswith("fabric") else 0.43
    m.use_nodes = True
    shader = m.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = m.diffuse_color
    shader.inputs["Roughness"].default_value = m.roughness
    shader.inputs["Metallic"].default_value = 0.46 if name.startswith("metal") else 0
    materials[name] = m


for name, c in {
    "fabric-pine": 0x245F56,
    "fabric-fog": 0xB8B9C3,
    "fabric-linen": 0xF5EAD3,
    "fabric-rust": 0xE16031,
    "fabric-knit": 0xF0A480,
    "wood-oak": 0xC39569,
    "wood-walnut": 0x42312B,
    "metal-charcoal": 0x363338,
    "metal-brass": 0xDAB47B,
    "metal-chrome": 0xBFC6D0,
    "stone-quartz": 0xFFF8E9,
    "wood-honey": 0xD89D6B,
}.items():
    material(name, c)


def place(name, pos, mat, make, scale=(1, 1, 1), yaw=0, pitch=0, roll=0):
    key = name, mat
    if key not in templates:
        vertices, faces = make()
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([xyz(v) for v in vertices], [], faces)
        mesh.materials.append(materials[mat])
        mesh.update()
        for poly in mesh.polygons:
            poly.use_smooth = True
        templates[key] = mesh
    obj = bpy.data.objects.new(name, templates[key])
    group.objects.link(obj)
    obj.location = xyz(pos)
    obj.scale = scale[0], scale[2], scale[1]
    obj.rotation_euler = (pitch, -roll, yaw)
    return obj


def fabric(form):
    # Round a six-sided grid with shared edge vertices, then sculpt tension
    # folds, piping channels, seat depressions and pinched pillow corners.
    n = {"back": 22, "pillow": 20, "seat": 16, "arm": 14}.get(form, 8)
    vertices, faces, indices = [], [], {}

    def vertex(q):
        if q in indices:
            return indices[q]
        u, v, w = [2 * t / n - 1 for t in q]
        if form == "rail":
            u, v, w = [-cos(pi * t / n) for t in q]
        a, b, c = (abs(u), abs(v), abs(w))
        r = 0.36 if form in ("pillow", "back") else 0.24
        if form == "rail":
            r = 0.055
        core = Vector([max(r - 1, min(1 - r, t)) for t in (u, v, w)])
        normal = (Vector((u, v, w)) - core).normalized()
        x, y, z = core + normal * r
        edge = max(a, b)
        if form in ("back", "pillow"):
            pillow = form == "pillow"
            bulge = (1 - u * u) * (1 - v * v)
            x *= 1 + 0.044 * (1 - b * b) - (0.11 if pillow else 0.025) * (1 - a * a) * b
            y *= 1 + (0.04 if pillow else 0.08) * (1 - a * a)
            z *= 0.84 + 0.31 * bulge
            if pillow:
                z *= 1 - 0.55 * (a * b) ** 2
                y += 0.079 * sin(3 * u + 1) * b**4
                x += 0.052 * sin(v * 5) * a**4
            else:
                z -= (
                    w
                    * 0.29
                    * sum(
                        exp(-19 * (u - k) ** 2 - 26 * (v - 0.18) ** 2)
                        for k in (-0.47, 0.47)
                    )
                )
                z -= w * 0.075 * exp(-60 * (v + 0.52 + 0.073 * sin(u * 4)) ** 2)
            z += w * (
                0.045 * sin(u * 30 + v * 4) * b**6 + 0.036 * sin(v * 27 - u * 3) * a**6
            )
            z -= w * 0.048 * exp(-190 * (edge - 0.82) ** 2)
        if form == "seat":
            y += v * (
                0.15 * (1 - a * a) * (1 - c * c)
                - 0.19 * exp(-3 * (u * u + (w - 0.19) ** 2))
            )
            z += w * (
                0.017 * sin(18 * x + 2 * v) * b**4 - 0.022 * exp(-90 * (b - 0.72) ** 2)
            )
        if form == "arm":
            x *= 1 + 0.11 * exp(-12 * (v - 0.67) ** 2)
            y += 0.052 * w + 0.025 * sin(15 * w) * a**3
        indices[q] = len(vertices)
        vertices.append((x, y, z))
        return indices[q]

    for axis in range(3):
        for side in (0, n):
            for i in range(n):
                for j in range(n):
                    face = []
                    for a, b in ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)):
                        q = (side, a, b)
                        face.append(vertex(q[-axis:] + q[:-axis]))
                    faces.append(face if side else face[::-1])
    return vertices, faces


def pad(form, mat, pos, size, **angles):
    place(form, pos, mat, lambda: fabric(form), tuple(t / 2 for t in size), **angles)


def turned(profile, segments=24):
    # Profile runs from the underside to the lip. Slightly bevel the rims.
    vs = [
        (r * cos(i * 2 * pi / segments), y, r * sin(i * 2 * pi / segments))
        for y, r in profile
        for i in range(segments)
    ]
    fs = []
    for j in range(len(profile) - 1):
        for i in range(segments):
            a = j * segments + i
            b = j * segments + (i + 1) % segments
            fs.append((a, a + segments, b + segments, b))
    fs.extend(
        [list(range(segments)), list(range(len(vs) - 1, len(vs) - segments - 1, -1))]
    )
    return vs, fs


def spindle(pos, mat, height, radius, **angles):
    profile = [
        (0, 0.68),
        (0.06, 0.84),
        (0.13, 0.64),
        (0.23, 0.92),
        (0.32, 0.61),
        (0.69, 0.64),
        (0.76, 1),
        (0.82, 0.9),
        (0.87, 0.69),
        (1, 0.76),
    ]
    place(
        "Spindle",
        pos,
        mat,
        lambda: turned(profile, 12),
        (radius, height, radius),
        **angles,
    )


group = collection("seating")
for x, z, n, d, mat in [
    (-3.69, 1.16, 3, 1, "fabric-pine"),
    (-4.13, -1.81, 1, -1, "fabric-linen"),
]:
    if n == 1:
        pad("seat", mat, (x, 0.456, z), (0.739, 0.142, 0.74))
        pad("back", mat, (x, 0.721, z - 0.291), (0.731, 0.559, 0.146), pitch=-0.15)
        place(
            "Swivel base",
            (x, 0, z),
            "metal-charcoal",
            lambda: turned(
                [
                    (0, 0.235),
                    (0.024, 0.237),
                    (0.04, 0.081),
                    (0.068, 0.034),
                    (0.37, 0.031),
                    (0.408, 0.15),
                ]
            ),
        )
        continue
    pad("base", mat, (x, 0.22, z), (0.7 * n + 0.159, 0.276, 0.876))
    pad("base", mat, (x, 0.606, z + d * 0.365), (0.7 * n + 0.112, 0.619, 0.182))
    for j in range(n):
        u = x + 0.7 * (j - (n - 1) / 2)
        pad("seat", mat, (u, 0.423, z - d * 0.071), (0.705, 0.178, 0.741))
        pad(
            "back",
            mat,
            (u, 0.716, z + d * 0.211),
            (0.708, 0.519, 0.253),
            pitch=d * 0.177,
            roll=0.018 * sin(j * 4),
        )
    for side in (-1, 1):
        pad(
            "arm",
            mat,
            (x + side * (0.35 * n + 0.071), 0.414, z),
            (0.166, 0.533, 0.912),
        )
        for end in (-1, 1):
            spindle(
                (x + side * 0.312 * n, 0, z + end * 0.31), "wood-walnut", 0.104, 0.046
            )


# One grey sectional. The window run owns the corner. Split the frame at
# the inside turn so Walk and floor shadows leave the open part of the L clear.
fog = "fabric-fog"
turn = -1.362
outer = -1.414
front = 0.08
left = -3.44
inner = -2.29
mid = (turn + front) / 2
span = front - turn
pad("base", fog, ((left + outer) / 2, 0.22, -1.8), (outer - left, 0.276, 0.876))
pad("base", fog, ((inner + outer) / 2, 0.22, mid), (outer - inner, 0.276, span + 0.02))
pad("base", fog, ((left + outer) / 2, 0.606, -2.165), (outer - left, 0.619, 0.182))
pad("base", fog, (-1.499, 0.606, -1.0), (0.182, 0.619, 2.16))
pad("arm", fog, (-3.431, 0.414, -1.8), (0.166, 0.533, 0.912))
for u in (-2.91, -2.03):
    pad("seat", fog, (u, 0.423, -1.729), (0.888, 0.178, 0.741))
    pad("back", fog, (u, 0.716, -2.011), (0.88, 0.519, 0.253), pitch=-0.177)
for z in (mid - span / 4, mid + span / 4):
    pad("seat", fog, (-1.923, 0.423, z), (0.741, 0.178, span / 2 + 0.008), yaw=pi / 2)
for z in (-1.49, -0.86, -0.23):
    pad("back", fog, (-1.67, 0.716, z), (0.63, 0.519, 0.253), pitch=0.177, yaw=pi / 2)
for x, z in [
    (-3.32, -2.11),
    (-3.32, -1.49),
    (-1.54, -2.11),
    (-2.16, -1.48),
    (-1.54, -0.026),
    (-2.16, -0.026),
]:
    spindle((x, 0, z), "wood-walnut", 0.104, 0.046)

group = collection("textiles")
for x, z, a in [(-3.058, -1.664, -0.3), (-2.671, -1.665, 0.278)]:
    pad(
        "pillow",
        "fabric-rust",
        (x, 0.683, z),
        (0.449, 0.428, 0.225),
        pitch=-0.354,
        roll=a,
    )


def blanket():
    # Wrap a rippled sheet continuously from the seat over the return back cushions.
    vs, fs = [], []
    n = 52
    for j in range(33):
        t = j / 32
        for i in range(n + 1):
            u = i / n
            r = (
                0.014 * sin(35 * u + 3 * t)
                + 0.008 * cos(69 * u - 4 * t)
                + 0.019 * sin(16 * u - t)
            )
            if j <= 10:
                x, y = -1.982 + 0.162 * j / 10, 0.536 + 0.392 * (j / 10) ** 2
            elif j <= 20:
                a = pi * (j - 10) / 10
                x, y = -1.595 - 0.225 * cos(a), 0.928 + 0.149 * sin(a)
            else:
                x, y = (
                    -1.37 + 0.009 * sin(t * 12),
                    0.928 - (0.660 + 0.058 * cos(9 * u)) * (j - 20) / 12,
                )
            vs.append(
                (
                    x - r * cos(t * pi),
                    y + r * sin(t * pi),
                    -0.988 + u * 1.027 + 0.033 * cos(t * 6),
                )
            )
            if i * j:
                k = len(vs) - 1
                fs.append((k - n - 2, k - 1, k, k - n - 1))
    return vs, fs


place("Fisherman rib throw", (0, 0, 0), "fabric-knit", blanket)
for i in range(55):
    u = i / 54
    spindle(
        (
            -1.375
            + 0.014 * sin(35 * u + 3)
            + 0.008 * cos(69 * u - 4)
            + 0.019 * sin(16 * u - 1),
            0.202 - 0.058 * cos(9 * u),
            -0.956 + 1.027 * u,
        ),
        "fabric-knit",
        0.073,
        0.005,
    )

group = collection("joinery")
oak = "wood-oak"
place(
    "Dining pedestal",
    (0.71, 0, -1.14),
    oak,
    lambda: turned(
        [
            (0, 0.24),
            (0.052, 0.253),
            (0.08, 0.19),
            (0.11, 0.124),
            (0.142, 0.14),
            (0.177, 0.122),
            (0.22, 0.074),
            (0.337, 0.11),
            (0.42, 0.108),
            (0.504, 0.067),
            (0.538, 0.085),
            (0.584, 0.064),
            (0.675, 0.083),
            (0.763, 0.287),
        ],
        48,
    ),
)
for x, y, z, r, m in [
    (0.71, 0.8, -1.14, 0.69, oak),
    (-3.1, 0.46, -0.54, 0.49, "wood-walnut"),
]:
    place(
        "Bullnose tabletop",
        (x, y, z),
        m,
        lambda: turned(
            [
                (-0.031, 0.946),
                (-0.021, 0.95),
                (-0.015, 0.983),
                (-0.01, 0.984),
                (0, 0.999),
                (0.016, 1),
                (0.027, 0.991),
                (0.031, 0.978),
                (0.031, 0.935),
            ],
            80,
        ),
        (r, 1, r),
    )
for j in range(4):
    a = pi * j / 2

    def at(u, v, y, a=a):
        return (0.71 + u * cos(a) + v * sin(a), y, -1.14 + v * cos(a) - u * sin(a))

    place(
        "Saddle seat",
        at(0, 0.775, 0.457),
        oak,
        lambda: turned(
            [
                (-0.04, 0.193),
                (-0.033, 0.223),
                (-0.012, 0.234),
                (0.015, 0.229),
                (0.027, 0.209),
                (0.024, 0.189),
                (0.007, 0.119),
                (0, 0.04),
            ],
            40,
        ),
        (1, 1, 0.917),
        yaw=a,
    )
    for u in (-0.15, 0.15):
        for v in (-0.129, 0.129):
            spindle(
                at(u, 0.775 + v, 0.008),
                oak,
                0.431,
                0.029,
                yaw=a,
                pitch=-v * 0.54,
                roll=u * 0.56,
            )
    for i in range(-3, 4):
        spindle(
            at(i * 0.047, 0.92 - 0.003 * i * i, 0.452),
            oak,
            0.541,
            0.019 if abs(i) < 3 else 0.026,
            yaw=a,
            pitch=0.181,
            roll=-0.034 * i,
        )

    def bow():
        vs, fs = [], []
        for i in range(21):
            u = i / 10 - 1
            for j in range(12):
                b = j * pi / 6
                vs.append(
                    (
                        0.248 * u,
                        0.964 + 0.038 * cos(b) + 0.039 * (1 - u * u),
                        0.985 - 0.055 * u * u + 0.021 * sin(b),
                    )
                )
                if i:
                    k = i * 12 + j
                    f = i * 12 + (j + 1) % 12
                    fs.append((k - 12, f - 12, f, k))
        return vs, fs

    place("Bentwood crest", at(0, 0, 0), oak, bow, yaw=a)
    spindle(
        (-3.1 + 0.357 * sin(a + 0.55), 0.017, -0.54 + 0.357 * cos(a + 0.55)),
        "wood-walnut",
        0.423,
        0.029,
        yaw=a + 0.55,
        pitch=-0.238,
    )


# Kitchen cabinetry and small appliances. Keep each panel independently editable.
def panel(pos, size, mat):
    place("Raised panel", pos, mat, lambda: fabric("rail"), tuple(t / 2 for t in size))


for x, y, z, w, h in [
    (-0.08, 1.845, 3.529, 0.421, 0.748),
    (1.3, 1.835, 3.54, 0.645, 0.762),
    (1.305, 0.48, 3.201, 0.612, 0.846),
    (-0.105, 0.48, 3.181, 0.395, 0.834),
    (0.547, 2.04, 3.54, 0.736, 0.386),
]:
    for side in [-1, 1]:
        cx = x + side * w * 0.25
        panel((cx, y, z), (w * 0.49, h, 0.034), "wood-honey")
        panel((cx, y, z - 0.017), (w * 0.49 - 0.071, h - 0.08, 0.026), oak)
        for dx in [-1, 1]:
            panel(
                (cx + dx * (w * 0.245 - 0.015), y, z - 0.024),
                (0.027, h, 0.021),
                "wood-honey",
            )
        for dy in [-1, 1]:
            panel(
                (cx, y + dy * (h * 0.5 - 0.02), z - 0.024),
                (w * 0.49 - 0.05, 0.041, 0.021),
                "wood-honey",
            )
        spindle(
            (x + side * 0.041, y + (0.28 * h if y < 1 else -0.28 * h), z - 0.029),
            "metal-chrome",
            0.045,
            0.018,
            pitch=-pi / 2,
        )
for x in [-0.14, 1.28]:
    panel((x, 0.965, 3.61), (0.421 if x < 0 else 0.691, 0.048, 0.789), "stone-quartz")
for i in range(3):
    place(
        "Stoneware crock",
        (1.102 + 0.181 * i, 0.989, 3.741),
        "stone-quartz",
        lambda: turned(
            [
                (0, 0.062),
                (0.012, 0.069),
                (0.158, 0.075),
                (0.179, 0.066),
                (0.187, 0.067),
                (0.2, 0.074),
                (0.208, 0.071),
                (0.212, 0.023),
                (0.235, 0.02),
            ]
        ),
        (1, 1 - i * 0.147, 1),
    )
place(
    "Mixing bowl",
    (1.323, 0.937, 1.912),
    "metal-chrome",
    lambda: turned(
        [
            (0, 0.077),
            (0.023, 0.082),
            (0.052, 0.117),
            (0.12, 0.148),
            (0.154, 0.151),
            (0.157, 0.145),
            (0.114, 0.14),
            (0.062, 0.112),
            (0.031, 0.07),
        ]
    ),
)

# Bring the principal casework into the visibility bake too.
for pos, size in [
    ((-1.135, 0.46, -0.674), (0.44, 0.856, 1.61)),
    ((-5.14, 0.607, 0.012), (0.44, 1.025, 0.652)),
    ((-5.15, 0.195, -0.88), (0.426, 0.38, 1.1)),
]:
    panel(pos, size, "wood-walnut")
panel((0.838, 0.445, 1.812), (2.365, 0.89, 0.657), "wood-honey")
panel((0.876, 0.91, 1.871), (2.09, 0.047, 0.673), "stone-quartz")


def receiver_map(tree):
    """Visibility of the window, bar and counter banks plus diffuse sky.

    Four surfaces share one linear RGBA texture. Only geometry is baked:
    the directional LED colours and exposure are evaluated during playback.
    """
    paths = json.loads((private / "paths.json").read_text())

    def samples(names):
        points = []
        for path in paths:
            if path["id"] not in names:
                continue
            for start, end in zip(path["path"], path["path"][1:]):
                a, b = Vector(xyz(start)), Vector(xyz(end))
                for t in (0.18, 0.5, 0.82):
                    points.append(a.lerp(b, t))
        return points

    banks = [
        samples(("left", "right", "dining")),
        samples(("bar0", "bar2", "bar5", "bar7")),
        samples(("counter",)),
    ]
    hemispheres = []
    for i in range(24):
        a = i * 2.39996
        r = sqrt((i + 0.5) / 24)
        hemispheres.append((r * cos(a), r * sin(a), sqrt(1 - r * r)))
    data = bytearray()
    for origin, across, up, normal, rows in [
        ((-5.38, 0.024, -2.28), (7.5, 0, 0), (0, 0, 4.1), (0, 1, 0), 128),
        ((-5.38, 0, 1.673), (7.5, 0, 0), (0, 2.51, 0), (0, 0, -1), 64),
        ((-5.38, 0, -2.273), (7.5, 0, 0), (0, 2.51, 0), (0, 0, 1), 64),
        ((-5.373, 0, -2.28), (0, 0, 4.1), (0, 2.51, 0), (1, 0, 0), 64),
    ]:
        o, u, v, n = [Vector(xyz(t)) for t in (origin, across, up, normal)]
        rays = [
            u.normalized() * a + v.normalized() * b + n * c for a, b, c in hemispheres
        ]
        for j in range(rows):
            for i in range(192):
                p = o + u * ((i + 0.5) / 192) + v * ((j + 0.5) / rows)
                for bank in banks:
                    visible = 0
                    for q in bank:
                        d = q - p
                        if tree.ray_cast(p, d, d.length)[3] is None:
                            visible += 1
                    data.append(round(255 * visible / len(bank)))
                ao = 1.0
                for ray in rays:
                    distance = tree.ray_cast(p, ray, 1.18)[3]
                    if distance is not None:
                        ao -= 0.96 * (1 - distance / 1.18) / len(rays)
                data.append(round(255 * ao))
    (site / "visibility.rgba.gz").write_bytes(gzip.compress(data, mtime=0))


# Ray-bake short-range occlusion onto the fabric in linear light. Linked
# cushions share the same local bake. Long-range lighting stays dynamic.
bpy.context.view_layer.update()
objects = list(scene.objects)


def bake():
    verts, faces = [], []
    for ob in objects:
        offset = len(verts)
        verts.extend(ob.matrix_world @ v.co for v in ob.data.vertices)
        faces.extend([offset + i for i in p.vertices] for p in ob.data.polygons)
    tree = BVHTree.FromPolygons(verts, faces)
    receiver_map(tree)
    seen = set()
    for ob in objects:
        mesh = ob.data
        if mesh in seen or not mesh.materials[0].name.startswith("fabric"):
            continue
        seen.add(mesh)
        color = mesh.color_attributes.new(
            name="Occlusion", type="BYTE_COLOR", domain="POINT"
        )
        mesh.color_attributes.active_color = color
        normal = ob.matrix_world.to_3x3().inverted().transposed()
        for v in mesh.vertices:
            n = (normal @ v.normal).normalized()
            tangent = n.orthogonal().normalized()
            cross = n.cross(tangent)
            origin = ob.matrix_world @ v.co + n * 0.003
            ao = 1.0
            for i in range(20):
                a = 2.39996 * i
                r = sqrt((i + 0.5) / 20)
                ray = n * sqrt(1 - r * r) + r * (cos(a) * tangent + sin(a) * cross)
                distance = tree.ray_cast(origin, ray, 0.197)[3]
                if distance is not None:
                    ao -= 0.041 * (1 - distance / 0.197)
            color.data[v.index].color = (ao, ao, ao, 1)


bake()
for layer in list(scene.collection.children):
    bpy.ops.object.select_all(action="DESELECT")
    for ob in layer.objects:
        ob.select_set(True)
    glb = private / (layer.name + ".glb")
    bpy.ops.export_scene.gltf(
        filepath=str(glb),
        use_selection=True,
        export_texcoords=False,
        export_normals=False,
        export_vertex_color="ACTIVE",
    )
    data = gzip.compress(glb.read_bytes(), compresslevel=9, mtime=0)
    (site / (glb.name + ".gz")).write_bytes(data)
    print("Packed", glb.name, len(data))

# The scan is local-only. Never include it in the public furniture bundles.
group = collection("RoomPlan reference")
for name, (vertices, indices) in json.loads(
    (private / "room.json").read_text()
).items():
    if name.startswith(
        ("Wall", "Door", "Floor", "Window", "Stove", "Oven", "Refrigerator", "Storage")
    ) and name not in ("Storage2", "Storage4", "Storage9"):
        place(
            name,
            (0, 0, 0),
            "wood-oak" if name.startswith(("Storage", "Floor")) else "stone-quartz",
            lambda vertices=vertices, indices=indices: (
                vertices,
                [indices[i : i + 3] for i in range(0, len(indices), 3)],
            ),
        )
scene.render.engine = "CYCLES"
# Reference channels and camera for editing. Runtime strips always come from
# stripPaths so the per-pixel addressing has a single authoritative owner.
group = collection("LED channel reference")
for rail in json.loads((private / "paths.json").read_text()):
    curve = bpy.data.curves.new(rail["name"], "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = 0.0095
    curve.bevel_resolution = 4
    line = curve.splines.new("POLY")
    line.points.add(len(rail["path"]) - 1)
    for point, pos in zip(line.points, rail["path"]):
        point.co = (*xyz(pos), 1)
    obj = bpy.data.objects.new(rail["name"], curve)
    obj["pixels"] = rail["n"]
    group.objects.link(obj)
cam = bpy.data.objects.new("Lounge", bpy.data.cameras.new("Lounge"))
scene.collection.objects.link(cam)
cam.location = xyz((-0.55, 1.64, 0.41))
cam.rotation_euler = (
    (Vector(xyz((-3.52, 1.19, -0.67))) - cam.location)
    .to_track_quat("-Z", "Y")
    .to_euler()
)
cam.data.lens = 16
scene.camera = cam
lamp = bpy.data.lights.new("Softbox", "AREA")
lamp.energy = 95
lamp.shape = "DISK"
lamp.size = 2.6
obj = bpy.data.objects.new("Softbox", lamp)
scene.collection.objects.link(obj)
obj.location = xyz((-3.1, 2.44, -0.34))
scene.world = bpy.data.worlds.new("Studio")
scene.world.color = (0.14, 0.14, 0.14)
bpy.ops.wm.save_as_mainfile(filepath=str(private / "Living_Room.blend"), compress=True)
