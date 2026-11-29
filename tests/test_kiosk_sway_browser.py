from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

LAUNCHER = (
    Path(__file__).resolve().parent.parent / "flake/modules/kiosk-sway-browser.sh"
)


class KioskSwayBrowserTests(unittest.TestCase):
    def test_relaunches_on_browser_exit_and_stops_when_sway_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for name, body in {
                "swaymsg": 'test "$2" = "$SWAYSOCK" && test ! -f sway-stopped',
                "browser": (
                    "if [ -f browser-started ]; then touch sway-stopped; fi\n"
                    "echo launch >> browser-started\n"
                    "exit 42"
                ),
                "sleep": 'echo "$1" >> retry-delays',
            }.items():
                script = directory / name
                script.write_text(f"#!/bin/sh\n{body}\n")
                script.chmod(0o755)

            result = subprocess.run(
                ["bash", str(LAUNCHER), "./swaymsg", "./browser"],
                cwd=directory,
                env={
                    **os.environ,
                    "SWAYSOCK": "session-socket",
                    "PATH": f"{directory}:{os.environ['PATH']}",
                },
                capture_output=True,
                text=True,
                check=True,
                timeout=5,
            )

            self.assertEqual(
                (directory / "browser-started").read_text(), "launch\n" * 2
            )
            self.assertEqual((directory / "retry-delays").read_text(), "3\n" * 2)
            self.assertEqual(result.stderr.count("exited with status 42"), 2)
