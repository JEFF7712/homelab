import ast
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.ci.scope import (
    _GATE_MODULES,
    Scope,
    classify,
    determine,
    nix_readers,
    reading_tests,
)
from scripts.ci.validate import Lane, lanes, main, matrix_inputs_changed, run_lanes

ROOT = Path(__file__).resolve().parents[1]


class ScopeTest(unittest.TestCase):
    def test_matrix_changes_are_scoped_but_mixed_infrastructure_is_not(self) -> None:
        self.assertEqual(
            classify(["services/led-matrix/ha_matrix_streamer.py", "README.md"]).mode,
            "matrix",
        )
        self.assertEqual(
            classify(["services/led-matrix/Dockerfile", "flake/flake.nix"]).mode, "full"
        )
        self.assertEqual(
            classify(
                [
                    "services/led-matrix/ha_source.py",
                    "home-assistant/www/jarvis/index.html",
                ]
            ).mode,
            "full",
        )

    def test_tests_that_read_a_changed_file_join_a_scoped_lane(self) -> None:
        """#1886 changed homelab-05 and one of its tests, and skipped the other."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "tests").mkdir()
            (root / "tests" / "test_kiosk.py").write_text(
                'HOST = ROOT / "flake" / "hosts" / "homelab-05" / "default.nix"\n'
            )
            (root / "tests" / "test_face.py").write_text(
                'FACE = REPO_ROOT / "home-assistant" / "www" / "jarvis"\n'
                'LOCK = ROOT / "registry/images.lock.json"\n'
            )
            (root / "tests" / "test_media.py").write_text('AREA = "gitops/media"\n')
            readers = reading_tests(root)
            self.assertEqual(
                readers("flake/hosts/homelab-05/default.nix"), {"tests.test_kiosk"}
            )
            # A directory three levels deep covers its files; gitops/media
            # is too broad to select a test for every manifest under it.
            self.assertEqual(
                readers("home-assistant/www/jarvis/config.json"), {"tests.test_face"}
            )
            self.assertEqual(readers("gitops/media/arr.yaml"), set())

            scope = classify(
                ["flake/hosts/homelab-05/default.nix", "tests/test_face.py"], readers
            )
            self.assertEqual(scope.checks, ("python", "nix:homelab-05"))
            self.assertEqual(
                scope.test_modules, ("tests.test_face", "tests.test_kiosk")
            )
            scope = classify(["home-assistant/www/jarvis/config.json"], readers)
            self.assertEqual(scope.checks, ("tests", "home-assistant"))
            self.assertEqual(scope.test_modules, ("tests.test_face",))
            self.assertEqual(classify(["README.md"], readers).mode, "documentation")

    def test_changes_select_the_tests_that_import_what_reads_them(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name, source in {
                "scripts/tools/base.py": 'DATA = ROOT / "gitops/site/web/data.json"\n',
                "scripts/tools/middle.py": "from .base import DATA\n",
                "tests/test_direct.py": "import scripts.tools.base\n",
                "tests/test_through.py": (
                    "from scripts.tools import (\n    middle,  # comment\n)\n"
                ),
                "tests/test_other.py": "from scripts.tools import unrelated\n",
                "tests/test_flake.py": 'NIX = shutil.which("nix")\n',
            }.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(source)
            readers = reading_tests(root)
            both = {"tests.test_direct", "tests.test_through"}
            self.assertEqual(readers("scripts/tools/base.py"), both)
            self.assertEqual(readers("gitops/site/web/data.json"), both)
            self.assertEqual(readers("scripts/tools/middle.py"), {"tests.test_through"})
            self.assertEqual(readers("tests/test_other.py"), {"tests.test_other"})
            # Tests that evaluate the flake read any Nix file unnamed.
            self.assertEqual(readers("flake/modules/a.nix"), {"tests.test_flake"})
            # A deleted or renamed test file has nothing left to run.
            scope = classify(["tests/test_gone.py", "tests/test_other.py"], readers)
            self.assertEqual(scope.test_modules, ("tests.test_other",))

    def test_files_nix_reads_get_the_checks_of_their_reader(self) -> None:
        nix = nix_readers(ROOT)
        # #3465 changed this VM definition, ran only tests and docs, and broke
        # a flake check on main.
        self.assertEqual(
            classify(["config/agent-workspaces/rupan-nixos.xml"], nix=nix).checks,
            ("nix:homelab-04", "docs"),
        )
        self.assertIn(
            "flake",
            classify(["config/agent-workspaces/workspaces.json"], nix=nix).checks,
        )
        self.assertEqual(
            classify(["scripts/opnsense_config.py"], nix=nix).checks,
            ("python", "flake", "tofu"),
        )
        self.assertEqual(classify(["README.md"], nix=nix).mode, "documentation")

    def test_scoped_hosts_build_every_flake_check_that_reads_a_host(self) -> None:
        flake = (ROOT / "flake/flake.nix").read_text()
        blocks = re.split(r"^        checks\.([\w-]+) =", flake, flags=re.MULTILINE)
        reading = {
            name
            for name, body in zip(blocks[1::2], blocks[2::2], strict=True)
            if "nixosConfigurations" in body
        }
        script = (ROOT / "scripts/checks/nix.sh").read_text()
        listed = re.search(r"host_checks=\(([^)]*)\)", script)
        assert listed is not None
        self.assertEqual(set(listed[1].split()), reading)
        hosts = re.search(r"^hosts=\(([^)]*)\)", script, re.MULTILINE)
        assert hosts is not None
        self.assertEqual(
            {f"host-secrets-{host}" for host in hosts[1].split()},
            {name for name in blocks[1::2] if name.startswith("host-secrets-")},
        )

    def test_tests_that_scan_a_directory_read_what_the_scan_matches(self) -> None:
        """#2008 added gitops namespaces and skipped the test that scans them."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "tests").mkdir()
            (root / "tests" / "test_namespaces.py").write_text(
                "import pathlib\n"
                "ROOT = pathlib.Path(__file__).resolve().parent.parent\n"
                'for path in (ROOT / "gitops").rglob("*.yaml"):\n'
                "    pass\n"
            )
            (root / "tests" / "test_hosts.py").write_text(
                "from pathlib import Path\n"
                "ROOT = Path(__file__).resolve().parents[1]\n"
                'SOURCES = ("flake/hosts", "flake/modules")\n'
                "for directory in SOURCES:\n"
                '    (ROOT / directory).glob("*.nix")\n'
            )
            (root / "tests" / "test_walk.py").write_text(
                "from pathlib import Path\n"
                "ROOT = Path(__file__).resolve().parents[1]\n"
                "def scripts(prefix):\n"
                '    return (ROOT / prefix).glob("*.py")\n'
            )
            (root / "tests" / "test_scratch.py").write_text(
                "import tempfile\nfrom pathlib import Path\n"
                "with tempfile.TemporaryDirectory() as t:\n"
                '    list(Path(t).glob("*.json"))\n'
            )
            readers = reading_tests(root)
            self.assertEqual(
                readers("gitops/karakeep/app.yaml"),
                {"tests.test_namespaces", "tests.test_walk"},
            )
            self.assertEqual(readers("gitops/karakeep/README.md"), {"tests.test_walk"})
            # glob, unlike rglob, matches one level only.
            self.assertEqual(
                readers("flake/modules/nas-data.nix"),
                {"tests.test_hosts", "tests.test_walk"},
            )
            self.assertEqual(
                readers("flake/modules/disko/main.nix"), {"tests.test_walk"}
            )
            # A directory part no literal names reads the whole tree, and a
            # scan of a temporary directory reads none of it.
            self.assertEqual(readers("README.md"), {"tests.test_walk"})
            scope = classify(["gitops/karakeep/app.yaml"], readers)
            self.assertEqual(scope.checks, ("tests", "gitops"))
            self.assertIn("tests.test_namespaces", scope.test_modules)

    def test_repository_namespace_scans_join_gitops_changes(self) -> None:
        self.assertIn(
            "tests.test_pod_security",
            reading_tests(ROOT)("gitops/karakeep/app.yaml"),
        )

    def test_only_documentation_paths_are_documentation(self) -> None:
        self.assertEqual(
            classify(["README.md", "docs/runbooks/example.md"]).mode, "documentation"
        )
        self.assertEqual(classify(["skills/example/SKILL.md"]).mode, "scoped")

    def test_narrowly_mapped_changes_are_scoped(self) -> None:
        for paths, checks, modules in (
            (["tests/test_example.py"], ("python",), ("tests.test_example",)),
            (["scripts/deploy_fleet.py"], ("python",), ()),
            # Deploy and release helpers are not part of the gate.
            (["scripts/ci/fleet_deploy_key.py"], ("python",), ()),
            (
                ["scripts/ci/nixos_deploy.py", "tests/test_nixos_deploy.py"],
                ("python",),
                ("tests.test_nixos_deploy",),
            ),
            (["opnsense_reconciler/reconciler.py"], ("python",), ()),
            (
                ["gitops/clusters/homelab-01/kustomization.yaml"],
                ("gitops",),
                (),
            ),
            (["schemas/kubernetes/example.json"], ("gitops",), ()),
            # Mounted Python under the lint and type gates also runs them.
            (
                ["gitops/observability/network-monitor/monitor.py"],
                ("python", "gitops"),
                (),
            ),
            (["gitops/media/spotify-sync/sync.py"], ("python", "gitops"), ()),
            (
                ["gitops/media/lidarr-extended/10-render-extended-conf"],
                ("python", "gitops"),
                (),
            ),
            (["gitops/media/lidarr-extended/tidal-dl-shim"], ("gitops",), ()),
            (
                ["gitops/automation/renovate-reviewer/renovate-agent.py"],
                ("python", "gitops"),
                (),
            ),
            (
                ["gitops/observability/network-monitor/deployment.yaml"],
                ("gitops",),
                (),
            ),
            (["tofu/opnsense/main.tf"], ("tofu",), ()),
            (
                ["registry/images.lock.json"],
                ("tests", "registry"),
                ("tests.test_service_release",),
            ),
            (["registry/observed-images.json"], ("registry",), ()),
            (
                ["scripts/registry/__init__.py"],
                ("python", "registry"),
                (),
            ),
            (
                ["tests/test_registry_supply.py"],
                ("python",),
                ("tests.test_registry_supply",),
            ),
            (
                ["flake/hosts/homelab-01/default.nix"],
                ("nix:homelab-01",),
                (),
            ),
            (
                ["gitops/apps/app.yaml", "tofu/cloudflare/main.tf", "README.md"],
                ("gitops", "tofu", "docs"),
                (),
            ),
            (
                ["home-assistant/automations/lights.yaml", "gitops/apps/app.yaml"],
                ("gitops", "home-assistant"),
                (),
            ),
            (["home-assistant/configuration.yaml"], ("home-assistant",), ()),
            (["scripts/home_assistant/plan.py"], ("python", "home-assistant"), ()),
            (["flake/modules/k3s.nix"], ("flake",), ()),
            (["flake/modules/bridge.py"], ("python", "flake"), ()),
            (["gitops/voice/extra.nix"], ("flake",), ()),
            (["tofu/cloudflare-access/inventory.nix"], ("flake", "tofu"), ()),
            (["config/uptime/endpoints.json"], ("docs",), ()),
            (["services/song-timeline/jobs.py"], ("docs",), ()),
            (["skills/example/critic.md"], ("docs",), ()),
        ):
            with self.subTest(paths=paths):
                scope = classify(paths)
                self.assertEqual(scope.mode, "scoped")
                self.assertEqual(scope.checks, checks)
                self.assertEqual(scope.test_modules, modules)

    def test_unknown_shared_and_mixed_changes_remain_exhaustive(self) -> None:
        for path in (
            "flake/flake.nix",
            "flake/flake.lock",
            "config/ci/operations.json",
            ".sops.yaml",
            "scripts/ci/scope.py",
            "scripts/ci/policy.py",
            "scripts/ci/applications.py",
            "scripts/ci/cache.sh",
            "scripts/ci/nested/helper.py",
            "scripts/checks/python.sh",
            "docs/research/probe.py",
            "gitops/voice/../clusters/example.yaml",
            "unknown.txt",
            "/README.md",
        ):
            with self.subTest(path=path):
                self.assertEqual(classify(["README.md", path]).mode, "full")
        self.assertEqual(classify([]).mode, "full")
        self.assertEqual(
            classify(["gitops/apps/app.yaml", "flake/flake.nix"]).mode, "full"
        )

    def test_gate_modules_include_every_scripts_ci_module_they_import(self) -> None:
        # A helper the gate imports changes the gate, so it must force full.
        ci = Path(__file__).resolve().parents[1] / "scripts/ci"
        pending = sorted(name for name in _GATE_MODULES if name != "__init__.py")
        seen: set[str] = set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            for node in ast.walk(ast.parse((ci / name).read_text())):
                if isinstance(node, ast.ImportFrom) and node.module:
                    if node.module == "scripts.ci":
                        imported = [alias.name for alias in node.names]
                    elif node.module.startswith("scripts.ci."):
                        imported = [node.module.split(".")[2]]
                    else:
                        continue
                    pending += [f"{module}.py" for module in imported]
                elif isinstance(node, ast.Import):
                    pending += [
                        alias.name.split(".")[2] + ".py"
                        for alias in node.names
                        if alias.name.startswith("scripts.ci.")
                    ]
        self.assertLessEqual(seen, _GATE_MODULES)


class CommitRangeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        (self.root / "README.md").write_text("baseline\n")
        self.git("add", "README.md")
        self.git("commit", "-qm", "baseline")
        self.base = self.git("rev-parse", "HEAD")
        (self.root / "README.md").write_text("changed\n")
        self.git("commit", "-qam", "documentation")
        self.head = self.git("rev-parse", "HEAD")
        self.env = {
            "CI_PIPELINE_SOURCE": "push",
            "CI_COMMIT_BEFORE_SHA": self.base,
            "CI_MERGE_REQUEST_DIFF_BASE_SHA": self.base,
            "CI_COMMIT_SHA": self.head,
        }

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=self.root).decode().strip()

    def test_push_and_merge_request_compare_all_changes(self) -> None:
        for source in ("push", "merge_request_event"):
            with self.subTest(source=source):
                scope = determine(self.root, dict(self.env, CI_PIPELINE_SOURCE=source))
                self.assertEqual(scope.mode, "documentation")
                self.assertEqual(scope.paths, ("README.md",))

    def test_missing_stale_invalid_and_unrelated_history_falls_back_to_full(
        self,
    ) -> None:
        for env in (
            dict(self.env, CI_COMMIT_BEFORE_SHA="a" * 40),
            dict(self.env, CI_COMMIT_BEFORE_SHA="0" * 40),
            dict(self.env, CI_COMMIT_BEFORE_SHA=""),
            dict(self.env, CI_COMMIT_SHA=self.base),
        ):
            with self.subTest(env=env):
                self.assertEqual(determine(self.root, env).mode, "full")
        self.git("checkout", "-q", "--orphan", "unrelated")
        self.git("commit", "-qam", "unrelated")
        self.assertEqual(
            determine(
                self.root, dict(self.env, CI_COMMIT_SHA=self.git("rev-parse", "HEAD"))
            ).mode,
            "full",
        )

    def test_tags_schedules_manual_and_local_runs_always_validate_fully(self) -> None:
        for source in ("schedule", "web", "api", "", "parent_pipeline", "trigger"):
            with self.subTest(source=source):
                self.assertEqual(
                    determine(
                        self.root, dict(self.env, CI_PIPELINE_SOURCE=source)
                    ).mode,
                    "full",
                )
        for extra in ({"CI_COMMIT_TAG": "release"}, {"CI_FULL_VALIDATION": "1"}):
            self.assertEqual(determine(self.root, dict(self.env, **extra)).mode, "full")

    def test_a_push_to_main_runs_the_full_gate(self) -> None:
        scope = determine(self.root, dict(self.env, CI_COMMIT_BRANCH="main"))
        self.assertEqual((scope.mode, scope.paths), ("full", ("README.md",)))
        # A pull request's branch is its target, and other branches stay scoped.
        for extra in (
            {"CI_PIPELINE_SOURCE": "pull_request", "CI_COMMIT_BRANCH": "main"},
            {"CI_COMMIT_BRANCH": "feature"},
        ):
            with self.subTest(extra=extra):
                self.assertEqual(
                    determine(self.root, dict(self.env, **extra)).mode,
                    "documentation",
                )

    def test_rename_out_of_unknown_path_and_deletion_are_not_lost(self) -> None:
        (self.root / "unknown.txt").write_text("unknown\n")
        self.git("add", "unknown.txt")
        self.git("commit", "-qm", "unknown baseline")
        base = self.git("rev-parse", "HEAD")
        self.git("mv", "unknown.txt", "docs.md")
        self.git("rm", "README.md")
        self.git("commit", "-qm", "rename and delete")
        scope = determine(
            self.root,
            dict(
                self.env,
                CI_COMMIT_BEFORE_SHA=base,
                CI_COMMIT_SHA=self.git("rev-parse", "HEAD"),
            ),
        )
        self.assertEqual(scope.mode, "full")
        self.assertIn("unknown.txt", scope.paths)
        self.assertIn("README.md", scope.paths)

    def test_paths_with_spaces_and_newlines_are_not_split(self) -> None:
        directory = self.root / "docs"
        directory.mkdir()
        filename = "docs/a file\nwith newline.md"
        (self.root / filename).write_text("documentation\n")
        self.git("add", "docs")
        self.git("commit", "-qm", "unusual path")
        scope = determine(
            self.root, dict(self.env, CI_COMMIT_SHA=self.git("rev-parse", "HEAD"))
        )
        self.assertEqual(scope.mode, "documentation")
        self.assertIn(filename, scope.paths)

    def test_woodpecker_pipeline_files_scoped_when_present(self) -> None:
        scope = determine(
            self.root,
            dict(
                self.env,
                CI_PIPELINE_EVENT="push",
                CI_PIPELINE_FILES=json.dumps(["README.md"]),
            ),
        )
        self.assertEqual(scope.mode, "documentation")
        self.assertEqual(scope.paths, ("README.md",))

    def test_woodpecker_pipeline_files_infrastructure_path_forces_full(self) -> None:
        scope = determine(
            self.root,
            dict(
                self.env,
                CI_PIPELINE_EVENT="push",
                CI_PIPELINE_FILES=json.dumps(["flake/flake.lock"]),
            ),
        )
        self.assertEqual(scope.mode, "full")

    def test_policy_branch_files_scope_a_new_branch_without_a_before_sha(
        self,
    ) -> None:
        scope = determine(
            self.root,
            dict(
                self.env,
                CI_COMMIT_BEFORE_SHA="0" * 40,
                CI_SCOPE_FILES=json.dumps(["gitops/apps/site.yaml"]),
            ),
        )
        self.assertEqual(scope.mode, "scoped")
        self.assertEqual(scope.checks, ("gitops",))

    def test_policy_branch_files_take_precedence_over_pipeline_files(self) -> None:
        scope = determine(
            self.root,
            dict(
                self.env,
                CI_PIPELINE_FILES=json.dumps(["README.md", "justfile"]),
                CI_SCOPE_FILES=json.dumps(["README.md"]),
            ),
        )
        self.assertEqual(scope.mode, "documentation")

    def test_policy_branch_files_still_force_full_for_infrastructure(self) -> None:
        scope = determine(
            self.root,
            dict(self.env, CI_SCOPE_FILES=json.dumps(["scripts/ci/scope.py"])),
        )
        self.assertEqual(scope.mode, "full")

    def test_policy_branch_files_ignored_off_push_or_on_mismatched_checkout(
        self,
    ) -> None:
        files = json.dumps(["README.md"])
        for env in (
            dict(self.env, CI_SCOPE_FILES=files, CI_PIPELINE_SOURCE="cron"),
            dict(self.env, CI_SCOPE_FILES=files, CI_COMMIT_SHA=self.base),
            dict(self.env, CI_SCOPE_FILES="{invalid", CI_COMMIT_BEFORE_SHA="0" * 40),
        ):
            with self.subTest(env=env):
                self.assertEqual(determine(self.root, env).mode, "full")

    def test_woodpecker_pipeline_files_invalid_json_falls_back_to_git(self) -> None:
        scope = determine(
            self.root,
            dict(
                self.env,
                CI_PIPELINE_EVENT="push",
                CI_PIPELINE_FILES="{invalid",
            ),
        )
        self.assertEqual(scope.mode, "documentation")
        self.assertEqual(scope.paths, ("README.md",))


class ValidationLaneTest(unittest.TestCase):
    def names(self, scope: Scope) -> list[str]:
        return [lane.name for lane in lanes(scope)]

    def test_multiple_hosts_share_one_evaluation(self) -> None:
        selected = lanes(
            Scope("scoped", "hosts", checks=("nix:homelab-01", "nix:homelab-05"))
        )
        self.assertEqual([lane.name for lane in selected], ["nix-hosts", "secrets"])
        self.assertEqual(
            selected[0].command, "bash scripts/checks/nix.sh homelab-01 homelab-05"
        )

    def test_each_scope_runs_only_its_lanes_and_always_scans_for_secrets(self) -> None:
        for scope, expected in (
            (Scope("documentation", "test"), ["docs", "secrets"]),
            (Scope("matrix", "test"), ["matrix", "docs", "secrets"]),
            (
                Scope("scoped", "test", checks=("tests", "nix:homelab-01", "gitops")),
                ["tests", "nix:homelab-01", "gitops", "secrets"],
            ),
        ):
            with self.subTest(scope=scope):
                self.assertEqual(self.names(scope), expected)

    def test_network_changes_build_topology_unless_the_flake_lane_does(self) -> None:
        for path in (
            "flake/hosts/homelab-01/default.nix",
            "opnsense_reconciler/assignments.json",
            "tofu/opnsense/homelab.auto.tfvars",
        ):
            with self.subTest(path=path):
                self.assertIn("topology", self.names(Scope("scoped", "test", (path,))))
                self.assertNotIn(
                    "topology",
                    self.names(Scope("scoped", "test", (path,), checks=("flake",))),
                )
        self.assertNotIn(
            "topology", self.names(Scope("scoped", "test", ("tofu/cloudflare/a.tf",)))
        )

    def test_named_modules_reach_the_lanes_that_run_tests(self) -> None:
        modules = ("tests.test_a", "tests.test_b")
        for check in ("python", "tests"):
            lane = lanes(Scope("scoped", "test", (), (check,), modules))[0]
            self.assertIn(
                "tests.test_a tests.test_b", lane.command + str(lane.env), check
            )
        # Without named modules the python lane runs the whole suite.
        whole = lanes(Scope("scoped", "test", (), ("python",)))[0]
        self.assertNotIn("CI_SCOPED_TEST_MODULES", whole.env)

    def test_one_failing_lane_fails_the_gate_and_every_log_prints(self) -> None:
        output = io.StringIO()
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(
                os.environ,
                {"CI_TIMING_DIR": temporary, "CI_SCOPED_TEST_MODULES": "tests.stale"},
            ),
            contextlib.redirect_stdout(output),
        ):
            code = run_lanes(
                [
                    Lane("bad", "echo broken; exit 3"),
                    Lane("good", 'echo "scope:${CI_SCOPED_TEST_MODULES:-none}"'),
                ]
            )
            self.assertEqual(run_lanes([Lane("good", "true")]), 0)
        self.assertEqual(code, 1)
        self.assertIn("scope:none", output.getvalue())
        self.assertIn("bad failed with exit 3", output.getvalue())
        self.assertIn("broken", output.getvalue())

    def test_full_scope_runs_the_whole_gate(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporary,
            contextlib.chdir(temporary),
            patch("scripts.ci.validate.determine", return_value=Scope("full", "test")),
            patch("scripts.ci.validate.run_lanes", return_value=1) as run,
        ):
            Path("services/led-matrix").mkdir(parents=True)
            self.assertEqual(main(["repository"]), 1)
            repository, matrix = run.call_args.args[0]
            self.assertEqual(matrix.name, "matrix")
            self.assertEqual(
                repository.command, "just provision-check-deps && just check"
            )
            self.assertEqual(repository.env["CI_UNIT_TESTS_EXTERNAL"], "1")

    def test_full_gate_skips_the_matrix_only_when_its_inputs_are_unchanged(
        self,
    ) -> None:
        for paths, expected in (
            ((), True),
            (("scripts/ci/policy.py",), False),
            (("scripts/ci/policy.py", "services/led-matrix/app.py"), True),
            (("flake/flake.lock",), True),
        ):
            with self.subTest(paths=paths):
                scope = Scope("full", "test", paths)
                self.assertEqual(matrix_inputs_changed(scope), expected)


class PythonGateTest(unittest.TestCase):
    def run_gate(
        self,
        external: str,
        pyright_status: int = 0,
        scoped_modules: str = "",
        jobs: str = "",
    ) -> tuple[int, list[str]]:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            checks = root / "scripts/checks"
            checks.mkdir(parents=True)
            shutil.copyfile(ROOT / "scripts/checks/python.sh", checks / "python.sh")
            binaries = root / "bin"
            binaries.mkdir()
            for name, body in (
                ("ruff", "exit 0"),
                ("pyright", 'exit "${PYRIGHT_STATUS:-0}"'),
                ("python", 'printf "%s\\n" "$@" >> "$UNIT_COMMANDS"'),
            ):
                binary = binaries / name
                binary.write_text(f"#!{shutil.which('bash')}\n{body}\n")
                binary.chmod(0o755)
            log = root / "unit-commands"
            log.touch()
            env = dict(
                os.environ,
                PATH=f"{binaries}:{os.environ['PATH']}",
                UNIT_COMMANDS=str(log),
                CI_UNIT_TESTS_EXTERNAL=external,
                CI_SCOPED_TEST_MODULES=scoped_modules,
                CI_TEST_REPORT="",
                CI_UNIT_TEST_JOBS=jobs or "1",
                PYRIGHT_STATUS=str(pyright_status),
            )
            result = subprocess.run(
                ["bash", str(checks / "python.sh")],
                env=env,
                capture_output=True,
                check=False,
            )
            return result.returncode, log.read_text().splitlines()

    def test_ci_partition_runs_only_nix_integration_tests_and_keeps_type_failures(
        self,
    ) -> None:
        for status in (0, 7):
            code, args = self.run_gate("1", status)
            self.assertEqual(code, status)
            self.assertIn("--nix-integration", args)
            self.assertNotIn("discover", args)

    def test_scoped_gate_runs_only_named_test_modules(self) -> None:
        code, args = self.run_gate(
            "1", scoped_modules="tests.test_example tests.test_other"
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            args,
            [
                "-m",
                "scripts.ci.tests",
                "--jobs",
                "1",
                "--output",
                "artifacts/ci/unit-tests.xml",
                "tests.test_example",
                "tests.test_other",
            ],
        )

    def test_local_python_gate_keeps_the_complete_unit_suite(self) -> None:
        code, args = self.run_gate("0")
        self.assertEqual(code, 0)
        self.assertEqual(args, ["-m", "unittest", "discover", "-s", "tests", "-v"])

    def test_ci_python_gate_runs_the_complete_suite_on_its_workers(self) -> None:
        code, args = self.run_gate("0", jobs="4")
        self.assertEqual(code, 0)
        self.assertEqual(
            args,
            [
                "-m",
                "scripts.ci.tests",
                "--jobs",
                "4",
                "--output",
                "artifacts/ci/unit-tests.xml",
            ],
        )
        _, args = self.run_gate("1", jobs="4")
        self.assertIn("--nix-integration", args)
