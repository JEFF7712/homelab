import ast
import base64
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from scripts.ci.contract import REPORT_BEGIN, REPORT_END, build_report
from scripts.ci.scope import _GATE_MODULES, Scope, classify, determine, reading_tests
from scripts.ci.validate import main, matrix_inputs_changed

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
            # A python lane without named modules runs the whole suite and
            # must not be narrowed to the readers.
            scope = classify(
                ["scripts/deploy_fleet.py", "registry/images.lock.json"], readers
            )
            self.assertIn("python", scope.checks)
            self.assertIn("tests.test_service_release", scope.test_modules)
            self.assertEqual(
                classify(["scripts/deploy_fleet.py"], readers).test_modules, ()
            )
            # Application and documentation scopes keep their own lanes.
            self.assertEqual(
                classify(["home-assistant/www/jarvis/config.json"], readers).mode,
                "application",
            )
            self.assertEqual(classify(["README.md"], readers).mode, "documentation")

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
            self.assertEqual(scope.checks, ("python", "gitops"))
            self.assertIn("tests.test_namespaces", scope.test_modules)

    def test_repository_namespace_scans_join_gitops_changes(self) -> None:
        self.assertIn(
            "tests.test_orchestrator_manifests",
            reading_tests(ROOT)("gitops/karakeep/app.yaml"),
        )

    def test_documentation_and_application_allowlist(self) -> None:
        for paths, expected in (
            (["README.md", "docs/runbooks/example.md"], "documentation"),
            (["gitops/voice/satellite/satellite.py"], "application"),
            (["home-assistant/www/jarvis/index.html", "README.md"], "application"),
            (
                ["gitops/voice/satellite.yaml", "docs/research/example.md"],
                "application",
            ),
        ):
            with self.subTest(paths=paths):
                self.assertEqual(classify(paths).mode, expected)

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
                ("python", "registry"),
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
                ("python", "registry"),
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
        ):
            with self.subTest(paths=paths):
                scope = classify(paths)
                self.assertEqual(scope.mode, "scoped")
                self.assertEqual(scope.checks, checks)
                self.assertEqual(scope.test_modules, modules)

    def test_unknown_shared_and_mixed_changes_remain_exhaustive(self) -> None:
        for path in (
            "flake/flake.nix",
            "flake/modules/k3s.nix",
            "scripts/ci/scope.py",
            "scripts/ci/policy.py",
            "scripts/ci/applications.py",
            "scripts/ci/cache.sh",
            "scripts/ci/nested/helper.py",
            "scripts/checks/python.sh",
            "config/agent-workspaces/workspaces.json",
            "home-assistant/configuration.yaml",
            "docs/research/probe.py",
            "gitops/voice/extra.nix",
            "gitops/voice/../clusters/example.yaml",
            "unknown.md",
            "/README.md",
        ):
            with self.subTest(path=path):
                self.assertEqual(classify(["README.md", path]).mode, "full")
        self.assertEqual(classify([]).mode, "full")
        self.assertEqual(
            classify(["gitops/apps/app.yaml", "flake/modules/k3s.nix"]).mode, "full"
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

    def test_a_push_to_main_runs_the_whole_unit_suite(self) -> None:
        scope = determine(self.root, dict(self.env, CI_COMMIT_BRANCH="main"))
        self.assertEqual(scope.mode, "scoped")
        self.assertEqual(scope.checks, ("python", "docs"))
        self.assertEqual(scope.test_modules, ())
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
                CI_PIPELINE_FILES=json.dumps(["flake/modules/k3s.nix"]),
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


class SandboxReportTest(unittest.TestCase):
    def test_successful_build_copies_sandbox_report(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            built = root / "store"
            built.mkdir()
            data = b'<testsuite tests="1"><testcase name="passed" /></testsuite>'
            (built / "tests.xml").write_bytes(data)
            result = subprocess.CompletedProcess(
                [], 0, json.dumps([{"outputs": {"out": str(built)}}])
            )
            with patch(
                "scripts.ci.contract.subprocess.run", return_value=result
            ) as run:
                output = root / "artifacts/tests.xml"
                self.assertEqual(build_report("./flake", output), 0)
            self.assertEqual(output.read_bytes(), data)
            self.assertEqual(run.call_count, 1)
            self.assertIn(
                "./flake#checks.x86_64-linux.repository-contract", run.call_args.args[0]
            )

    def test_failed_build_recovers_original_failure_report(self) -> None:
        data = b'<testsuite tests="1" failures="1"><testcase name="failed"><failure>detail</failure></testcase></testsuite>'
        log = (
            "build output\n"
            + REPORT_BEGIN
            + "\n"
            + base64.encodebytes(data).decode()
            + REPORT_END
            + "\n"
        )
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "tests.xml"
            results = [
                subprocess.CompletedProcess([], 100, ""),
                subprocess.CompletedProcess([], 0, log),
            ]
            with patch("scripts.ci.contract.subprocess.run", side_effect=results):
                self.assertEqual(build_report("./flake", output), 100)
            self.assertEqual(output.read_bytes(), data)

    def test_missing_corrupt_and_empty_reports_fail_with_infrastructure_case(
        self,
    ) -> None:
        for result in (
            subprocess.CompletedProcess([], 1, ""),
            subprocess.CompletedProcess([], 0, "not json"),
            subprocess.CompletedProcess([], 0, "[]"),
        ):
            with (
                self.subTest(result=result),
                tempfile.TemporaryDirectory() as temporary,
            ):
                output = Path(temporary) / "tests.xml"
                output.write_text("stale report")
                with patch("scripts.ci.contract.subprocess.run", return_value=result):
                    self.assertNotEqual(build_report("./flake", output), 0)
                self.assertEqual(ET.parse(output).getroot().get("errors"), "1")


class ValidationLaneTest(unittest.TestCase):
    def test_matrix_runs_service_tests_without_providers_or_fleet_build(self) -> None:
        code, commands, builds = self.invoke("repository", "matrix")
        self.assertEqual(code, 0)
        self.assertIn(["bash", "scripts/checks/led-matrix.sh"], commands)
        self.assertFalse(any("provision-check-deps" in command for command in commands))
        self.assertEqual(builds, 0)
        self.assertEqual(self.invoke("repository", "matrix", 7)[0], 7)
        for gate in ("cache", "flake"):
            self.assertEqual(self.invoke(gate, "matrix"), (0, [], 0))

    def invoke(
        self,
        gate: str,
        mode: str,
        failure: int = 0,
        checks: tuple[str, ...] = (),
        test_modules: tuple[str, ...] = (),
        paths: tuple[str, ...] = (),
    ) -> tuple[int, list[list[str]], int]:
        with tempfile.TemporaryDirectory() as temporary:
            env = dict(os.environ, CI_JOB_ID="test")
            with (
                contextlib.chdir(temporary),
                patch.dict(os.environ, env),
                patch(
                    "scripts.ci.validate.determine",
                    return_value=Scope(
                        mode,
                        "test",
                        paths=paths,
                        checks=checks,
                        test_modules=test_modules,
                    ),
                ),
                patch(
                    "scripts.ci.validate.subprocess.call", return_value=failure
                ) as call,
                patch("scripts.ci.validate.build_report", return_value=0) as build,
            ):
                code = main([gate])
            commands = [item.args[0] for item in call.call_args_list]
            return code, commands, build.call_count

    def test_documentation_runs_checks_without_tests_providers_or_fleet_builds(
        self,
    ) -> None:
        for gate in ("repository", "flake"):
            code, commands, builds = self.invoke(gate, "documentation")
            self.assertEqual(code, 0)
            self.assertEqual(
                commands,
                [
                    ["python", "-m", "scripts.checks.docs"],
                    ["python", "scripts/checks/whitespace.py"],
                ],
            )
            self.assertEqual(builds, 0)
        self.assertEqual(self.invoke("cache", "documentation"), (0, [], 0))
        self.assertEqual(self.invoke("repository", "documentation", 3)[0], 3)

    def test_scoped_runs_only_mapped_checks_without_full_gate(self) -> None:
        code, commands, builds = self.invoke(
            "repository",
            "scoped",
            checks=("python", "registry", "nix:homelab-01", "gitops", "tofu"),
            test_modules=("tests.test_example",),
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            commands,
            [
                ["bash", "scripts/checks/python.sh"],
                ["bash", "scripts/checks/registry.sh"],
                ["bash", "scripts/checks/nix.sh", "homelab-01"],
                ["bash", "scripts/checks/gitops.sh"],
                ["just", "provision-check-deps"],
                ["bash", "scripts/checks/tofu.sh"],
            ],
        )
        self.assertEqual(builds, 0)
        for gate in ("flake", "cache"):
            self.assertEqual(
                self.invoke(gate, "scoped", checks=("gitops",)), (0, [], 0)
            )
        self.assertEqual(
            self.invoke("repository", "scoped", 3, checks=("gitops",))[0], 3
        )

    def test_scoped_network_changes_build_topology(self) -> None:
        for path in (
            "flake/hosts/homelab-01/default.nix",
            "opnsense_reconciler/assignments.json",
            "tofu/opnsense/homelab.auto.tfvars",
        ):
            with self.subTest(path=path):
                code, commands, _ = self.invoke("repository", "scoped", paths=(path,))
                self.assertEqual(code, 0)
                self.assertEqual(commands, [["just", "topology"]])
        self.assertEqual(self.invoke("repository", "scoped", 7, paths=(path,))[0], 7)

    def test_unrelated_scoped_changes_do_not_build_topology(self) -> None:
        for path in ("tofu/cloudflare/main.tf", "scripts/home_assistant/check.py"):
            self.assertEqual(
                self.invoke("repository", "scoped", paths=(path,)), (0, [], 0)
            )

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

    def test_application_runs_the_unit_suite_in_the_repository_lane(self) -> None:
        """No flake lane runs for an application change; deferring the suite to
        it ran no unit tests, and 0ecf9c30 and 067a9dc2 merged broken."""
        environments = {}

        def call(command, env=None, **kwargs):
            environments[" ".join(command)] = env or {}
            return 0

        for mode in ("application", "full"):
            with (
                tempfile.TemporaryDirectory() as temporary,
                contextlib.chdir(temporary),
                patch.dict(os.environ, {"CI_JOB_ID": "test"}),
                patch(
                    "scripts.ci.validate.determine", return_value=Scope(mode, "test")
                ),
                patch("scripts.ci.validate.subprocess.call", side_effect=call),
                patch("scripts.ci.validate.build_report", return_value=0),
            ):
                self.assertEqual(main(["repository"]), 0)
            with self.subTest(mode=mode):
                check = environments["just check"]
                if mode == "application":
                    self.assertEqual(check.get("SKIP_FLAKE_CHECK"), "1")
                    self.assertNotIn("CI_UNIT_TESTS_EXTERNAL", check)
                    self.assertEqual(check.get("CI_UNIT_TEST_JOBS"), "4")
                else:
                    self.assertEqual(check.get("CI_UNIT_TESTS_EXTERNAL"), "1")

    def test_scoped_python_lane_runs_the_suite_in_parallel(self) -> None:
        environments = {}

        def call(command, env=None, **kwargs):
            environments[" ".join(command)] = env or {}
            return 0

        for modules in ((), ("tests.test_example",)):
            with (
                tempfile.TemporaryDirectory() as temporary,
                contextlib.chdir(temporary),
                # A scope inherited from an enclosing scoped lane, as when
                # this suite itself runs in CI, must not leak into the lane.
                patch.dict(
                    os.environ,
                    {"CI_JOB_ID": "test", "CI_SCOPED_TEST_MODULES": "tests.stale"},
                ),
                patch(
                    "scripts.ci.validate.determine",
                    return_value=Scope(
                        "scoped", "test", checks=("python",), test_modules=modules
                    ),
                ),
                patch("scripts.ci.validate.subprocess.call", side_effect=call),
            ):
                self.assertEqual(main(["repository"]), 0)
            with self.subTest(modules=modules):
                lane = environments["bash scripts/checks/python.sh"]
                self.assertEqual(lane.get("CI_UNIT_TEST_JOBS"), "4")
                self.assertEqual(
                    lane.get("CI_SCOPED_TEST_MODULES"), " ".join(modules) or None
                )

    def test_application_keeps_sandbox_tests_and_repository_validation(self) -> None:
        self.assertEqual(self.invoke("flake", "application"), (0, [], 1))
        code, commands, _ = self.invoke("repository", "application")
        self.assertEqual(code, 0)
        self.assertEqual(
            commands, [["just", "provision-check-deps"], ["just", "check"]]
        )
        self.assertEqual(self.invoke("cache", "application"), (0, [], 0))

    def test_full_lane_builds_contract_and_validates_the_entire_flake(self) -> None:
        self.assertEqual(
            self.invoke("flake", "full"),
            (0, [["nix", "flake", "check", "./flake", "--no-write-lock-file"]], 1),
        )
        self.assertEqual(
            self.invoke("cache", "full"),
            (0, [["bash", "scripts/ci/cache.sh", "./flake"]], 0),
        )

    def test_fleet_preflight_always_requires_full_flake_and_builds_even_for_docs(
        self,
    ) -> None:
        self.assertEqual(
            self.invoke("fleet", "documentation"),
            (
                0,
                [
                    ["nix", "flake", "check", "./flake", "--no-write-lock-file"],
                    ["bash", "scripts/ci/cache.sh", "./flake"],
                ],
                0,
            ),
        )
        code, commands, _ = self.invoke("fleet", "application", 2)
        self.assertEqual(code, 2)
        self.assertEqual(len(commands), 1)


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
                CI_UNIT_TEST_JOBS=jobs,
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
            ["-m", "unittest", "tests.test_example", "tests.test_other", "-v"],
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
        # Named modules stay a direct run; partitioning stays with its lane.
        _, args = self.run_gate("0", scoped_modules="tests.test_example", jobs="4")
        self.assertEqual(args, ["-m", "unittest", "tests.test_example", "-v"])
        _, args = self.run_gate("1", jobs="4")
        self.assertIn("--nix-integration", args)
