from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from scripts.agent.checks import (
    CheckSelection,
    SelectedCheck,
    render_check_changed_text,
    run_selection,
    select_checks,
)
from scripts.agent.git_state import collect_git_state
from tests.agent_helpers import commit, make_repository


class AgentCheckSelectionTest(unittest.TestCase):
    def test_repeated_checks_preserve_previous_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = make_repository(Path(directory))
            (root / "source.txt").write_text("initial")
            commit(root, "initial")
            selection = CheckSelection(
                (),
                (
                    SelectedCheck(
                        "docs",
                        (sys.executable, "-c", "print('TOKEN=synthetic-secret')"),
                        ("fixture",),
                    ),
                ),
            )
            first = run_selection(root, selection)
            first_path = Path(first["results"][0]["evidence_path"])
            original = first_path.read_text()
            second = run_selection(root, selection)
            second_path = Path(second["results"][0]["evidence_path"])
            self.assertNotEqual(first_path, second_path)
            self.assertEqual(first_path.read_text(), original)
            self.assertIn("[REDACTED]", original)
            self.assertNotIn("synthetic-secret", original)

    def test_check_reports_source_change_during_execution(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = make_repository(Path(directory))
            (root / "source.txt").write_text("initial")
            commit(root, "initial")
            selection = CheckSelection(
                (),
                (
                    SelectedCheck(
                        "fixture",
                        (
                            sys.executable,
                            "-c",
                            "from pathlib import Path; Path('source.txt').write_text('changed')",
                        ),
                        ("fixture",),
                    ),
                ),
            )
            result = run_selection(root, selection)
            outcome = result["results"][0]
            self.assertEqual(result["status"], "stale")
            self.assertTrue(outcome["verification"]["stale"])
            self.assertEqual(outcome["exit_code"], 0)
            self.assertNotEqual(
                outcome["verification"]["source_fingerprint"],
                outcome["current_fingerprint"],
            )
            self.assertTrue(Path(outcome["report_path"]).is_file())

    def select(self, path: str):
        with tempfile.TemporaryDirectory() as directory:
            repository = make_repository(Path(directory))
            target = repository / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x\n")
            commit(repository, "initial")
            target.write_text("y\n")
            return select_checks(collect_git_state(repository))

    def test_a_change_selects_the_lanes_ci_runs_for_it(self) -> None:
        for path, checks in {
            "services/led-matrix/app.py": ["matrix", "docs"],
            "flake/hosts/homelab-01/default.nix": ["nix:homelab-01"],
            "flake/modules/k3s-server.nix": ["flake"],
            "gitops/platform/namespace.yaml": ["gitops"],
            ".claude/settings.json": ["agent"],
            "docs/readme.md": ["docs"],
            "unknown/code.go": ["full"],
        }.items():
            with self.subTest(path=path):
                selection = self.select(path)
                self.assertEqual([item.name for item in selection.checks], checks)
                self.assertTrue(all(item.reasons for item in selection.checks))

    def test_local_checks_fit_the_shared_agent_memory(self) -> None:
        # Flake check builds and the full unit suite do not.
        (full,) = self.select("unknown/code.go").checks
        self.assertIn("SKIP_FLAKE_CHECK=1", full.command)
        self.assertIn("CI_UNIT_TESTS_EXTERNAL=1", full.command)
        (flake,) = self.select("flake/modules/k3s-server.nix").checks
        self.assertEqual(flake.command[-1], "bash scripts/checks/nix.sh all")
        (python,) = self.select("scripts/deploy_fleet.py").checks
        self.assertIn("CI_UNIT_TEST_JOBS=2", python.command)

    def test_ignored_3d_print_changes_select_no_checks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = make_repository(Path(directory))
            target = repository / "3d-prints" / "wyse5070_extended_t1" / "params.py"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x\n")
            commit(repository, "initial")
            target.write_text("y\n")
            selection = select_checks(collect_git_state(repository))
        self.assertEqual(selection.paths, ())
        self.assertEqual(selection.checks, ())

    def test_deduplicates_checks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repository = make_repository(Path(directory))
            for name in ("opnsense_reconciler/a.py", "opnsense_reconciler/b.py"):
                path = repository / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x")
            state = collect_git_state(repository)
            selection = select_checks(state)
        self.assertEqual([item.name for item in selection.checks].count("python"), 1)

    def test_text_rendering_reports_selection_and_results(self) -> None:
        selection = CheckSelection(
            ("docs/readme.md",),
            (
                SelectedCheck(
                    "docs",
                    ("python", "scripts/checks/docs.py"),
                    ("docs/readme.md changes documentation",),
                ),
            ),
        )
        without_results = render_check_changed_text(selection, selection.to_dict())
        self.assertEqual(
            without_results, "docs: docs/readme.md changes documentation\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "docs.log"
            log.write_text("".join(f"line {number}\n" for number in range(100)))
            outcome = {"name": "docs", "exit_code": 1, "evidence_path": str(log)}
            failed = render_check_changed_text(selection, {"results": [outcome]})
            passed = render_check_changed_text(
                selection, {"results": [{**outcome, "exit_code": 0}]}
            )
        self.assertIn(f"result docs: exit 1, evidence {log}\n", failed)
        self.assertTrue(failed.endswith("line 98\nline 99\n"))
        self.assertNotIn("line 39\n", failed)
        self.assertNotIn("line 99", passed)


if __name__ == "__main__":
    unittest.main()
