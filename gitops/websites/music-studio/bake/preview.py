"""Cycles stills of the model, for checking shapes before a light bake.

blender -b WORK/room.blend --python bake/preview.py -- WORK view[,view] [day|show]
"""

import sys
from math import atan
from pathlib import Path

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).parent))
from lamps import load_shell, sources

args = sys.argv[sys.argv.index("--") + 1 :]
work = Path(args[0])
VIEWS = {
    "Couch": [-3.0, 1.15, 0.05, -3.9, 0.45, 1.1],
    "Lamp": [-3.9, 1.0, -1.0, -4.8, 0.3, -2.0],
    "Sink": [0.35, 1.62, 2.55, 0.85, 0.92, 1.72],
    "Aisle": [-0.9, 1.6, 2.5, 1.2, 0.95, 2.0],
    "Entry": [2.6, 1.6, 2.4, 3.2, 1.2, 5.0],
    "Lamps": [-1.6, 1.5, 0.9, 0.9, 1.0, 1.35],
    "Bins": [-0.6, 1.4, -0.7, -0.1, 0.4, 1.2],
    "Lounge": [-0.79, 1.556, 0.126, -3.69, 1.205, -0.205],
    "Windows": [-3.27, 1.28, 1.03, -3.27, 1.37, -2.2],
    "Dining": [-0.24, 1.46, 0.94, -0.24, 1.33, -2.2],
    "Kitchen": [0.35, 1.48, -0.62, 0.68, 1.22, 1.8],
    "Bars": [-3.69, 1.38, -1.26, -3.69, 1.43, 1.65],
    "Sofa": [-4.33, 1.055, 1.074, -2.86, 1.214, -1.96],
    "Corner": [-3.9, 1.5, 0.9, -2.3, 0.6, -1.4],
    "Cabinet": [-3.6, 1.2, 0.1, -5.3, 0.8, -0.3],
    "Chairs": [-1.0, 1.35, 0.7, 0.75, 0.55, -1.2],
    "Buffet": [0.35, 1.45, 0.75, -1.4, 0.7, -0.9],
    "Range": [0.1, 1.5, 2.35, 0.9, 1.05, 3.7],
}
scene = bpy.context.scene
load_shell(work)
show = len(args) > 2 and args[2] == "show"
hues = [(0.13, 0.19, 1), (1, 0.02, 0.18), (1, 0.29, 0.04), (0.08, 0.27, 1)] + [
    (0.03 + 0.12 * i, 0.3 - 0.035 * i, 1 - 0.1 * i) for i in range(8)
]
lit = sources(work)
for i, name in enumerate(
    ["left", "right", "dining", "counter", *[f"bar{k}" for k in range(8)]]
):
    lit(name, hues[i] if show else (0, 0, 0), 14)
if not show:
    lit("sky", (1, 1, 1), 1)
    lit("sun", (1, 1, 1), 1)
scene.render.engine = "CYCLES"
c = scene.cycles
c.samples = 20
c.use_denoising = True
c.max_bounces = 5
scene.view_settings.view_transform = "AgX"
scene.view_settings.exposure = 1.0 if show else 1.6
scene.render.resolution_x, scene.render.resolution_y = 760, 456
cam = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
scene.collection.objects.link(cam)
scene.camera = cam
cam.data.sensor_fit = "VERTICAL"
cam.data.angle = 2 * atan(0.60)
cam.data.clip_start = 0.02
for view in args[1].split(","):
    v = VIEWS[view]
    a, b = (Vector((v[i], -v[i + 2], v[i + 1])) for i in (0, 3))
    cam.location = a
    cam.rotation_euler = (b - a).to_track_quat("-Z", "Y").to_euler()
    scene.render.image_settings.file_format = "JPEG"
    scene.render.filepath = str(work / f"preview-{view}.jpg")
    bpy.ops.render.render(write_still=True)
