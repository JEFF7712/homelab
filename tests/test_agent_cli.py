from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.agent_helpers import commit, make_repository

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
COMMANDS = (
    "context",
    "doctor",
    "check-changed",
    "status",
)
JSON_COMMANDS = ("context", "doctor", "check-changed", "status")


def run_agent(
    *arguments: str, cwd: Path = REPOSITORY_ROOT
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scripts.agent", *arguments],
        cwd=cwd,
        env={**os.environ, "PYTHONPATH": str(REPOSITORY_ROOT)},
        capture_output=True,
        text=True,
        check=False,
    )


class AgentCliTest(unittest.TestCase):
    def test_context_failure_has_a_json_envelope(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            result = run_agent("context", "--json", cwd=Path(directory))
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["command"], "context")
        self.assertEqual(payload["status"], "error")
        self.assertEqual(result.stderr, "")

    def test_help_lists_public_commands(self) -> None:
        result = run_agent("--help")

        self.assertEqual(result.returncode, 0, result.stderr)
        for command in COMMANDS:
            self.assertIn(command, result.stdout)

    def test_structured_commands_accept_json_option(self) -> None:
        for command in JSON_COMMANDS:
            with self.subTest(command=command):
                result = run_agent(command, "--help")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--json", result.stdout)

    def test_context_json_reports_git_checkout_and_untracked_files(self) -> None:
        with tempfile.TemporaryDirectory(prefix="agent cli repo ") as directory:
            repository = make_repository(Path(directory))
            (repository / "tracked.txt").write_text("tracked\n", encoding="utf-8")
            commit(repository, "initial")
            (repository / "tracked.txt").write_text("modified\n", encoding="utf-8")
            (repository / "new file.txt").write_text("untracked\n", encoding="utf-8")

            result = run_agent("context", "--json", cwd=repository)

            subprocess.run(
                ["git", "checkout", "--detach", "-q"], cwd=repository, check=True
            )
            detached = run_agent("context", "--json", cwd=repository)

        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["command"], "context")
        self.assertEqual(payload["repository"]["root"], str(repository.resolve()))
        self.assertEqual(payload["repository"]["branch"], "main")
        self.assertFalse(payload["repository"]["detached"])
        self.assertRegex(payload["repository"]["head"], r"^[0-9a-f]{40}$")
        self.assertTrue(payload["repository"]["dirty"])
        self.assertEqual(payload["repository"]["dirty_summary"]["unstaged"], 1)
        self.assertEqual(payload["repository"]["dirty_summary"]["untracked"], 1)
        self.assertIn("new file.txt", payload["repository"]["dirty_summary"]["files"])
        self.assertEqual(detached.returncode, 0, detached.stderr)
        detached_payload = json.loads(detached.stdout)
        self.assertIsNone(detached_payload["repository"]["branch"])
        self.assertTrue(detached_payload["repository"]["detached"])

    def test_unknown_command_exits_two_without_traceback(self) -> None:
        result = run_agent("does-not-exist")

        self.assertEqual(result.returncode, 2)
        self.assertNotIn("Traceback", result.stderr)

    def test_validation_and_formatting_have_no_cli_stubs(self) -> None:
        for command in ("check", "fmt", "fmt-check"):
            with self.subTest(command=command):
                result = run_agent(command)

                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("not implemented", result.stderr)

    def test_doctor_returns_its_structured_contract(self) -> None:
        result = run_agent("doctor", "--json")

        self.assertIn(result.returncode, {0, 1})
        payload = json.loads(result.stdout)
        self.assertEqual(payload["command"], "doctor")
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
