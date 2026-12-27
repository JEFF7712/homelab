from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Stands in for `nix print-dev-env ./flake --profile PROFILE`.
NIX = """#!/usr/bin/env bash
echo run >>"$NIX_LOG"
[[ -z "${NIX_FAILS:-}" ]] || exit 3
ln -sfn "$NIX_STORE_PATH" "$4"
echo "export HOMELAB_DEV_SHELL=default"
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

    def environment(self, **extra: str) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k != "HOMELAB_DEV_SHELL"}
        env.update(
            PATH=f"{self.root / 'bin'}:{os.environ['PATH']}",
            XDG_CACHE_HOME=str(self.root / "cache"),
            NIX_LOG=str(self.root / "nix.log"),
            NIX_STORE_PATH=str(self.root / "store"),
            **extra,
        )
        return env

    def run_dev(self, *command: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.root / "scripts/dev"), *command],
            env=self.environment(**extra),
            timeout=30,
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

    def test_concurrent_first_use_publishes_once(self) -> None:
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = [pool.submit(self.marker) for _ in range(4)]
        self.assertEqual([result.result() for result in results], ["1"] * 4)
        self.assertEqual((self.root / "nix.log").read_text(), "run\n")

    def test_checkouts_do_not_share_output_paths(self) -> None:
        self.assertEqual(self.marker(), "1")
        other = self.root / "other"
        for directory in ("flake", "nix", "scripts"):
            shutil.copytree(self.root / directory, other / directory)
        result = subprocess.check_output(
            ["bash", str(other / "scripts/dev"), "bash", "-c", 'echo "$MARKER"'],
            env=self.environment(),
            text=True,
        )
        self.assertEqual(result.strip(), "2")

    def test_pruning_skips_live_commands_then_reclaims_idle_entries(self) -> None:
        with subprocess.Popen(
            [
                "bash",
                str(self.root / "scripts/dev"),
                "bash",
                "-c",
                "echo ready; read -r line",
            ],
            env=self.environment(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as process:
            assert process.stdout and process.stdin
            try:
                self.assertEqual(process.stdout.readline().strip(), "ready")
                entry = next(
                    (self.root / "cache").glob("homelab-dev-shell/*/env.sh")
                ).parent
                os.utime(entry, (1, 1))
                (self.root / "nix/tool.nix").write_text("v2")
                self.assertEqual(self.marker(), "2")
                self.assertTrue(entry.exists())
            finally:
                process.stdin.close()
        (self.root / "nix/tool.nix").write_text("v3")
        self.assertEqual(self.marker(), "3")
        self.assertFalse(entry.exists())

    def test_bad_source_never_runs_the_command(self) -> None:
        self.assertEqual(self.marker(), "1")
        script = next((self.root / "cache").glob("homelab-dev-shell/*/env.sh"))
        for contents in ("return 7", "export HOMELAB_DEV_SHELL=ops", "true"):
            script.write_text(contents)
            result = self.run_dev("echo", "ran")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, "")

    def test_slim_shells_do_not_substitute_for_default(self) -> None:
        for shell in ("ci", "ops"):
            result = self.run_dev(
                "bash", "-c", 'echo "$HOMELAB_DEV_SHELL"', HOMELAB_DEV_SHELL=shell
            )
            self.assertEqual(result.stdout.strip(), "default")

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
