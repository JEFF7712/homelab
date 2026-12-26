from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.agent_helpers import commit, make_repository

ROOT = Path(__file__).resolve().parents[1]


class LintChangedTest(unittest.TestCase):
    """Narrowing must never reach CI, whose lint gates the merge."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = make_repository(Path(temporary.name))
        for directory in ("scripts/checks", "gitops/app", "bin"):
            (self.root / directory).mkdir(parents=True)
        shutil.copy(
            ROOT / "scripts/checks/lint-changed.sh", self.root / "scripts/checks"
        )
        for name in ("old.yaml", "gone.yaml", "app/edited.yaml"):
            (self.root / "gitops" / name).write_text("a: 1\n")
        (self.root / ".yamllint.yml").write_text("extends: default\n")
        (self.root / "old.nix").write_text("{ }\n")
        for tool in ("yamllint", "nixfmt"):
            stub = self.root / "bin" / tool
            stub.write_text(f'#!{shutil.which("bash")}\necho "$@"\n')
            stub.chmod(0o755)
        commit(self.root, "main")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def git(self, *arguments: str) -> None:
        subprocess.run(["git", *arguments], cwd=self.root, check=True)

    def lint(self, *arguments: str, **extra: str) -> list[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("CI")}
        env.update(extra, PATH=f"{self.root / 'bin'}:{os.environ['PATH']}")
        return subprocess.run(
            ["bash", "scripts/checks/lint-changed.sh", *arguments],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()

    def change(self) -> None:
        (self.root / "gitops/committed.yaml").write_text("b: 1\n")
        (self.root / "gitops/gone.yaml").unlink()
        commit(self.root, "branch")
        (self.root / "gitops/app/edited.yaml").write_text("a: 2\n")
        (self.root / "gitops/untracked.yml").write_text("c: 1\n")
        (self.root / "new.nix").write_text("{ }\n")

    def test_local_runs_check_committed_edited_and_untracked_files(self) -> None:
        self.assertEqual(self.lint("yaml", "gitops"), [])
        self.change()
        self.assertEqual(
            sorted(self.lint("yaml", "gitops")),
            [
                "gitops/app/edited.yaml",
                "gitops/committed.yaml",
                "gitops/untracked.yml",
            ],
        )
        self.assertEqual(self.lint("nix"), ["--check", "new.nix"])

    def test_ci_and_an_unknown_base_check_everything(self) -> None:
        self.change()
        for extra in ({"CI": "true"}, {"CI_PIPELINE_EVENT": "push"}):
            with self.subTest(extra=extra):
                self.assertEqual(self.lint("yaml", "gitops", **extra), ["gitops"])
                self.assertIn("old.nix", self.lint("nix", **extra))
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.assertEqual(self.lint("yaml", "gitops"), ["gitops"])

    def test_a_changed_configuration_checks_everything(self) -> None:
        (self.root / ".yamllint.yml").write_text("extends: relaxed\n")
        self.assertEqual(self.lint("yaml", "gitops"), ["gitops"])


if __name__ == "__main__":
    unittest.main()
