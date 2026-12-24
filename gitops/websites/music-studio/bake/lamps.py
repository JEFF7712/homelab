"""The bare shell and every light source, one switchable emitter per layer."""

import json
from math import pi
from pathlib import Path

import bpy
from mathutils import Vector

# Radius of the opal cover, metres. light.js uses the same number.
RADIUS = 0.0095
LAYERS = [
    "left",
    "right",
    "dining",
    "counter",
    *[f"bar{i}" for i in range(8)],
    "lamp",
    "tulip",
    "sign",
    "sky",
    "sun",
]


def load_shell(work: Path):
    """Walls, floor and ceiling, with their atlas charts as the light UV."""
    shell = json.loads((work / "shell.json").read_text())
    verts, uvs, slots = [], [], []
    mesh = bpy.data.meshes.new("Shell")
    for slot, (finish, g) in enumerate(shell.items()):
        mesh.materials.append(bpy.data.materials[finish])
        p = g["position"]
        n = len(p) // 3
        verts += [(p[3 * i], -p[3 * i + 2], p[3 * i + 1]) for i in range(n)]
        uvs += [(g["light"][2 * i], g["light"][2 * i + 1]) for i in range(n)]
        slots += [slot] * (n // 3)
    mesh.from_pydata(verts, [], [(i, i + 1, i + 2) for i in range(0, len(verts), 3)])
    layer = mesh.uv_layers.new(name="light").data
    for loop, uv in zip(layer, uvs):
        loop.uv = uv
    for poly, slot in zip(mesh.polygons, slots):
        poly.material_index = slot
    ob = bpy.data.objects.new("Shell", mesh)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def bl(p):
    return Vector((p[0], -p[2], p[1]))


# Window openings (x0, x1, y0, y1, z0, z1) of the outer walls.
OPENINGS = [
    (-4.49, -3.77, 0.68, 2.12, -2.6, -2.36),
    (-2.81, -2.05, 0.71, 2.2, -2.6, -2.36),
    (-1.25, 0.8, 0.0, 2.24, -2.6, -2.36),
    (-5.7, -5.46, 0.68, 2.05, 0.37, 1.2),
]


def seal():
    """Solid ground around the flat. The scan's walls only meet at edges, and
    the sky must enter through the windows alone."""
    dark = bpy.data.materials.new("sealed")
    dark.use_nodes = True
    dark.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value = (
        0.1,
        0.1,
        0.1,
        1,
    )

    def solid(x0, x1, y0, y1, z0, z1, yaw=0.0):
        bpy.ops.mesh.primitive_cube_add(
            size=1, location=bl(((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2))
        )
        ob = bpy.context.object
        ob.scale = (x1 - x0, z1 - z0, y1 - y0)
        ob.rotation_euler[2] = yaw
        ob.data.materials.append(dark)

    solid(-6, 5.8, 2.515, 2.8, -2.7, 5.6)
    solid(-6, 5.8, -0.5, -0.17, -2.7, 5.6)
    for box in [
        (1.995, 4.4, -2.7, -0.56),
        (-6, -1.79, 1.85, 5.6),
        (-1.79, -0.51, 3.21, 5.6),
        (-0.51, 2.29, 4.12, 5.6),
        (2.29, 4.4, 5.18, 5.6),
    ]:
        solid(box[0], box[1], -0.2, 2.6, box[2], box[3])
    # Behind the wall that cuts the corner. Studio yaw runs the other way
    # round in Blender's axes.
    solid(2.6, 4.5, -0.2, 2.6, -0.335, 0.165, -pi / 4)

    def wall(a0, a1, holes, place):
        """One pierced outer wall along x or z."""
        at = a0
        for h0, h1, y0, y1 in sorted(holes):
            place(at, h0, -0.2, 2.6)
            place(h0, h1, -0.2, y0)
            place(h0, h1, y1, 2.6)
            at = h1
        place(at, a1, -0.2, 2.6)

    north = [(o[0], o[1], o[2], o[3]) for o in OPENINGS if o[5] < -2]
    wall(
        -6,
        1.995,
        north,
        lambda a, b, y0, y1: y1 > y0 and solid(a, b, y0, y1, -2.6, -2.445),
    )
    west = [(o[4], o[5], o[2], o[3]) for o in OPENINGS if o[1] < -5]
    wall(-2.7, 1.85, west, lambda a, b, y0, y1: solid(-5.7, -5.545, y0, y1, a, b))
    # The staircase leaves a sealed pocket in the east wall.
    for z0, z1 in ((0.6, 3.01), (3.9, 5.6)):
        solid(3.905, 5.6, -0.2, 2.6, z0, z1)
    solid(5.485, 5.8, -0.2, 2.6, 3.01, 3.9)


def portals():
    """Tell Cycles where the sky comes in."""
    for x0, x1, y0, y1, z0, z1 in OPENINGS:
        lamp = bpy.data.lights.new("portal", "AREA")
        lamp.shape = "RECTANGLE"
        lamp.cycles.is_portal = True
        along_x = z1 < -2
        lamp.size = (x1 - x0) if along_x else (z1 - z0)
        lamp.size_y = y1 - y0
        ob = bpy.data.objects.new("portal", lamp)
        bpy.context.scene.collection.objects.link(ob)
        edge = z0 if along_x else (x1 if x0 > 0 else x0)
        c = (
            ((x0 + x1) / 2, (y0 + y1) / 2, edge)
            if along_x
            else (edge, (y0 + y1) / 2, (z0 + z1) / 2)
        )
        inward = (0, 0, 1) if along_x else (-1 if x0 > 0 else 1, 0, 0)
        ob.location = bl(c)
        ob.rotation_euler = bl(inward).to_track_quat("-Z", "Z").to_euler()


def _emitter(name):
    m = bpy.data.materials.new("emit-" + name)
    m.use_nodes = True
    tree = m.node_tree
    tree.nodes.clear()
    out = tree.nodes.new("ShaderNodeOutputMaterial")
    e = tree.nodes.new("ShaderNodeEmission")
    e.inputs["Strength"].default_value = 0
    tree.links.new(e.outputs[0], out.inputs[0])
    return m, e


def sources(work: Path):
    """Create the emitters, all dark. Returns lit(name, rgb, strength)."""
    scene = bpy.context.scene
    nodes = {}
    for fixture in json.loads((work / "fixtures.json").read_text()):
        curve = bpy.data.curves.new(fixture["id"], "CURVE")
        curve.dimensions = "3D"
        curve.bevel_depth = RADIUS
        curve.bevel_resolution = 3
        line = curve.splines.new("POLY")
        line.points.add(len(fixture["path"]) - 1)
        for point, p in zip(line.points, fixture["path"]):
            point.co = (*bl(p), 1)
        m, e = _emitter(fixture["id"])
        curve.materials.append(m)
        ob = bpy.data.objects.new("emit-" + fixture["id"], curve)
        scene.collection.objects.link(ob)
        nodes[fixture["id"]] = e

    def globe(name, p, r):
        bpy.ops.mesh.primitive_uv_sphere_add(
            radius=r, location=bl(p), segments=24, ring_count=12
        )
        ob = bpy.context.object
        ob.name = "emit-" + name
        m, e = _emitter(name)
        ob.data.materials.append(m)
        nodes[name] = e

    globe("lamp", (-4.96, 1.57, -1.88), 0.032)
    # The drum shade passes warm light through its weave.
    shade = bpy.data.materials["shade"]
    tree = shade.node_tree
    out = next(n for n in tree.nodes if n.type == "OUTPUT_MATERIAL")
    mix = tree.nodes.new("ShaderNodeMixShader")
    mix.inputs[0].default_value = 0.42
    through = tree.nodes.new("ShaderNodeBsdfTranslucent")
    through.inputs[0].default_value = (0.86, 0.72, 0.55, 1)
    tree.links.new(tree.nodes["Principled BSDF"].outputs[0], mix.inputs[1])
    tree.links.new(through.outputs[0], mix.inputs[2])
    tree.links.new(mix.outputs[0], out.inputs[0])
    # These two finishes glow themselves.
    for name, finish in (("tulip", "tulip"), ("sign", "neon")):
        nodes[name] = bpy.data.materials[finish].node_tree.nodes["Principled BSDF"]
    # Clear and smoked glass neither blocks nor receives light in the bake.
    for ob in scene.objects:
        if (
            ob.type == "MESH"
            and ob.data.materials
            and ob.data.materials[0].name in ("clear", "smoke")
        ):
            ob.hide_render = True

    world = bpy.data.worlds.new("Sky")
    scene.world = world
    world.use_nodes = True
    sky = world.node_tree.nodes["Background"]
    sky.inputs[0].default_value = (0, 0, 0, 1)
    sun = bpy.data.lights.new("sun", "SUN")
    sun.angle = 0.02
    sun.energy = 0
    ob = bpy.data.objects.new("sun", sun)
    scene.collection.objects.link(ob)
    # Low winter afternoon light from the west windows, as in the photos.
    ob.rotation_euler = (bl((1.0, -0.43, -0.42))).to_track_quat("-Z", "Y").to_euler()

    def lit(name, rgb, strength):
        if name == "sky":
            # A bluish dome over a dimmer, warmer ground.
            tint = [a * b for a, b in zip(rgb, (0.80, 0.92, 1.0))]
            sky.inputs[0].default_value = (*tint, 1)
            sky.inputs[1].default_value = strength * 5
        elif name == "sun":
            sun.color = [a * b for a, b in zip(rgb, (1.0, 0.86, 0.66))]
            sun.energy = strength * 28
        else:
            kind = "Emission " if name in ("tulip", "sign") else ""
            nodes[name].inputs[kind + "Color"].default_value = (*rgb, 1)
            nodes[name].inputs[kind + "Strength"].default_value = strength

    return lit
