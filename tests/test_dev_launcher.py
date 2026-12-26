from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Stands in for `nix print-dev-env ./flake --profile PROFILE`.
NIX = """#!/usr/bin/env bash
echo run >>"$NIX_LOG"
[[ -z "${NIX_FAILS:-}" ]] || exit 3
ln -sfn "$NIX_STORE_PATH" "$4"
echo "export MARKER=$(wc -l <"$NIX_LOG")"
"""


class DevLauncherTest(unittest.TestCase):
    """A stale environment would run checks with the wrong tools."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for directory in ("scripts", "flake", "nix", "bin", "store"):
            (self.root / directory).mkdir()
        shutil.copy(ROOT / "scripts/dev", self.root / "scripts/dev")
        for name in ("flake/flake.nix", "flake/flake.lock", "nix/tool.nix"):
            (self.root / name).write_text("{}\n")
        nix = self.root / "bin/nix"
        nix.write_text(NIX)
        nix.chmod(0o755)

    def run_dev(self, *command: str, **extra: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if k != "HOMELAB_DEV_SHELL"}
        env.update(
            PATH=f"{self.root / 'bin'}:{os.environ['PATH']}",
            XDG_CACHE_HOME=str(self.root / "cache"),
            NIX_LOG=str(self.root / "nix.log"),
            NIX_STORE_PATH=str(self.root / "store"),
            **extra,
        )
        return subprocess.run(
            ["bash", str(self.root / "scripts/dev"), *command],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def marker(self) -> str:
        return self.run_dev("bash", "-c", 'echo "$MARKER"').stdout.strip()

    def test_only_a_change_to_the_shell_definition_evaluates_again(self) -> None:
        self.assertEqual(self.marker(), "1")
        (self.root / "scripts/other.py").write_text("changed\n")
        self.assertEqual(self.marker(), "1")
        for count, name in enumerate(
            ("flake/flake.nix", "flake/flake.lock", "nix/tool.nix"), start=2
        ):
            with self.subTest(name=name):
                (self.root / name).write_text("{ }\n")
                self.assertEqual(self.marker(), str(count))

    def test_a_collected_shell_is_evaluated_again(self) -> None:
        self.assertEqual(self.marker(), "1")
        (self.root / "store").rmdir()
        self.marker()
        self.assertEqual((self.root / "nix.log").read_text().count("run"), 2)

    def test_a_failed_evaluation_runs_nothing_and_is_not_cached(self) -> None:
        failed = self.run_dev("echo", "ran", NIX_FAILS="1")
        self.assertEqual((failed.returncode, failed.stdout), (3, ""))
        self.assertEqual(self.marker(), "2")

    def test_arguments_and_exit_status_pass_through(self) -> None:
        result = self.run_dev(
            "bash", "-c", 'printf "%s|" "$@"; exit 7', "x", "a b", "$"
        )
        self.assertEqual((result.returncode, result.stdout), (7, "a b|$|"))


if __name__ == "__main__":
    unittest.main()
