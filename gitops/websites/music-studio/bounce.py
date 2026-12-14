"""Trace diffuse LED transport in a private, furnished Studio.blend."""

import gzip
import json
import sys
from math import cos, floor, pi, sin, sqrt
from pathlib import Path
from random import Random

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

# The room is sampled every half metre. Only linear transport coefficients
# leave Blender. Do not serialize object names, meshes, or the private scan.
GRID = (15, 5, 10)
START = (-5.38, 0, -2.28)
RAYS = 16000
STEP = 0.24
rng = Random(524)


def geometry():
    vertices, faces, colors = [], [], []
    for ob in bpy.context.scene.objects:
        if (
            ob.type != "MESH"
            or ob.hide_render
            or any(c.hide_render for c in ob.users_collection)
        ):
            continue
        mesh = ob.data
        base = len(vertices)
        vertices.extend(ob.matrix_world @ v.co for v in mesh.vertices)
        mat = ob.active_material
        color = Vector((0.55, 0.55, 0.55))
        if mat and mat.node_tree:
            bs = mat.node_tree.nodes.get("Principled BSDF")
            if bs:
                color = Vector(bs.inputs["Base Color"].default_value[:3])
        color = Vector(tuple(min(0.81, max(0.014, v)) for v in color))
        for face in mesh.polygons:
            faces.append([base + i for i in face.vertices])
            colors.append(color)
    return BVHTree.FromPolygons(vertices, faces), colors


def point(p):
    x, y, z = p
    return Vector((x, -z, y))


def trace(tree, colors, rail):
    spans = []
    length = 0
    for a, b in zip(rail["path"], rail["path"][1:]):
        a, b = point(a), point(b)
        axis = b - a
        length += axis.length
        axis.normalize()
        spans.append((length, b, axis, axis.orthogonal().normalized()))
    samples = []
    for i in range(RAYS):
        along = (i + rng.random()) * length / RAYS
        for end, b, axis, u in spans:
            if along <= end:
                break
        origin = b + axis * (along - end)
        # Cosine emission from a cylindrical opal lens.
        phi = 2 * pi * rng.random()
        n = cos(phi) * u + sin(phi) * axis.cross(u)
        energy = Vector((1, 1, 1))
        for depth in range(3):
            phi = 2 * pi * rng.random()
            r = sqrt(rng.random())
            tangent = n.orthogonal().normalized()
            ray = n * sqrt(1 - r * r) + r * (
                cos(phi) * tangent + sin(phi) * n.cross(tangent)
            )
            hit, normal, index, distance = tree.ray_cast(origin, ray, 10.0)
            # Track length estimates incident flux per volume. Skip the
            # direct path, already integrated per physical LED in light.js.
            if depth:
                t = STEP * rng.random()
                while t < (distance if hit is not None else 8.0):
                    x, z, y = origin + ray * t
                    ix, iy, iz = (
                        floor((x - START[0]) * 2),
                        floor(y * 2),
                        floor((-z - START[2]) * 2),
                    )
                    if 0 <= ix < 15 and 0 <= iy < 5 and 0 <= iz < 10:
                        samples.append(
                            ((iz * 5 + iy) * 15 + ix, *energy, -ray.x, -ray.z, ray.y)
                        )
                    t += STEP
            if hit is None or depth == 2:
                break
            n = normal if normal.dot(ray) < 0 else -normal
            origin = hit + 0.003 * n
            energy = Vector(tuple(a * b for a, b in zip(energy, colors[index])))
    samples = np.array(samples)
    # Store RGB energy and the first angular moment in Studio coordinates.
    samples[:, 4:] *= samples[:, 1:4].mean(axis=1, keepdims=True)
    cells = np.zeros((np.prod(GRID), 6))
    np.add.at(cells, samples[:, 0].astype(int), samples[:, 1:])
    # A small separable tent reduces sampling noise and fills probes embedded
    # in furniture without smoothing direct lighting or individual pixels.
    cells = cells.reshape((*GRID[::-1], 6))
    for axis in range(3):
        p = np.concatenate(
            [cells.take([0], axis=axis), cells, cells.take([-1], axis=axis)], axis=axis
        )
        cells = sum(
            w * p.take(range(i, i + cells.shape[axis]), axis=axis)
            for i, w in enumerate([0.15, 0.7, 0.15])
        )
    cells[..., 3:] /= np.maximum(0.001, cells[..., :3].mean(axis=-1, keepdims=True))
    cells[..., 3:] = 0.5 + 0.5 * cells[..., 3:]
    cells[..., :3] = np.sqrt(cells[..., :3] * length * STEP / (RAYS * 0.125))
    return np.rint(np.clip(cells, 0, 1) * 255).astype("uint8").tobytes()


tree, colors = geometry()
paths = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text())
rails = {r["id"]: r for r in paths}
order = ["left", "right", "dining", "counter", *[f"bar{i}" for i in range(8)]]
data = bytearray()
for name in order:
    data.extend(trace(tree, colors, rails[name]))
    print("Traced", name, flush=True)
Path(__file__).with_name("bounce.bin.gz").write_bytes(gzip.compress(data, mtime=0))
