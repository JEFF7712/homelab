"""Nightly agent workspace disk backups on homelab-04 and homelab-05."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "flake/modules/agent_workspace_backup.sh"
SUCCESS = "agent_workspace_backup_last_success_timestamp_seconds"

BTRFS = """#!/usr/bin/env bash
case "$2" in
  snapshot) mkdir "$5" && cp -r "$4/agent-workspaces" "$5/" ;;
  delete) rm -r "$3" ;;
esac
"""
RESTIC = """#!/usr/bin/env bash
echo "$*" >> "$CALLS"
if [[ "$*" == *" backup "* ]]; then
  cat "${@: -1}/rupan/disks/nixos.qcow2" >> "$CALLS" || exit 1
  exit "$BACKUP_STATUS"
fi
"""


class AgentWorkspaceBackupTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        disks = self.root / "persist/agent-workspaces/rupan/disks"
        disks.mkdir(parents=True)
        (disks / "nixos.qcow2").write_text("disk contents\n")
        self.frozen = self.root / "persist/agent-workspace-backup/frozen"
        self.metrics = self.root / "backup.prom"
        self.calls = self.root / "calls"
        binaries = self.root / "bin"
        binaries.mkdir()
        for name, text in {"btrfs": BTRFS, "restic": RESTIC}.items():
            (binaries / name).write_text(text)
            (binaries / name).chmod(0o755)

    def backup(self, status: int = 0) -> dict[str, float]:
        result = subprocess.run(
            ["bash", "-euo", "pipefail", str(SCRIPT)],
            env={
                **os.environ,
                "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
                "BACKUP_HOST": "homelab-05",
                "PERSIST": str(self.root / "persist"),
                "WORKSPACES": "agent-workspaces",
                "METRICS": str(self.metrics),
                "CALLS": str(self.calls),
                "BACKUP_STATUS": str(status),
            },
            capture_output=True,
            text=True,
            check=False,
        )
        # A failed unit would block host deployments.
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.frozen.exists())
        lines = self.metrics.read_text().splitlines()
        return {
            name: float(value)
            for name, value in (
                line.split() for line in lines if not line.startswith("#")
            )
        }

    def test_backs_up_the_frozen_disks_after_a_killed_run(self) -> None:
        self.frozen.mkdir(parents=True)
        metrics = self.backup()
        self.assertIn("disk contents", self.calls.read_text())
        # Retention groups by host, so each host must use its own name.
        self.assertIn("--host homelab-05", self.calls.read_text())
        self.assertEqual(metrics["agent_workspace_backup_last_status"], 1)
        self.assertGreater(metrics[SUCCESS], 0)

    def test_failure_is_reported_and_keeps_the_last_success(self) -> None:
        self.assertEqual(self.backup(status=1)[SUCCESS], 0)
        succeeded = self.backup()[SUCCESS]
        # Exit 3 means restic could not read every source file.
        failed = self.backup(status=3)
        self.assertEqual(failed["agent_workspace_backup_last_status"], 0)
        self.assertEqual(failed[SUCCESS], succeeded)


if __name__ == "__main__":
    unittest.main()
