"""Render the view from the windows, by day and by night.

blender -b --factory-startup --python-exit-code 1 --python bake/view.py -- OUT [scale]

An invented neighbourhood seen from the fifth floor: bare winter trees over
gabled houses, with a few larger buildings beyond. It has the character of the
real view without showing where the flat is. Both images span 270 degrees of
bearing, from 190 west of north to 80 east, and -38 to 32 degrees of
elevation, so surfaces.js can look rays up directly.
"""

import sys
from math import cos, pi, radians, sin, tau
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Vector

args = sys.argv[sys.argv.index("--") + 1 :]
out = Path(args[0])
scale = float(args[1]) if len(args) > 1 else 1.0
rng = np.random.default_rng(11)
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
HEIGHT = 14.5  # eye level above the street
HAZE = (0.66, 0.74, 0.86)
night_parts = []  # (socket, day value, night value)


def finish(name, colour, rough=0.9, lit=None, share=0.0, pattern=None):
    """A matte surface that fades with distance. `lit` colours glow at night,
    on a `share` of the objects or, with a pattern, of its windows."""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nodes, links = m.node_tree.nodes, m.node_tree.links
    shader = nodes["Principled BSDF"]
    shader.inputs["Base Color"].default_value = (*colour, 1)
    shader.inputs["Roughness"].default_value = rough
    end = nodes["Material Output"]
    if pattern:
        # A grid of panes over flat walls, in metres along the wall.
        width, height = pattern
        at = nodes.new("ShaderNodeUVMap")
        split = nodes.new("ShaderNodeSeparateXYZ")
        links.new(at.outputs[0], split.inputs[0])
        cells, pane = [], None
        for axis, size, low, high in ((0, width, 0.24, 0.78), (1, height, 0.28, 0.76)):
            a = nodes.new("ShaderNodeMath")
            a.operation = "DIVIDE"
            a.inputs[1].default_value = size
            links.new(split.outputs[axis], a.inputs[0])
            whole, part = nodes.new("ShaderNodeMath"), nodes.new("ShaderNodeMath")
            whole.operation, part.operation = "FLOOR", "FRACT"
            links.new(a.outputs[0], whole.inputs[0])
            links.new(a.outputs[0], part.inputs[0])
            cells.append(whole)
            for operation, limit in (("GREATER_THAN", low), ("LESS_THAN", high)):
                test = nodes.new("ShaderNodeMath")
                test.operation = operation
                test.inputs[1].default_value = limit
                links.new(part.outputs[0], test.inputs[0])
                if pane is None:
                    pane = test
                else:
                    both = nodes.new("ShaderNodeMath")
                    both.operation = "MULTIPLY"
                    links.new(pane.outputs[0], both.inputs[0])
                    links.new(test.outputs[0], both.inputs[1])
                    pane = both
        mix = nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.inputs["A"].default_value = (*colour, 1)
        mix.inputs["B"].default_value = (0.07, 0.09, 0.12, 1)
        links.new(pane.outputs[0], mix.inputs["Factor"])
        links.new(mix.outputs["Result"], shader.inputs["Base Color"])
        where = nodes.new("ShaderNodeCombineXYZ")
        links.new(cells[0].outputs[0], where.inputs[0])
        links.new(cells[1].outputs[0], where.inputs[1])
        which = nodes.new("ShaderNodeObjectInfo")
        links.new(which.outputs["Random"], where.inputs[2])
        dice = nodes.new("ShaderNodeTexWhiteNoise")
        links.new(where.outputs[0], dice.inputs["Vector"])
        on = nodes.new("ShaderNodeMath")
        on.operation = "LESS_THAN"
        on.inputs[1].default_value = share
        links.new(dice.outputs["Value"], on.inputs[0])
        glow = nodes.new("ShaderNodeMath")
        glow.operation = "MULTIPLY"
        links.new(on.outputs[0], glow.inputs[0])
        links.new(pane.outputs[0], glow.inputs[1])
        gain = nodes.new("ShaderNodeMath")
        gain.operation = "MULTIPLY"
        gain.inputs[1].default_value = 0
        links.new(glow.outputs[0], gain.inputs[0])
        links.new(gain.outputs[0], shader.inputs["Emission Strength"])
        night_parts.append((gain.inputs[1], 0, 1.0))
    elif lit:
        night_parts.append((shader.inputs["Emission Strength"], 0, 1.0))
    if lit:
        shader.inputs["Emission Color"].default_value = (*lit, 1)
    # Winter haze, by distance from the eye.
    seen = nodes.new("ShaderNodeCameraData")
    fade = nodes.new("ShaderNodeMapRange")
    fade.inputs["From Min"].default_value = 60
    fade.inputs["From Max"].default_value = 1500
    fade.inputs["To Max"].default_value = 0.62
    links.new(seen.outputs["View Distance"], fade.inputs["Value"])
    air = nodes.new("ShaderNodeEmission")
    air.inputs["Color"].default_value = (*HAZE, 1)
    air.inputs["Strength"].default_value = 0.8
    night_parts.append((air.inputs["Strength"], 0.8, 0.0012))
    blend = nodes.new("ShaderNodeMixShader")
    links.new(fade.outputs["Result"], blend.inputs[0])
    links.new(shader.outputs[0], blend.inputs[1])
    links.new(air.outputs[0], blend.inputs[2])
    links.new(blend.outputs[0], end.inputs[0])
    return m


def mesh(name, verts, faces, materials, slots=None, uvs=None):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], faces)
    for m in materials:
        me.materials.append(m)
    if slots:
        me.polygons.foreach_set("material_index", slots)
    if uvs is not None:
        layer = me.uv_layers.new().data
        layer.foreach_set("uv", np.asarray(uvs, "f4").ravel())
    me.update()
    return me


def put(me, x, y, z=0.0, turn=0.0, size=1.0):
    ob = bpy.data.objects.new(me.name, me)
    ob.location = (x, y, z)
    ob.rotation_euler[2] = turn
    ob.scale = (size,) * 3 if np.isscalar(size) else size
    scene.collection.objects.link(ob)
    return ob


# --- Trees ---------------------------------------------------------------------


def bare_tree(seed, bark):
    """Forking limbs down to twigs, as one bevelled curve."""
    r = np.random.default_rng(seed)
    curve = bpy.data.curves.new(f"Tree{seed}", "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = 1
    curve.bevel_resolution = 0
    curve.materials.append(bark)

    def grow(start, way, length, girth, level):
        points, p, d = [start], start, way
        steps = 4 if level < 4 else 3
        for _ in range(steps):
            d = (
                d + Vector(r.normal(0, 0.13 + 0.03 * level, 3)) + Vector((0, 0, 0.05))
            ).normalized()
            p = p + d * length / steps
            points.append(p)
        line = curve.splines.new("POLY")
        line.points.add(steps)
        for i, q in enumerate(points):
            line.points[i].co = (*q, 1)
            line.points[i].radius = girth * (1 - 0.42 * i / steps)
        if level == 6:
            return
        for k in range(3 if level < 4 else 5):
            spin = r.uniform(0, tau)
            lean = r.uniform(0.35, 0.8) if k else r.uniform(0.05, 0.3)
            side = d.orthogonal().normalized()
            side.rotate(Matrix.Rotation(spin, 3, d))
            child = (d * cos(lean) + side * sin(lean)).normalized()
            base = points[-1] if k < 2 else points[int(r.integers(1, steps))]
            grow(
                base,
                child,
                length * r.uniform(0.62, 0.84),
                max(0.0085, girth * 0.56),
                level + 1,
            )

    grow(Vector((0, 0, 0)), Vector((0, 0, 1)), 5.4, 0.27, 0)
    ob = bpy.data.objects.new("t", curve)
    scene.collection.objects.link(ob)
    me = bpy.data.meshes.new_from_object(
        ob.evaluated_get(bpy.context.evaluated_depsgraph_get())
    )
    me.name = f"Tree{seed}"
    bpy.data.objects.remove(ob)
    return me


# --- Houses and larger buildings -------------------------------------------------


def house(wall, roof, trim, dark, lit, w, d, h, seed):
    """Two and a half storeys under a steep gable."""
    r = np.random.default_rng(seed)
    peak = h + w * 0.52
    x, y, e = w / 2, d / 2, 0.45
    verts = [
        (-x, -y, 0),
        (x, -y, 0),
        (x, y, 0),
        (-x, y, 0),
        (-x, -y, h),
        (x, -y, h),
        (x, y, h),
        (-x, y, h),
        (0, -y, peak),
        (0, y, peak),
    ]
    faces = [(0, 1, 5, 8, 4), (2, 3, 7, 9, 6), (1, 2, 6, 5), (3, 0, 4, 7)]
    slots = [0, 0, 0, 0]
    n = len(verts)
    drop = e * 1.04
    verts += [
        (-x - e, -y - e, h - drop),
        (0, -y - e, peak + 0.12),
        (x + e, -y - e, h - drop),
        (-x - e, y + e, h - drop),
        (0, y + e, peak + 0.12),
        (x + e, y + e, h - drop),
    ]
    faces += [(n, n + 1, n + 4, n + 3), (n + 1, n + 2, n + 5, n + 4)]
    slots += [1, 1]

    def window(cx, cz, side, ww=0.95, wh=1.5):
        glow = 4 if r.random() < 0.13 else 3
        for grow_, off, slot in ((0.13, 0.03, 2), (0.0, 0.06, glow)):
            a, b = ww / 2 + grow_, wh / 2 + grow_
            k = len(verts)
            for u, v in ((-a, -b), (a, -b), (a, b), (-a, b)):
                if side in (0, 1):
                    s = -1 if side == 0 else 1
                    verts.append((cx + u, s * (y + off), cz + v))
                else:
                    s = -1 if side == 2 else 1
                    verts.append((s * (x + off), cx + u, cz + v))
            faces.append((k, k + 1, k + 2, k + 3))
            slots.append(slot)

    for side in range(4):
        across = w if side < 2 else d
        for level in (1.7, 4.6):
            count = max(2, int(across / 3))
            for i in range(count):
                if r.random() < 0.9:
                    window((i + 0.5) * across / count - across / 2, level, side)
        if side < 2:
            window(0, h + w * 0.2, side, 0.9, 1.2)
    # Chimney.
    k = len(verts)
    cx, cy = r.uniform(-1.4, 1.4), r.uniform(-d / 3, d / 3)
    for z in (h, peak + 0.9):
        verts += [
            (cx - 0.35, cy - 0.35, z),
            (cx + 0.35, cy - 0.35, z),
            (cx + 0.35, cy + 0.35, z),
            (cx - 0.35, cy + 0.35, z),
        ]
    faces += [
        (k, k + 1, k + 5, k + 4),
        (k + 1, k + 2, k + 6, k + 5),
        (k + 2, k + 3, k + 7, k + 6),
        (k + 3, k, k + 4, k + 7),
        (k + 4, k + 5, k + 6, k + 7),
    ]
    slots += [5] * 5
    return mesh("House", verts, faces, [wall, roof, trim, dark, lit, BRICK], slots)


def block(w, d, h, wall, top):
    x, y = w / 2, d / 2
    v = [
        (-x, -y, 0),
        (x, -y, 0),
        (x, y, 0),
        (-x, y, 0),
        (-x, -y, h),
        (x, -y, h),
        (x, y, h),
        (-x, y, h),
    ]
    f = [(0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7), (4, 5, 6, 7)]
    uv = []
    for a in (w, d, w, d):
        uv += [(0, 0), (a, 0), (a, h), (0, h)]
    uv += [(0, 0)] * 4
    return mesh("Block", v, f, [wall, top], [0, 0, 0, 0, 1], uv)


BRICK = finish("chimney", (0.23, 0.10, 0.07))
bark = [finish("bark-a", (0.30, 0.225, 0.155)), finish("bark-b", (0.38, 0.295, 0.21))]
roofs = [
    finish(f"roof{i}", c)
    for i, c in enumerate(
        [(0.09, 0.09, 0.10), (0.15, 0.13, 0.12), (0.19, 0.18, 0.18), (0.16, 0.09, 0.07)]
    )
]
walls = [
    finish(f"wall{i}", c)
    for i, c in enumerate(
        [
            (0.72, 0.71, 0.67),
            (0.60, 0.55, 0.43),
            (0.33, 0.38, 0.41),
            (0.30, 0.12, 0.08),
            (0.42, 0.46, 0.38),
            (0.66, 0.60, 0.50),
        ]
    )
]
trim = finish("trim", (0.74, 0.73, 0.70))
dark = finish("pane", (0.05, 0.06, 0.08), 0.12)
warm = finish("pane-lit", (0.05, 0.06, 0.08), 0.12, lit=(1.0, 0.56, 0.22))
trees = [bare_tree(s, bark[s % 2]) for s in range(5)]
print("tree faces", [len(t.polygons) for t in trees], flush=True)
houses = [
    house(
        walls[i % 6],
        roofs[(i * 3) % 4],
        trim,
        dark,
        warm,
        float(rng.uniform(7, 9)),
        float(rng.uniform(10, 14)),
        float(rng.uniform(5.8, 6.6)),
        100 + i,
    )
    for i in range(12)
]

grass = finish("ground", (0.16, 0.135, 0.085))
soil = grass.node_tree
patch = soil.nodes.new("ShaderNodeTexNoise")
patch.inputs["Scale"].default_value = 900
patch.inputs["Detail"].default_value = 8
tone = soil.nodes.new("ShaderNodeValToRGB")
tone.color_ramp.elements[0].position, tone.color_ramp.elements[1].position = 0.36, 0.66
tone.color_ramp.elements[0].color = (0.075, 0.075, 0.035, 1)
tone.color_ramp.elements[1].color = (0.26, 0.20, 0.12, 1)
soil.links.new(
    soil.nodes.new("ShaderNodeTexCoord").outputs["Generated"], patch.inputs["Vector"]
)
soil.links.new(patch.outputs[0], tone.inputs[0])
soil.links.new(tone.outputs[0], soil.nodes["Principled BSDF"].inputs["Base Color"])
road = finish("road", (0.085, 0.085, 0.09))
put(
    mesh(
        "Ground",
        [(-3000, -3000, 0), (3000, -3000, 0), (3000, 3000, 0), (-3000, 3000, 0)],
        [(0, 1, 2, 3)],
        [grass],
    ),
    0,
    0,
    -0.05,
)


def strip(x0, y0, x1, y1, w, z=0.02):
    a, b = Vector((x0, y0, 0)), Vector((x1, y1, 0))
    s = (b - a).normalized().cross(Vector((0, 0, 1))) * w / 2
    put(mesh("Road", [a - s, b - s, b + s, a + s], [(0, 1, 2, 3)], [road]), 0, 0, z)


# Streets run a little off the building's own axes. Blender +y is north.
grid = 0.16
along, across = Vector((cos(grid), sin(grid), 0)), Vector((-sin(grid), cos(grid), 0))
lamp_glass = finish("street-lamp", (0.6, 0.6, 0.6), lit=(1.0, 0.62, 0.30))
globe = mesh(
    "Lamp",
    [(0, 0, -0.16), (0.2, 0, 0), (0, 0.2, 0), (-0.2, 0, 0), (0, -0.2, 0), (0, 0, 0.16)],
    [
        (0, 1, 2),
        (0, 2, 3),
        (0, 3, 4),
        (0, 4, 1),
        (5, 2, 1),
        (5, 3, 2),
        (5, 4, 3),
        (5, 1, 4),
    ],
    [lamp_glass],
)
lamps = []
for j in range(-9, 11):
    c = across * (24 + j * 72.0)
    strip(*(c - along * 800)[:2], *(c + along * 800)[:2], 8)
for i in range(-9, 10):
    c = along * (18 + i * 118.0)
    strip(*(c - across * 800)[:2], *(c + across * 800)[:2], 8, 0.05)


def visible(p):
    """Inside the rendered sweep, and not in the flat's own building."""
    bearing = np.degrees(np.arctan2(p.x, p.y))
    if p.length < 17 or (p.y < 9 and abs(p.x) < 17 and p.y > -40 and p.x > -11):
        return False
    return -185 < bearing < 90 or p.length < 60


taken = []
for j in range(-7, 9):
    for side in (-1, 1):
        for i in range(-48, 49):
            p = across * (24 + j * 72.0 + side * 17) + along * (
                i * 14.5 + rng.uniform(-1.2, 1.2)
            )
            on_cross = abs(((i * 14.5 - 18 + 59) % 118) - 59) < 9
            if on_cross or not visible(p) or p.length > 620 or rng.random() < 0.07:
                continue
            put(
                houses[int(rng.integers(0, 12))],
                p.x,
                p.y,
                0,
                grid + (pi if side > 0 else 0),
                float(rng.uniform(0.92, 1.1)),
            )
            taken.append(p)
            # A yard tree or two behind and in front of each house.
            for depth, chance in ((13, 1.0), (-10.5, 0.9), (18.5, 0.85), (15, 0.6)):
                if rng.random() < chance:
                    q = p + across * side * depth + along * rng.uniform(-6, 6)
                    if q.length > 13:
                        put(
                            trees[int(rng.integers(0, 5))],
                            q.x,
                            q.y,
                            0,
                            float(rng.uniform(0, tau)),
                            float(rng.uniform(0.72, 1.18)),
                        )
        for i in range(-20, 21):
            p = across * (24 + j * 72.0 + side * 5) + along * (i * 36 + 10 * side)
            if (i + (side > 0)) % 2 == 0 and visible(p) and p.length < 420:
                put(globe, p.x, p.y, 7.2)
                lamps.append(p)
# The near trees that crowd the glass.
for bearing, r, s in [
    (-8, 15, 0.98),
    (14, 17, 1.02),
    (-34, 16, 0.94),
    (34, 19, 1.0),
    (-62, 17, 0.9),
    (-97, 21, 0.86),
    (-120, 19, 0.9),
    (2, 27, 1.05),
    (-22, 29, 1.0),
    (52, 24, 0.98),
]:
    a = radians(bearing)
    put(
        trees[int(rng.integers(0, 5))],
        r * sin(a),
        r * cos(a),
        -0.4,
        float(rng.uniform(0, tau)),
        s,
    )

towers = [
    finish(f"tower{i}", c, lit=glow, share=share, pattern=p)
    for i, (c, glow, share, p) in enumerate(
        [
            ((0.62, 0.52, 0.40), (1.0, 0.62, 0.30), 0.16, (3.4, 3.3)),
            ((0.58, 0.57, 0.54), (0.95, 0.86, 0.72), 0.13, (4.2, 3.4)),
            ((0.30, 0.17, 0.13), (1.0, 0.58, 0.26), 0.18, (3.0, 3.2)),
            ((0.42, 0.46, 0.50), (0.80, 0.90, 1.0), 0.10, (2.6, 3.6)),
        ]
    )
]
for bearing in np.arange(-188, 84, 5.2):
    for near, chance in ((330, 0.42), (520, 0.65), (820, 0.8)):
        if rng.random() > chance:
            continue
        a, r = radians(bearing + rng.uniform(-2, 2)), near * rng.uniform(0.9, 1.2)
        me = block(
            rng.uniform(22, 64),
            rng.uniform(16, 28),
            rng.uniform(14, 24) * (1 + near / 900),
            towers[int(rng.integers(0, 4))],
            roofs[2],
        )
        put(me, r * sin(a), r * cos(a), 0, float(rng.uniform(-0.5, 0.5)))

# --- Light and camera --------------------------------------------------------------

world = bpy.data.worlds.new("Sky")
scene.world = world
world.use_nodes = True
nodes, links = world.node_tree.nodes, world.node_tree.links
back = nodes["Background"]
ramp = nodes.new("ShaderNodeValToRGB")
where = nodes.new("ShaderNodeTexCoord")
split = nodes.new("ShaderNodeSeparateXYZ")
links.new(where.outputs["Generated"], split.inputs[0])
links.new(split.outputs["Z"], ramp.inputs[0])
links.new(ramp.outputs[0], back.inputs[0])
stops = ramp.color_ramp.elements
stops.new(0.22)
stops.new(0.6)
sun = bpy.data.lights.new("Sun", "SUN")
sun.angle = 0.01
sun.color = (1.0, 0.84, 0.64)
ob = bpy.data.objects.new("Sun", sun)
scene.collection.objects.link(ob)
# The same low afternoon sun that enters the room (lamps.py).
ob.rotation_euler = Vector((1.0, 0.42, -0.43)).to_track_quat("-Z", "Y").to_euler()
pools = []
for p in lamps:
    if p.length > 260:
        continue
    light = bpy.data.lights.new("Pool", "POINT")
    light.color = (1.0, 0.60, 0.28)
    light.shadow_soft_size = 0.25
    o = bpy.data.objects.new("Pool", light)
    o.location = (p.x, p.y, 6.8)
    scene.collection.objects.link(o)
    pools.append(light)

cam = bpy.data.cameras.new("Eye")
cam.type = "PANO"
eye = bpy.data.objects.new("Eye", cam)
scene.collection.objects.link(eye)
scene.camera = eye
eye.location = (0, 0, HEIGHT)
eye.rotation_euler = (pi / 2, 0, radians(55))  # faces 55 degrees west of north
cam.panorama_type = "EQUIRECTANGULAR"
cam.longitude_min, cam.longitude_max = -radians(135), radians(135)
cam.latitude_min, cam.latitude_max = -radians(38), radians(32)
cam.clip_end = 6000
scene.render.engine = "CYCLES"
cycles = scene.cycles
cycles.use_denoising = True
cycles.max_bounces = 3
scene.render.resolution_x, scene.render.resolution_y = (
    int(4096 * scale),
    int(1062 * scale),
)
scene.view_settings.view_transform = "Standard"
scene.render.image_settings.file_format = "WEBP"


def shoot(name, samples, exposure, quality):
    cycles.samples = max(4, int(samples * min(1, scale * 2)))
    scene.view_settings.exposure = exposure
    scene.render.image_settings.quality = quality
    scene.render.filepath = str(out / f"{name}.webp")
    bpy.ops.render.render(write_still=True)
    print(name, (out / f"{name}.webp").stat().st_size, flush=True)


for socket, day, _ in night_parts:
    socket.default_value = day
for stop, at, c in zip(
    stops,
    (0.0, 0.10, 0.6, 1.0),
    ((0.70, 0.78, 0.88), (0.47, 0.63, 0.86), (0.17, 0.34, 0.68), (0.10, 0.22, 0.52)),
    strict=True,
):
    stop.position, stop.color = at, (*c, 1)
back.inputs[1].default_value = 1.0
sun.energy = 5.5
for light in pools:
    light.energy = 0
shoot("view-day", 24, 0.45, 50)

for socket, _, night in night_parts:
    socket.default_value = night
for stop, at, c in zip(
    stops,
    (0.0, 0.05, 0.25, 1.0),
    (
        (0.0105, 0.0075, 0.0060),
        (0.0060, 0.0050, 0.0056),
        (0.0016, 0.0019, 0.0034),
        (0.0007, 0.0009, 0.0020),
    ),
    strict=True,
):
    stop.position, stop.color = at, (*c, 1)
sun.energy = 0
for light in pools:
    light.energy = 45
shoot("view-night", 32, 0, 60)
