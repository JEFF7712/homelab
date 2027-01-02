from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.agent_helpers import commit, make_repository

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def run_agent(repository: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "PYTHONPATH": str(REPOSITORY_ROOT)}
    return subprocess.run(
        [sys.executable, "-m", "scripts.agent", *arguments],
        cwd=repository,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


class AgentContextTest(unittest.TestCase):
    def make_repo(self, directory: str) -> Path:
        repository = make_repository(Path(directory))
        (repository / "tracked.txt").write_text("initial\n", encoding="utf-8")
        commit(repository, "initial")
        return repository

    def test_environment_hints_are_local_and_do_not_expose_secrets(self) -> None:
        from scripts.agent.context import environment_payload

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            token = root / ".agent-state/home-assistant/token"
            token.parent.mkdir(parents=True)
            token.write_text("file-secret")
            with (
                patch.dict(
                    os.environ,
                    {"HASS_TOKEN": "env-secret", "KUBECONFIG": "/missing/config"},
                    clear=True,
                ),
                patch("scripts.agent.context.Path.home", return_value=root),
                patch("scripts.agent.context.shutil.which", return_value=None),
                patch(
                    "scripts.agent.context.socket.gethostname", return_value="test-vm"
                ),
                patch.object(
                    Path,
                    "read_text",
                    side_effect=AssertionError("must not read credentials"),
                ),
            ):
                payload = environment_payload(root)
            self.assertEqual(payload["hostname"], "test-vm")
            self.assertTrue(payload["credential_hints"]["home-assistant"])
            self.assertTrue(payload["credential_hints"]["kubernetes"])
            self.assertFalse(payload["credential_hints"]["woodpecker"])
            self.assertFalse(any(payload["tools"].values()))
            self.assertNotIn("secret", json.dumps(payload))

    def test_text_output_is_bounded_and_reports_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = self.make_repo(directory)
            for index in range(800):
                (repository / f"long changed filename {index:04d}.txt").write_text("x")
            result = run_agent(repository, "context")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(len(result.stdout.encode()), 2048)
        self.assertIn("800 untracked", result.stdout)
        self.assertIn("[788 more]", result.stdout)

    def test_reports_how_far_the_checkout_is_behind_main(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = self.make_repo(directory)
            without_remote = run_agent(repository, "context").stdout
            (repository / "tracked.txt").write_text("newer\n", encoding="utf-8")
            commit(repository, "newer")
            for arguments in (
                ("update-ref", "refs/remotes/origin/main", "HEAD"),
                ("reset", "-q", "--hard", "HEAD~1"),
            ):
                subprocess.run(["git", *arguments], cwd=repository, check=True)
            behind = run_agent(repository, "context").stdout
        self.assertIn("origin/main unavailable", without_remote)
        self.assertIn("1 behind origin/main", behind)


if __name__ == "__main__":
    unittest.main()
