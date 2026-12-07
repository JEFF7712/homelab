"""Vendored dependency loading and PDF page rendering.

Text extraction misses handwriting, scans and most equations: a tablet
export may carry no text at all or an OCR layer like "Lacture 34 σa CLT".
For those pages the server sends a rendered PNG, which a multimodal model
reads directly, instead of (or beside) the extracted text.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import platform
import re
import shutil
import struct
import sys
import tempfile
import threading
import urllib.request
import zipfile
import zlib
from pathlib import Path
from typing import Any

_modules: dict[str, Any] = {}
# PDFium is not thread-safe and the HTTP server is threaded.
pdfium_lock = threading.Lock()

MAX_SIDE_PX = 2000
MAX_SCANNED_OBJECTS = 20_000
# Pages whose drawing outweighs their text: ink strokes, scans, outlined
# text and diagrams. Handwritten notes run to hundreds of stroke paths.
INK_PATHS = 100
IMAGE_COVERAGE = 0.25
# Below this many letters and digits the extracted text adds little to an image.
TEXT_WORTH_SENDING = 200
SPARSE_TEXT = 20
MATH_SYMBOLS = 5
MATH = re.compile("[Ͱ-Ͽ←-⇿∀-⋿⨀-⫿√∫\U0001d400-\U0001d7ff]")


def load(deps: Path, name: str, fetched: Path | None = None) -> Any:
    """Import a dependency. With a manifest in deps, as in the container,
    a pure wheel is imported from deps after its digest check, and a native
    one from the directory fetch() unpacked it into under `fetched`.
    Otherwise (no manifest, or not fetched yet) the installed package."""
    if name in _modules:
        return _modules[name]
    for dependency in _entries(deps):
        if dependency["name"] != name:
            continue
        if dependency.get("fetch"):
            # fetch() names the directory only after the digest check.
            unpacked = (fetched or deps) / dependency["sha256"][:32]
            if unpacked.is_dir():
                sys.path.insert(0, str(unpacked))
            continue
        wheel = deps / dependency["filename"]
        if _sha256(wheel) != dependency["sha256"]:
            raise RuntimeError(f"dependency digest mismatch: {wheel.name}")
        sys.path.insert(0, str(wheel))
    _modules[name] = importlib.import_module(name)
    return _modules[name]


def fetch(deps: Path, fetched: Path) -> int:
    """Download the manifest's native wheels for this machine once, refuse
    any other digest and unpack them for load(). They are too large for the
    ConfigMap that carries deps, and a shared library cannot load from a zip."""
    count = 0
    for dependency in _entries(deps):
        target = fetched / dependency["sha256"][:32]
        if not dependency.get("fetch") or target.is_dir():
            continue
        fetched.mkdir(parents=True, exist_ok=True)
        partial = fetched / (dependency["filename"] + ".part")
        staging = Path(tempfile.mkdtemp(dir=fetched))
        try:
            with (
                urllib.request.urlopen(dependency["url"], timeout=120) as response,
                partial.open("wb") as out,
            ):
                while chunk := response.read(1 << 20):
                    out.write(chunk)
            if _sha256(partial) != dependency["sha256"]:
                raise RuntimeError(f"{dependency['filename']} failed its digest check")
            with zipfile.ZipFile(partial) as archive:
                archive.extractall(staging)
            # mkdtemp is private; the MCP server may run as another user.
            staging.chmod(0o755)
            staging.rename(target)
            count += 1
        finally:
            partial.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)
    return count


def _entries(deps: Path) -> list[dict[str, Any]]:
    """Manifest entries for this machine; none without a manifest."""
    manifest = deps / "manifest.json"
    if not manifest.exists():
        return []
    return [
        dependency
        for dependency in json.loads(manifest.read_text())
        if dependency.get("machine", platform.machine()) == platform.machine()
    ]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def profile(page: Any, pdfium: Any) -> dict[str, Any]:
    """Counts the drawing on a page: stroke paths and image coverage."""
    raw = pdfium.raw
    width, height = page.get_size()
    area = max(width * height, 1.0)
    paths = images = 0
    covered = 0.0
    for number, obj in enumerate(page.get_objects(max_depth=4)):
        if number >= MAX_SCANNED_OBJECTS:
            break
        if obj.type == raw.FPDF_PAGEOBJ_PATH:
            paths += 1
        elif obj.type == raw.FPDF_PAGEOBJ_IMAGE:
            images += 1
            left, bottom, right, top = obj.get_bounds()
            covered += max(0.0, right - left) * max(0.0, top - bottom)
    return {
        "paths": paths,
        "images": images,
        "image_coverage": round(min(covered / area, 1.0), 2),
    }


def _graphic(drawing: dict[str, Any]) -> bool:
    return drawing["image_coverage"] >= IMAGE_COVERAGE or drawing["paths"] >= INK_PATHS


def classify(text: str, drawing: dict[str, Any]) -> tuple[str, str]:
    """What to send for a page in auto mode: text, image or both, and why."""
    letters = sum(c.isalnum() for c in text)
    graphic = _graphic(drawing)
    if graphic and letters >= TEXT_WORTH_SENDING:
        return "both", "drawing, scan or handwriting beside extracted text"
    if graphic:
        return "image", "handwriting, scan or diagram with little extractable text"
    if letters < SPARSE_TEXT and (drawing["paths"] or drawing["images"]):
        return "image", "little extractable text"
    if len(MATH.findall(text)) >= MATH_SYMBOLS:
        return "both", "equations, which text extraction garbles"
    return "text", "extracted text"


def transcription_priority(text: str, drawing: dict[str, Any]) -> int | None:
    """1 for a page whose text is missing or unusable (handwriting, scans),
    2 for drawing beside usable text (annotated slides, figures), None when
    the extracted text already says what the page says."""
    letters = sum(c.isalnum() for c in text)
    if _graphic(drawing):
        return 2 if letters >= TEXT_WORTH_SENDING else 1
    if letters < SPARSE_TEXT and (drawing["paths"] or drawing["images"]):
        return 1
    return None


def render_png(
    page: Any, pdfium: Any, dpi: int, max_side: int = MAX_SIDE_PX
) -> tuple[bytes, int, int]:
    """Renders a page to an RGB PNG at dpi, capped at max_side pixels."""
    width, height = page.get_size()
    scale = min(dpi / 72, max_side / max(width, height, 1.0))
    bitmap = page.render(
        scale=scale,
        force_bitmap_format=pdfium.raw.FPDFBitmap_BGR,
        rev_byteorder=True,
    )
    try:
        return (
            encode_png(
                memoryview(bitmap.buffer).cast("B"),
                bitmap.width,
                bitmap.height,
                bitmap.stride,
            ),
            bitmap.width,
            bitmap.height,
        )
    finally:
        bitmap.close()


def encode_png(pixels: memoryview, width: int, height: int, stride: int) -> bytes:
    """8-bit RGB rows, each stride bytes apart, as a PNG (filter type 0)."""
    row = width * 3
    scanlines = b"".join(
        b"\x00" + pixels[y * stride : y * stride + row] for y in range(height)
    )

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(scanlines, 6))
        + chunk(b"IEND", b"")
    )
