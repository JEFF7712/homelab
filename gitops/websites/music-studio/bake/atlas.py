"""Join the furnishings, unwrap one light atlas and write the geometry file.

blender -b WORK/room.blend --python-exit-code 1 --python bake/atlas.py -- WORK
writes WORK/atlas.blend for light.py and room.mesh.gz for pack.py.
"""

import gzip
import json
import struct
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.kdtree import KDTree

sys.path.insert(0, str(Path(__file__).parent))
work = Path(sys.argv[sys.argv.index("--") + 1])
finishes = json.loads((work / "materials.json").read_text())
scene = bpy.context.scene
graph = bpy.context.evaluated_depsgraph_get()
STRIP = 0.12  # bottom share of the atlas kept for small parts
CELL = 8 / 2048  # pack.py lights each cell as one


def arrays(mesh):
    n = len(mesh.loops)
    vert = np.empty(n, "i4")
    mesh.loops.foreach_get("vertex_index", vert)
    normal = np.empty(n * 3, "f4")
    mesh.corner_normals.foreach_get("vector", normal)
    co = np.empty(len(mesh.vertices) * 3, "f4")
    mesh.vertices.foreach_get("co", co)
    return vert, normal.reshape(-1, 3), co.reshape(-1, 3)


# Cloth settles on a fine grid; the page only needs its folds.
KEEP = {"Towel": 0.4}
SEWN = ("Throw", "Pillow", "Cushion", "Back", "Seat")
for ob in scene.objects:
    ratio = KEEP.get(ob.name.split(".")[0])
    if ratio:
        mod = ob.modifiers.new("Decimate", "DECIMATE")
        mod.ratio = ratio
graph.update()

# Walk needs footprints; read them before the parts are joined.
blocks = []
large, small, glass, sewn, welts = [], [], [], [], []
for ob in list(scene.objects):
    mesh = bpy.data.meshes.new_from_object(ob.evaluated_get(graph), depsgraph=graph)
    mesh.transform(ob.matrix_world)
    name, finish = ob.name.split(".")[0], ob.data.materials[0].name
    bpy.data.objects.remove(ob)
    new = bpy.data.objects.new(name, mesh)
    scene.collection.objects.link(new)
    co = arrays(mesh)[2]
    lo, hi = co.min(0), co.max(0)
    size = hi - lo
    if hi[2] > 0.08 and lo[2] < 1.8 and max(size[:2]) > 0.09 and size[2] > 0.02:
        # Blender x, y, z to Studio x, z footprints.
        blocks.append(
            [round(float(t), 3) for t in (lo[0], lo[2], -hi[1], hi[0], hi[2], -lo[1])]
        )
    if name == "Welt":
        welts.append(new)
    elif "glass" in finishes[finish]:
        glass.append(new)
    elif name in SEWN:
        sewn.append(new)
    elif (
        name in ("Leaf", "Stem", "Fringe", "Coil", "Cord")
        or float(np.linalg.norm(size)) < 0.13
    ):
        small.append(new)
    else:
        large.append(new)
print("large", len(large), "small", len(small), "glass", len(glass), flush=True)


def join(parts, name):
    with bpy.context.temp_override(
        active_object=parts[0], selected_editable_objects=parts, selected_objects=parts
    ):
        bpy.ops.object.join()
    parts[0].name = name
    return parts[0]


# Small parts: the whole piece lands in one little cell, seen along its
# thinnest side. A few texels are all a leaf or knob needs.
columns = int(1 / CELL)
if len(small) > columns * int(STRIP / CELL):
    raise SystemExit("The small-part strip is full")
for i, ob in enumerate(small):
    mesh = ob.data
    vert, _, co = arrays(mesh)
    size = np.ptp(co, axis=0)
    a, b = sorted(np.argsort(size)[1:])
    lo = co.min(0)
    p = (co[:, [a, b]] - lo[[a, b]]) / np.maximum(size[[a, b]], 1e-5)
    corner = np.array([i % columns, i // columns]) * CELL
    uv = corner + CELL * (0.29 + 0.42 * p)
    mesh.uv_layers.new(name="light").data.foreach_set(
        "uv", uv[vert].astype("f4").ravel()
    )
for ob in large:
    ob.data.uv_layers.new(name="light")
for ob in sewn:
    # Cloth sheets already lie flat in metres, so their panels only need
    # setting apart: kit.py numbers them. The packer does the rest.
    mesh = ob.data
    uv = np.empty(len(mesh.loops) * 2, "f4")
    mesh.uv_layers[0].data.foreach_get("uv", uv)
    uv = uv.reshape(-1, 2)
    if "panel" in mesh.attributes:
        for poly, panel in zip(mesh.polygons, mesh.attributes["panel"].data):
            uv[list(poly.loop_indices), 0] += 2 * panel.value
    mesh.uv_layers.new(name="light").data.foreach_set("uv", uv.ravel())
for ob in glass:
    # Off the atlas: glass only mirrors, and light.js treats it as open.
    layer = ob.data.uv_layers.new(name="light").data
    layer.foreach_set("uv", np.full(len(layer) * 2, -1, "f4"))

body = join(large, "Body")
body.data.uv_layers.active = body.data.uv_layers["light"]
bpy.context.view_layer.objects.active = body
bpy.ops.object.select_all(action="DESELECT")
body.select_set(True)
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.uv.smart_project(
    angle_limit=1.13,
    island_margin=0.0,
    area_weight=0.4,
    correct_aspect=False,
    scale_to_bounds=False,
)
bpy.ops.object.mode_set(mode="OBJECT")
body = join([body, *sewn], "Body")
bpy.context.view_layer.objects.active = body
body.select_set(True)
bpy.ops.object.mode_set(mode="EDIT")
bpy.ops.mesh.select_all(action="SELECT")
bpy.ops.uv.select_all(action="SELECT")
bpy.ops.uv.average_islands_scale()
bpy.ops.uv.pack_islands(
    shape_method="AABB", margin_method="ADD", margin=0.002, rotate=True, scale=True
)
bpy.ops.object.mode_set(mode="OBJECT")
layer = body.data.uv_layers["light"].data
uv = np.empty(len(layer) * 2, "f4")
layer.foreach_get("uv", uv)
uv = uv.reshape(-1, 2)
print("unwrapped", uv.min(0), uv.max(0), flush=True)
uv = uv / uv.max(0) * np.array([1, 1 - STRIP]) + np.array([0, STRIP])
layer.foreach_set("uv", uv.astype("f4").ravel())
room = join([body, *small], "Furniture")
# A 3 mm cord is thinner than a texel. It borrows the light of the cushion it
# is sewn to, and stays out of the bake target.
cord = join(welts, "Welt")
host = room.data
cloth = {i for i, m in enumerate(host.materials) if m.name in ("teal", "grey")}
lit = host.uv_layers["light"].data
near = [poly for poly in host.polygons if poly.material_index in cloth]
tree = KDTree(len(near))
for i, poly in enumerate(near):
    tree.insert(poly.center, i)
tree.balance()
# One spot per face: a face that straddled two cushion panels would smear
# across everything between them on the atlas.
layer = cord.data.uv_layers.new(name="light").data
for poly in cord.data.polygons:
    source = near[tree.find(poly.center)[1]]
    spot = sum((lit[i].uv for i in source.loop_indices), Vector((0, 0))) / len(
        source.vertices
    )
    for i in poly.loop_indices:
        layer[i].uv = spot
panes = join(glass, "Glass")
panes.hide_render = True


# --- Geometry file -------------------------------------------------------------


def oct16(n):
    n = n / np.maximum(1e-9, np.abs(n).sum(1, keepdims=True))
    p = n[:, :2].copy()
    low = n[:, 2] < 0
    p[low] = (1 - np.abs(n[low][:, [1, 0]])) * np.where(n[low][:, :2] >= 0, 1, -1)
    return np.rint(p * 255).astype("i4")


groups, payload = [], []
lo = np.array([-6.0, -0.2, -4.0])
span = 11.0


def planes(values):
    """Delta-code along the vertex order, then split into byte planes."""
    v = np.asarray(values).astype("i8")
    d = np.diff(v, axis=0, prepend=np.zeros((1, v.shape[1]), "i8"))
    z = ((d << 1) ^ (d >> 63)).astype("u4").T.ravel()
    return b"".join((z >> s & 255).astype("u1").tobytes() for s in (0, 8, 16))


for ob in (room, cord, panes):
    mesh = ob.data
    mesh.calc_loop_triangles()
    vert, normal, co = arrays(mesh)
    t = len(mesh.loop_triangles)
    loops, slot = np.empty(t * 3, "i4"), np.empty(t, "i4")
    mesh.loop_triangles.foreach_get("loops", loops)
    mesh.loop_triangles.foreach_get("material_index", slot)
    loops = loops.reshape(-1, 3)
    uvs = []
    for name in ("metres", "light"):
        a = np.empty(len(vert) * 2, "f4")
        mesh.uv_layers[name].data.foreach_get("uv", a)
        uvs.append(a.reshape(-1, 2))
    p = co[vert]
    studio = np.stack([p[:, 0], p[:, 2], -p[:, 1]], 1)
    sn = np.stack([normal[:, 0], normal[:, 2], -normal[:, 1]], 1)
    table = np.concatenate(
        [
            np.rint((studio - lo) / span * 32767),
            oct16(sn),
            np.rint(uvs[0] * 4096),
            np.rint(uvs[1] * 8191),
        ],
        1,
    ).astype("i4")
    # Metre UVs only matter to finishes with a map.
    plain = [not {"map", "detail"} & set(finishes[m.name]) for m in mesh.materials]
    table[loops[np.array(plain)[slot]].ravel(), 5:7] = 0
    for k in range(len(mesh.materials)):
        tri = loops[slot == k]
        if not len(tri):
            continue
        finish = mesh.materials[k].name
        _, first, inverse = np.unique(
            table[tri.ravel()], axis=0, return_index=True, return_inverse=True
        )
        inverse = inverse.ravel()
        # Number vertices by first use, so neighbours compress together.
        order = np.argsort(first)
        rank = np.empty_like(order)
        rank[order] = np.arange(len(order))
        rows = table[tri.ravel()][first[order]]
        index = rank[inverse]
        payload += [planes(rows), planes(index[:, None])]
        groups.append({"finish": finish, "vertices": len(rows), "indices": len(index)})
if any(g["vertices"] > 1 << 20 for g in groups):
    raise SystemExit("A finish has too many vertices")
used = {g["finish"] for g in groups} | {"wall", "ceiling", "floor", "tile"}
header = json.dumps(
    {
        "finishes": {k: v for k, v in finishes.items() if k in used},
        "origin": lo.tolist(),
        "span": span,
        "groups": groups,
        "blocks": blocks,
    },
    separators=(",", ":"),
).encode()
data = gzip.compress(
    struct.pack("<I", len(header)) + header + b"".join(payload), 9, mtime=0
)
(work / "room.mesh.gz").write_bytes(data)
print(
    "vertices",
    sum(g["vertices"] for g in groups),
    "triangles",
    sum(g["indices"] for g in groups) // 3,
    "bytes",
    len(data),
    "blocks",
    len(blocks),
)
bpy.ops.wm.save_as_mainfile(filepath=str(work / "atlas.blend"), compress=True)
