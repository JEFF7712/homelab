from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

LAUNCHER = (
    Path(__file__).resolve().parent.parent / "flake/modules/kiosk-sway-browser.sh"
)
REAL_SLEEP = shutil.which("sleep")

# Stub swaymsg: the session socket must match, get_version fails once
# sway-stopped exists, and get_outputs reports an active output only while
# output-on exists.
SWAYMSG = """\
test "$2" = "$SWAYSOCK" && test ! -f sway-stopped || exit 1
case "$4" in
  get_outputs)
    if [ -f output-on ]; then echo '[{"name":"HDMI-A-2","active":true}]'
    else echo '[{"name":"HDMI-A-2","active":false}]'; fi ;;
esac
"""


class KioskSwayBrowserTests(unittest.TestCase):
    def run_launcher(self, directory: Path, stubs: dict[str, str]) -> str:
        stubs = {"swaymsg": SWAYMSG, **stubs}
        for name, body in stubs.items():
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
            timeout=20,
        )
        return result.stderr

    def test_relaunches_on_browser_exit_and_stops_when_sway_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "output-on").touch()
            stderr = self.run_launcher(
                directory,
                {
                    "browser": (
                        "if [ -f browser-started ]; then touch sway-stopped; fi\n"
                        "echo launch >> browser-started\n"
                        "exit 42"
                    ),
                    # The output watcher polls every 5 s; record only the
                    # relaunch delays.
                    "sleep": f'[ "$1" = 3 ] && echo "$1" >> retry-delays\n'
                    f"exec {REAL_SLEEP} 0.05",
                },
            )

            self.assertEqual(
                (directory / "browser-started").read_text(), "launch\n" * 2
            )
            self.assertEqual((directory / "retry-delays").read_text(), "3\n" * 2)
            self.assertEqual(stderr.count("exited with status 42"), 2)

    def test_waits_for_an_active_output_before_launching(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.run_launcher(
                directory,
                {
                    "browser": "touch browser-started sway-stopped",
                    # Each dark poll is counted; the display lights on the third.
                    "sleep": (
                        'echo "$1" >> dark-polls\n'
                        '[ "$(wc -l < dark-polls)" -ge 3 ] && touch output-on\n'
                        f"exec {REAL_SLEEP} 0.01"
                    ),
                },
            )

            self.assertTrue((directory / "browser-started").exists())
            self.assertEqual(
                (directory / "dark-polls").read_text().splitlines()[:3], ["5"] * 3
            )

    def test_stops_browser_after_output_goes_dark(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "output-on").touch()
            stderr = self.run_launcher(
                directory,
                {
                    "browser": (
                        "trap 'kill $!; touch browser-stopped; exit 143' TERM\n"
                        "echo launch >> browser-started\n"
                        f"{REAL_SLEEP} 30 & wait"
                    ),
                    # The display goes dark at the watcher's first poll; once
                    # the browser has stopped, Sway exits to end the run.
                    "sleep": (
                        "rm -f output-on\n"
                        "[ -f browser-stopped ] && touch sway-stopped\n"
                        f"exec {REAL_SLEEP} 0.01"
                    ),
                },
            )

            self.assertEqual((directory / "browser-started").read_text(), "launch\n")
            self.assertTrue((directory / "browser-stopped").exists())
            self.assertIn("No active Sway output", stderr)
            self.assertIn("exited with status 143", stderr)


if __name__ == "__main__":
    unittest.main()
