"""Path-trace what each light does to every surface.

blender -b WORK/atlas.blend --python-exit-code 1 --python bake/light.py -- \
    WORK [quality]

Light adds up, so the room is traced once per emitter in white and the page
mixes the results in the strips' live colours. For each addressable strip the
bake keeps bounced light (RGB) and how much of the direct light survives the
furniture (one channel). light.js works out the unblocked direct light per
LED. Lamps, sky and sun are stored whole. The raw, grainy layers stay in
WORK/light for pack.py to clean.
"""

import json
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils.kdtree import KDTree

sys.path.insert(0, str(Path(__file__).parent))
import itertools

from lamps import LAYERS, RADIUS, load_shell, portals, seal, sources

args = sys.argv[sys.argv.index("--") + 1 :]
work = Path(args[0])
quality = float(args[1]) if len(args) > 1 else 1.0
out = work / "light"
out.mkdir(exist_ok=True)
scene = bpy.context.scene
scene.render.engine = "CYCLES"
scene.render.threads_mode = "AUTO"
cycles = scene.cycles
cycles.device = "CPU"
cycles.use_denoising = False
cycles.use_adaptive_sampling = False
cycles.max_bounces = 6
cycles.diffuse_bounces = 6
cycles.glossy_bounces = 0
cycles.caustics_reflective = cycles.caustics_refractive = False
cycles.sample_clamp_indirect = 1
load_shell(work)
seal()
portals()
# Trace every finish as a plain diffuser. Highlights are the page's job, and
# the odd sparkling path is what makes a light map blotchy.
for m in bpy.data.materials:
    node = m.node_tree and m.node_tree.nodes.get("Principled BSDF")
    if node:
        node.inputs["Metallic"].default_value = 0
        node.inputs["Roughness"].default_value = 1
        node.inputs["Specular IOR Level"].default_value = 0
lit = sources(work)
targets = {
    "furniture": bpy.data.objects["Furniture"],
    "shell": bpy.data.objects["Shell"],
}
SHARP = 2048
SOFT = 1024


def bake(ob, size, kind, samples, passes=None):
    """One lightmap as a float array of (size, size, 4), row 0 at v = 0."""
    image = bpy.data.images.new("bake", size, size, alpha=True, float_buffer=True)
    image.generated_color = (0, 0, 0, 0)
    image.colorspace_settings.name = "Non-Color"
    added = []
    for slot in ob.material_slots:
        tree = slot.material.node_tree
        node = tree.nodes.new("ShaderNodeTexImage")
        node.image = image
        tree.nodes.active = node
        added.append((tree, node))
    mesh = ob.data
    mesh.uv_layers.active = mesh.uv_layers["light"]
    mesh.uv_layers["light"].active_render = True
    bpy.ops.object.select_all(action="DESELECT")
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob
    cycles.samples = max(1, round(samples))
    extra = {"pass_filter": passes} if passes else {}
    if kind == "NORMAL":
        extra["normal_space"] = "OBJECT"
    bpy.ops.object.bake(type=kind, use_clear=True, margin=0, **extra)
    data = np.empty(size * size * 4, "f4")
    image.pixels.foreach_get(data)
    for tree, node in added:
        tree.nodes.remove(node)
    bpy.data.images.remove(image)
    return data.reshape(size, size, 4)


def surface(ob, name, size):
    path = out / f"surface-{name}-{size}.npz"
    if path.exists():
        z = np.load(path)
        return z["p"], z["n"], z["mask"]
    p = bake(ob, size, "POSITION", 1)
    n = bake(ob, size, "NORMAL", 1)
    # Encoded normals are never black; the empty atlas is.
    mask = n[..., :3].sum(-1) > 0.01
    n = n[..., :3] * 2 - 1
    n /= np.maximum(1e-6, np.linalg.norm(n, axis=-1, keepdims=True))
    p = p[..., :3]
    np.savez(path, p=p.astype("f4"), n=n.astype("f4"), mask=mask)
    return p, n, mask


def borders(ob, name, size, p, n, mask):
    """Which traced texels should light the ones along each chart's rim.

    A chart thinner than a texel never catches a sample, and the page's filter
    reads one texel past every rim. Filled from their neighbours on the atlas,
    such edges glow with the light of some other part of the room. List the
    nearest traced texels in the room for each of them instead."""
    path = out / f"borders-{name}-{size}.npz"
    if path.exists():
        return
    mesh = ob.data
    loops, verts, faces = len(mesh.loops), len(mesh.vertices), len(mesh.polygons)
    vert, uv = np.empty(loops, "i4"), np.empty(loops * 2, "f4")
    mesh.loops.foreach_get("vertex_index", vert)
    mesh.uv_layers["light"].data.foreach_get("uv", uv)
    co, up = np.empty(verts * 3, "f4"), np.empty(faces * 3, "f4")
    mesh.vertices.foreach_get("co", co)
    mesh.polygons.foreach_get("normal", up)
    first, count = np.empty(faces, "i4"), np.empty(faces, "i4")
    mesh.polygons.foreach_get("loop_start", first)
    mesh.polygons.foreach_get("loop_total", count)
    uv, co, up = uv.reshape(-1, 2) * size, co.reshape(-1, 3), up.reshape(-1, 3)
    face = np.repeat(np.arange(faces), count)
    start = np.arange(loops)
    end = start + 1
    end[first + count - 1] = first
    # Walk every face edge in half-texel steps.
    steps = np.ceil(np.linalg.norm(uv[end] - uv[start], axis=1) * 2).astype("i8") + 1
    edge = np.repeat(start, steps)
    turn = np.arange(len(edge)) - np.repeat(np.cumsum(steps) - steps, steps)
    t = (turn / np.maximum(1, steps[edge] - 1)).astype("f4")[:, None]
    spot = uv[edge] * (1 - t) + uv[end[edge]] * t
    best = np.full(size * size, np.inf, "f4")
    owner = np.full(size * size, -1, "i8")
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            cell = np.floor(spot).astype("i8") + (dx, dy)
            far = np.linalg.norm(cell + 0.5 - spot, axis=1)
            ok = ((cell >= 0) & (cell < size)).all(1) & (far < 1.6)
            at = cell[:, 1] * size + cell[:, 0]
            ok[ok] = ~mask.ravel()[at[ok]]
            which = np.flatnonzero(ok)
            which = which[np.argsort(-far[which], kind="stable")]
            nearer = far[which] < best[at[which]]
            which = which[nearer]
            best[at[which]] = far[which]
            owner[at[which]] = which
    to = np.flatnonzero(owner >= 0)
    e, t = edge[owner[to]], t[owner[to]]
    where = co[vert[e]] * (1 - t) + co[vert[end[e]]] * t
    facing = up[face[e]]
    known = np.flatnonzero(mask)[:: 2 if size == SHARP else 1]
    p, n = p.reshape(-1, 3), n.reshape(-1, 3)
    tree = KDTree(len(known))
    for i, c in enumerate(p[known]):
        tree.insert(c, i)
    tree.balance()
    source = np.empty((len(to), 24), "i4")
    for row, c in zip(source, where):
        row[:] = [i for _, i, _ in tree.find_n(c, 24)]
    source = known[source]
    # A texel around the corner sees another part of the room: count a right
    # angle as five centimetres.
    cost = np.linalg.norm(p[source] - where[:, None], axis=-1)
    cost += 0.05 * (1 - (n[source] * facing[:, None]).sum(-1))
    order = np.argsort(cost, axis=1)
    np.savez(path, to=to, source=np.take_along_axis(source, order, 1).astype("i4"))
    print(name, size, "rim texels", len(to), flush=True)


def unblocked(fixture, p, n):
    """The same line integral light.js evaluates, for an evenly lit strip."""
    total = np.zeros(p.shape[:2], "f4")
    path = [np.array((x, -z, y), "f4") for x, y, z in fixture["path"]]
    # Skip the hair-width corner piece of the counter strip.
    for a, b in itertools.pairwise(path):
        length = float(np.linalg.norm(b - a))
        if length < 0.1:
            continue
        axis = (b - a) / length
        d = a - p
        along = (d * axis).sum(-1)
        across = d - along[..., None] * axis
        r = np.maximum(RADIUS, np.linalg.norm(across, axis=-1))
        s0, s1 = along, along + length

        def f(s, r=r):
            return s / (2 * r * (r * r + s * s)) + np.arctan(s / r) / (2 * r * r)

        def g(s, r=r):
            return -r / (2 * (r * r + s * s))

        facing = (n * across).sum(-1) * (f(s1) - f(s0)) + (n @ axis) * (g(s1) - g(s0))
        total += 2 * RADIUS * np.maximum(0, facing)
    return total


fixtures = {f["id"]: f for f in json.loads((work / "fixtures.json").read_text())}
for name in LAYERS:
    lit(name, (1, 1, 1), 0)
for target, ob in targets.items():
    sharp, soft = surface(ob, target, SHARP), surface(ob, target, SOFT)
    borders(ob, target, SHARP, *sharp)
    borders(ob, target, SOFT, *soft)
    print(target, "covers", round(float(sharp[2].mean()), 3), flush=True)
    for name in LAYERS:
        path = out / f"{target}-{name}.npz"
        if path.exists():
            continue
        lit(name, (1, 1, 1), 1)
        if name in fixtures:
            direct = bake(ob, SHARP, "DIFFUSE", 12 * quality, {"DIRECT"})[..., :3]
            bounce = bake(ob, SOFT, "DIFFUSE", 40 * quality, {"INDIRECT"})[..., :3]
            np.savez(
                path,
                direct=(direct.mean(-1) * np.pi).astype("f4"),
                open=unblocked(fixtures[name], sharp[0], sharp[1]).astype("f4"),
                light=(bounce * np.pi).astype("f4"),
            )
        else:
            size, samples = (SHARP, 16) if name == "sun" else (SOFT, 128)
            whole = bake(ob, size, "DIFFUSE", samples * quality, {"DIRECT", "INDIRECT"})
            np.savez(path, light=(whole[..., :3] * np.pi).astype("f4"))
        lit(name, (1, 1, 1), 0)
        print(target, name, flush=True)
