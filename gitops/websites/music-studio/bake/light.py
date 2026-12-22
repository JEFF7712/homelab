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
