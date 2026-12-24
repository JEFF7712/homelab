"""Modelling helpers for the Studio room. Positions are Studio metres, +Y up."""

import hashlib
import itertools
import json
from contextlib import contextmanager
from math import cos, pi, sin
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector

CACHE = Path("/tmp")
MATERIALS: dict[str, dict] = {}
_stack = [Matrix.Identity(4)]


def bl(p):
    """Studio (x, y up, z) to Blender (x, -z, y)."""
    return Vector((p[0], -p[2], p[1]))


def turn(yaw=0.0, pitch=0.0, roll=0.0):
    """Yaw about up, pitch about Studio x, roll about Studio z."""
    return (
        Matrix.Rotation(yaw, 4, "Z")
        @ Matrix.Rotation(pitch, 4, "X")
        @ Matrix.Rotation(-roll, 4, "Y")
    )


@contextmanager
def at(x=0.0, y=0.0, z=0.0, yaw=0.0, pitch=0.0, roll=0.0):
    _stack.append(
        _stack[-1] @ Matrix.Translation(bl((x, y, z))) @ turn(yaw, pitch, roll)
    )
    try:
        yield
    finally:
        _stack.pop()


def material(name, color, rough=0.6, **extra):
    """One finish. The table travels to the browser with the geometry."""
    MATERIALS[name] = {"color": color, "rough": rough, **extra}
    m = bpy.data.materials.new(name)
    m.use_fake_user = True
    rgb = [((color >> s & 255) / 255) ** 2.2 for s in (16, 8, 0)]
    m.use_nodes = True
    node = m.node_tree.nodes["Principled BSDF"]
    node.inputs["Base Color"].default_value = (*rgb, 1)
    node.inputs["Roughness"].default_value = rough
    node.inputs["Metallic"].default_value = extra.get("metal", 0)
    m.diffuse_color = (*rgb, 1)
    return m


def emit(name, mesh, mat, smooth=True, grain=None, sharp=40, solid=True):
    """Finish one part: apply the current frame and project metre UVs along
    the grain unless the mesh brought its own."""
    ob = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(ob)
    mesh.materials.clear()
    mesh.materials.append(bpy.data.materials[mat])
    for poly in mesh.polygons:
        poly.use_smooth = smooth
        poly.material_index = 0
    if smooth and sharp:
        mesh.set_sharp_from_angle(angle=sharp * pi / 180)
    if not mesh.uv_layers:
        project(mesh, grain)
    mesh.uv_layers[0].name = "metres"
    ob.matrix_world = _stack[-1]
    ob["solid"] = solid
    return ob


def project(mesh, grain):
    """Dominant-axis projection. U follows the grain axis (Studio x/y/z)."""
    uv = mesh.uv_layers.new(name="metres").data
    along = {"x": 0, "z": 1, "y": 2, None: None}[grain]
    offset = int(hashlib.md5(mesh.name.encode()).hexdigest()[:4], 16) / 65536
    for poly in mesh.polygons:
        n = [abs(t) for t in poly.normal]
        axis = n.index(max(n))
        a, b = [(1, 2), (0, 2), (0, 1)][axis]
        if along == b:
            a, b = b, a
        for loop in poly.loop_indices:
            co = mesh.vertices[mesh.loops[loop].vertex_index].co
            uv[loop].uv = (co[a] + offset, co[b] + offset * 0.37)


def from_bmesh(name, bm):
    mesh = bpy.data.meshes.new(name)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    return mesh


def box(mat, c, size, bevel=0.003, seg=1, yaw=0, pitch=0, roll=0, name="Box", **kw):
    w, h, d = size
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1)
    bmesh.ops.scale(bm, vec=(w, d, h), verts=bm.verts)
    b = min(bevel, 0.45 * min(w, h, d))
    if b > 0:
        bmesh.ops.bevel(
            bm, geom=bm.edges[:], offset=b, segments=seg, profile=0.5, affect="EDGES"
        )
    if "grain" not in kw:
        kw["grain"] = "xyz"[[w, h, d].index(max(w, h, d))]
    with at(*c, yaw, pitch, roll):
        return emit(name, from_bmesh(name, bm), mat, **kw)


def cut(ob, c, size, corner=0.0):
    """Saw an upright, optionally round-cornered opening through a finished
    part, for things set into it."""
    tool = box("wall", c, size, bevel=0, name="Cutter")
    if corner:
        rounding = tool.modifiers.new("Round", "BEVEL")
        rounding.width, rounding.segments = corner, 6
        rounding.limit_method = "WEIGHT"
        weights = tool.data.attributes.new("bevel_weight_edge", "FLOAT", "EDGE")
        for edge in tool.data.edges:
            a, b = (tool.data.vertices[i].co for i in edge.vertices)
            weights.data[edge.index].value = float(abs(a.z - b.z) > size[1] * 0.5)
    saw = ob.modifiers.new("Cut", "BOOLEAN")
    saw.object, saw.operation, saw.solver = tool, "DIFFERENCE", "EXACT"
    bpy.context.view_layer.update()
    mesh = bpy.data.meshes.new_from_object(
        ob.evaluated_get(bpy.context.evaluated_depsgraph_get())
    )
    ob.modifiers.clear()
    ob.data = mesh
    bpy.data.objects.remove(tool)
    return ob


def lathe(mat, c, profile, seg=32, name="Turned", scale=(1, 1), cap=True, **kw):
    """Revolve (radius, height) points about the vertical axis."""
    bm = bmesh.new()
    rings = []
    for r, y in profile:
        rings.append(
            [
                bm.verts.new(
                    (
                        r * scale[0] * cos(2 * pi * i / seg),
                        r * scale[1] * sin(2 * pi * i / seg),
                        y,
                    )
                )
                for i in range(seg)
            ]
        )
    for a, b in itertools.pairwise(rings):
        for i in range(seg):
            j = (i + 1) % seg
            bm.faces.new((a[i], a[j], b[j], b[i]))
    if cap:
        for ring in (rings[0], rings[-1]):
            bm.faces.new(ring)
    angles = {k: kw.pop(k) for k in ("yaw", "pitch", "roll") if k in kw}
    kw.setdefault("grain", "y")
    with at(*c, **angles):
        return emit(name, from_bmesh(name, bm), mat, **kw)


def cyl(mat, c, r, h, seg=24, bevel=0.002, **kw):
    b = min(bevel, r * 0.4, h * 0.4)
    y = h / 2
    return lathe(mat, c, [(r - b, -y), (r, b - y), (r, y - b), (r - b, y)], seg, **kw)


def smooth_path(points, steps, closed=False):
    pts = [Vector(p) for p in points]
    n = len(pts)
    out = []
    for i in range(n if closed else n - 1):
        p = [
            pts[(i + k) % n] if closed else pts[max(0, min(n - 1, i + k))]
            for k in (-1, 0, 1, 2)
        ]
        for s in range(steps):
            t = s / steps
            out.append(
                0.5
                * (
                    2 * p[1]
                    + (p[2] - p[0]) * t
                    + (2 * p[0] - 5 * p[1] + 4 * p[2] - p[3]) * t * t
                    + (3 * p[1] - p[0] - 3 * p[2] + p[3]) * t**3
                )
            )
    if not closed:
        out.append(pts[-1])
    return out


def tube(mat, points, r, seg=8, steps=4, closed=False, name="Tube", flat=1, **kw):
    """Sweep a circle. The radius may be a number or a function of 0..1."""
    path = [
        bl(p) for p in (smooth_path(points, steps, closed) if steps > 1 else points)
    ]
    path = [Vector(p) for p in path]
    radius = r if callable(r) else lambda t: r
    bm = bmesh.new()
    rings = []
    n = len(path)
    side = None
    for i, p in enumerate(path):
        a = path[(i - 1) % n] if closed else path[max(0, i - 1)]
        b = path[(i + 1) % n] if closed else path[min(n - 1, i + 1)]
        d = (b - a).normalized()
        if side is None:
            side = d.orthogonal().normalized()
        side = (side - d * side.dot(d)).normalized()
        up = d.cross(side)
        q = radius(i / (n - 1))
        rings.append(
            [
                bm.verts.new(
                    p
                    + side * q * cos(2 * pi * k / seg)
                    + up * q * flat * sin(2 * pi * k / seg)
                )
                for k in range(seg)
            ]
        )
    pairs = list(itertools.pairwise(rings)) + (
        [(rings[-1], rings[0])] if closed else []
    )
    for a, b in pairs:
        for k in range(seg):
            m = (k + 1) % seg
            bm.faces.new((a[k], a[m], b[m], b[k]))
    if not closed:
        bm.faces.new(rings[0])
        bm.faces.new(rings[-1])
    return emit(name, from_bmesh(name, bm), mat, **kw)


def ball(mat, c, r, name="Ball", seg=16, **kw):
    r = r if isinstance(r, tuple) else (r, r, r)
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=seg, v_segments=seg // 2 + 2, radius=1)
    bmesh.ops.scale(bm, vec=(r[0], r[2], r[1]), verts=bm.verts)
    angles = {k: kw.pop(k) for k in ("yaw", "pitch", "roll") if k in kw}
    with at(*c, **angles):
        return emit(name, from_bmesh(name, bm), mat, **kw)


def card(mat, c, w, h, rect, name="Print", yaw=0, pitch=0, roll=0, **kw):
    """A sheet facing Studio +z that shows rect (u0, v0, u1, v1) of an atlas."""
    mesh = bpy.data.meshes.new(name)
    x, y = w / 2, h / 2
    mesh.from_pydata(
        [(-x, 0, -y), (x, 0, -y), (x, 0, y), (-x, 0, y)], [], [(0, 1, 2, 3)]
    )
    uv = mesh.uv_layers.new(name="metres").data
    u0, v0, u1, v1 = rect
    for loop, q in zip(uv, [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]):
        loop.uv = q
    with at(*c, yaw, pitch, roll):
        return emit(name, mesh, mat, smooth=False, **kw)


def surface(
    mat, fn, nu, nv, name="Sheet", close_u=False, uv=None, solid_form=None, **kw
):
    """A grid patch from fn(u, v) in Studio coordinates."""
    bm = bmesh.new()
    layer = bm.loops.layers.uv.new("metres") if uv else None
    cols = nu if close_u else nu + 1
    grid = [
        [bm.verts.new(bl(fn(i / nu, j / nv))) for i in range(cols)]
        for j in range(nv + 1)
    ]
    for j in range(nv):
        for i in range(nu):
            k = (i + 1) % cols
            face = bm.faces.new(
                (grid[j][i], grid[j][k], grid[j + 1][k], grid[j + 1][i])
            )
            if uv:
                for loop, (a, b) in zip(
                    face.loops, [(i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)]
                ):
                    loop[layer].uv = uv(a / nu, b / nv)
    if close_u if solid_form is None else solid_form:
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        # The guess can go either way on thin or open forms.
        middle = sum((v.co for v in bm.verts), Vector()) / len(bm.verts)
        bm.normal_update()
        facing = sum(
            f.calc_area()
            * (1 if f.normal.dot(f.calc_center_median() - middle) > 0 else -1)
            for f in bm.faces
        )
        if solid_form == "bowl":
            facing = sum(f.calc_area() * f.normal.z for f in bm.faces)
        if facing < 0:
            bmesh.ops.reverse_faces(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    return emit(name, mesh, mat, **kw)


# --- Cloth -------------------------------------------------------------------


def _grid_box(w, h, d, step, corner):
    """An evenly divided box with softened corners, in Blender axes."""
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1)
    counts = [max(2, round(t / step)) for t in (w, d, h)]
    for axis, n in enumerate(counts):
        for i in range(1, n):
            co = Vector((0, 0, 0))
            co[axis] = i / n - 0.5
            no = Vector((0, 0, 0))
            no[axis] = 1
            bmesh.ops.bisect_plane(
                bm,
                geom=bm.verts[:] + bm.edges[:] + bm.faces[:],
                plane_co=co,
                plane_no=no,
            )
    half = Vector((w / 2, d / 2, h / 2))
    r = min(corner, *(0.98 * t for t in half))
    for v in bm.verts:
        p = Vector([v.co[i] * 2 * half[i] for i in range(3)])
        core = Vector([max(r - half[i], min(half[i] - r, p[i])) for i in range(3)])
        out = p - core
        if out.length > 1e-6:
            # Pull the square corner onto the rounded one.
            p = core + out.normalized() * r
        v.co = p
    bmesh.ops.triangulate(bm, faces=[f for f in bm.faces if len(f.verts) > 4])
    mesh = bpy.data.meshes.new("Cloth")
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    return mesh


def settle(mesh, key, frames, colliders=(), pin=None, post=2, **cfg):
    """Run Blender's cloth solver and return the settled mesh. Results are
    cached beside the private project; the solver is the slow part."""
    raw = np.empty(len(mesh.vertices) * 3, "f4")
    mesh.vertices.foreach_get("co", raw)
    seed = hashlib.sha256(raw.round(5).tobytes())
    for ob in colliders:
        co = np.empty(len(ob.data.vertices) * 3, "f4")
        ob.data.vertices.foreach_get("co", co)
        seed.update(co.round(5).tobytes() + repr(ob.matrix_world).encode())
    seed.update(
        json.dumps([key, frames, pin and len(pin), post, cfg], sort_keys=True).encode()
    )
    path = CACHE / f"cloth-{seed.hexdigest()[:20]}.npy"
    if path.exists():
        mesh.vertices.foreach_set("co", np.load(path))
        mesh.update()
    else:
        scene = bpy.context.scene
        ob = bpy.data.objects.new("Solve", mesh)
        scene.collection.objects.link(ob)
        mod = ob.modifiers.new("Cloth", "CLOTH")
        s = mod.settings
        s.quality = 7
        s.mass = cfg.get("mass", 0.35)
        s.tension_stiffness = s.compression_stiffness = cfg.get("stiff", 18)
        s.shear_stiffness = cfg.get("shear", 8)
        s.bending_stiffness = cfg.get("bend", 0.6)
        s.air_damping = 2
        s.tension_damping = s.compression_damping = s.shear_damping = 12
        s.shrink_min = cfg.get("shrink", 0)
        s.effector_weights.gravity = cfg.get("gravity", 1)
        if "pressure" in cfg:
            s.use_pressure = True
            s.uniform_pressure_force = cfg["pressure"]
        if pin:
            group = ob.vertex_groups.new(name="pin")
            group.add(list(pin), 1, "REPLACE")
            s.vertex_group_mass = "pin"
            s.pin_stiffness = cfg.get("hold", 1)
        mod.collision_settings.use_self_collision = cfg.get("self", False)
        mod.collision_settings.distance_min = 0.006
        mod.collision_settings.self_distance_min = 0.006
        mod.point_cache.frame_end = frames
        for c in colliders:
            if "Collision" not in c.modifiers:
                c.modifiers.new("Collision", "COLLISION")
                c.collision.thickness_outer = 0.012
                c.collision.cloth_friction = 25
        scene.frame_end = frames
        for f in range(1, frames + 1):
            scene.frame_set(f)
        solved = ob.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
        co = np.empty(len(solved.vertices) * 3, "f4")
        solved.vertices.foreach_get("co", co)
        np.save(path, co)
        scene.frame_set(1)
        bpy.data.objects.remove(ob)
        mesh.vertices.foreach_set("co", co)
        mesh.update()
    if post:
        bm = bmesh.new()
        bm.from_mesh(mesh)
        for _ in range(post):
            bmesh.ops.smooth_vert(
                bm,
                verts=bm.verts,
                factor=0.35,
                use_axis_x=True,
                use_axis_y=True,
                use_axis_z=True,
            )
        bm.to_mesh(mesh)
        bm.free()
    return mesh


def fit(mesh, size):
    """Scale a settled cushion back into its slot."""
    co = np.empty(len(mesh.vertices) * 3, "f4")
    mesh.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    lo, hi = co.min(0), co.max(0)
    want = np.array([size[0], size[2], size[1]])
    co = (co - (lo + hi) / 2) * (want / (hi - lo))
    mesh.vertices.foreach_set("co", co.ravel().astype("f4"))
    mesh.update()
    return mesh


def panels(mesh, numbers):
    """Remember which cut of cloth each face belongs to, for atlas.py."""
    mesh.attributes.new("panel", "INT", "FACE").data.foreach_set("value", numbers)


def cut_side(normal):
    axis = max(range(3), key=lambda i: abs(normal[i]))
    return 2 * axis + (normal[axis] > 0)


def piping(mesh, sides, mat, radius):
    """Sew a welt along the seams around the given cuts of cloth."""
    number = [0] * len(mesh.polygons)
    mesh.attributes["panel"].data.foreach_get("value", number)
    owners = {}
    for poly in mesh.polygons:
        for key in poly.edge_keys:
            owners.setdefault(key, []).append(number[poly.index])
    for side in sides:
        links = {}
        for (a, b), who in owners.items():
            if len(who) == 2 and (who[0] == side) != (who[1] == side):
                links.setdefault(a, []).append(b)
                links.setdefault(b, []).append(a)
        if not links or any(len(v) != 2 for v in links.values()):
            continue
        start = here = next(iter(links))
        loop, before = [], None
        while True:
            loop.append(here)
            onward = [v for v in links[here] if v != before]
            before, here = here, onward[0]
            if here == start:
                break
        points = [
            mesh.vertices[v].co + mesh.vertices[v].normal * radius * 0.35 for v in loop
        ]
        # Even out the grid's staircase before sweeping the cord.
        for _ in range(3):
            points = [
                (points[i - 1] + points[i] * 2 + points[(i + 1) % len(points)]) / 4
                for i in range(len(points))
            ]
        points = points[::2] if len(points) > 90 else points
        tube(
            mat,
            [(q.x, q.z, -q.y) for q in points],
            radius,
            5,
            1,
            closed=True,
            name="Welt",
            sharp=0,
        )


def cushion(
    mat, c, size, seed=0, step=0.03, corner=0.05, frames=26, name="Cushion", **kw
):
    """A stuffed, boxed cushion: extra cloth under pressure buckles at the
    seams the way a slipcover does."""
    angles = {k: kw.pop(k) for k in ("yaw", "pitch", "roll") if k in kw}
    sim = {
        k: kw.pop(k)
        for k in ("pressure", "shrink", "bend", "stiff", "gravity", "post")
        if k in kw
    }
    w, h, d = size
    mesh = _grid_box(w, h, d, step, corner)
    rng = np.random.default_rng(seed)
    a = rng.uniform(0, 6.28, 6)
    for v in mesh.vertices:
        x, y, z = v.co
        v.co.y += 0.004 * sin(19 * x + a[0]) * sin(23 * z + a[1])
        v.co.z += 0.004 * sin(21 * x + a[2]) * sin(17 * y + a[3])
        v.co.x += 0.003 * sin(18 * y + a[4]) * sin(20 * z + a[5])
    panels(mesh, [cut_side(poly.normal) for poly in mesh.polygons])
    # Lay the fabric out before it buckles, as an upholsterer would cut it.
    project(mesh, None)
    sim.setdefault("pressure", 3.2)
    sim.setdefault("shrink", -0.07)
    sim.setdefault("gravity", 0.0)
    post = sim.pop("post", 2)
    mesh = settle(mesh, f"cushion{seed}", frames, post=post, **sim)
    fit(mesh, size)
    welt = kw.pop("welt", None)
    with at(*c, **angles):
        ob = emit(name, mesh, mat, sharp=0, **kw)
        if welt:
            piping(mesh, *welt)
        return ob


def pillow(mat, c, w, h, puff, seed=0, step=0.022, name="Pillow", **kw):
    """Two sheets sewn at the edge and inflated."""
    angles = {k: kw.pop(k) for k in ("yaw", "pitch", "roll") if k in kw}
    n = round(w / step)
    m = round(h / step)
    rng = np.random.default_rng(seed)
    a = rng.uniform(0, 6.28, 4)
    bm = bmesh.new()
    uv = bm.loops.layers.uv.new("metres")
    sides = []
    for s in (-1, 1):
        sides.append(
            [
                [
                    bm.verts.new(
                        (
                            w * (i / n - 0.5),
                            s * 0.012 * (1 if 0 < i < n and 0 < j < m else 0)
                            + 0.004 * sin(i * 0.9 + a[0]) * sin(j * 0.8 + a[1]),
                            h * (j / m - 0.5),
                        )
                    )
                    if s < 0 or (0 < i < n and 0 < j < m)
                    else sides[0][j][i]
                    for i in range(n + 1)
                ]
                for j in range(m + 1)
            ]
        )
    for s, grid in zip((-1, 1), sides):
        for j in range(m):
            for i in range(n):
                q = [(i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)]
                face = bm.faces.new([grid[b][k] for k, b in (q if s < 0 else q[::-1])])
                for loop, (k, b) in zip(face.loops, q if s < 0 else q[::-1]):
                    loop[uv].uv = (w * k / n, h * b / m)
    mesh = from_bmesh(name, bm)
    half = len(mesh.polygons) // 2
    panels(mesh, [int(i >= half) for i in range(2 * half)])
    settle(
        mesh,
        f"pillow{seed}",
        28,
        pressure=2.6,
        shrink=-0.04,
        bend=0.25,
        gravity=0,
        post=1,
    )
    fit(mesh, (w, h, puff))
    with at(*c, **angles):
        return emit(name, mesh, mat, sharp=0, **kw)


def proxy_box(c, size, bevel=0.05, **angles):
    """A temporary collider. Studio units; remove after the solve."""
    ob = box("wall", c, size, bevel=bevel, seg=4, **angles)
    mesh = ob.data
    mesh.transform(ob.matrix_world)
    ob.matrix_world = Matrix.Identity(4)
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.triangulate(bm, faces=bm.faces)
    bmesh.ops.subdivide_edges(bm, edges=bm.edges, cuts=2, use_grid_fill=True)
    bm.to_mesh(mesh)
    bm.free()
    return ob
