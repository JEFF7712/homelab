"""The LED matrix image's build context holds everything its Dockerfile copies.

services/led-matrix/.dockerignore excludes everything and lists what may
enter the build context. A module copied by the Dockerfile but missing there
built fine locally from a full checkout and failed matrix-publish with
'"/ha_publish.py": not found' (pipeline #23493).
"""

from __future__ import annotations

import shlex
import unittest
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1] / "services/led-matrix"


def copied_sources() -> list[str]:
    sources = []
    for line in (SERVICE / "Dockerfile").read_text().splitlines():
        words = shlex.split(line)
        if not words or words[0].upper() != "COPY":
            continue
        args = [word for word in words[1:] if not word.startswith("--")]
        if any(word.startswith("--from") for word in words[1:]):
            continue
        sources += args[:-1]
    return sources


def allowed() -> set[str]:
    return {
        line[1:].rstrip("/")
        for line in (SERVICE / ".dockerignore").read_text().splitlines()
        if line.startswith("!")
    }


class BuildContextTest(unittest.TestCase):
    def test_every_copied_source_enters_the_build_context(self) -> None:
        sources = copied_sources()
        self.assertIn("ha_matrix_streamer.py", sources)
        for source in sources:
            with self.subTest(source=source):
                self.assertIn(source.rstrip("/"), allowed())
                # The wheelhouse is fetched at build time; sources are checked in.
                if source.endswith(".py"):
                    self.assertTrue((SERVICE / source).exists())

    def test_every_module_the_entrypoint_imports_is_copied(self) -> None:
        sources = set(copied_sources())
        for module in ("ha_source", "ha_publish", "fireworks_audio"):
            with self.subTest(module=module):
                self.assertIn(f"{module}.py", sources)


if __name__ == "__main__":
    unittest.main()
