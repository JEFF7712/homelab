from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import os
import shutil
import sqlite3
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from email.message import Message
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.ci import build_users, notify
from scripts.ci.authority import select
from scripts.ci.deployment_risk import host_operation
from scripts.ci.operation import SupersededSource, current_source, pack, unpack
from scripts.ci.operation import main as operation_main
from scripts.ci.platform_backup import snapshot_database
from scripts.ci.policy import (
    DEPLOY_AUTHORS,
    MAIN_PIPELINE_PAGES,
    SCHEDULES,
    STRANDED_SCHEDULE_SECONDS,
    VALIDATION,
    VALIDATION_COMMAND,
    SourceMirror,
    StaleMainPush,
    configuration,
    defers_to_branch_push,
    find_reusable_validation,
    grant_approved,
    held_schedule_targets,
    main_pipelines,
    resolve_configuration,
    schedule_state,
    schedule_stuck,
    scheduled_target_allowed,
    verify_request,
)
from scripts.ci.prepare_platform import certificate, clone_environment
from scripts.ci.state import Store, handler
from scripts.ci.woodpecker_settings import cron_changes

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40


class CloneIdentityPreparationTest(unittest.TestCase):
    def test_clone_environment_uses_the_read_only_identity(self) -> None:
        environment = dict(
            line.split("=", 1)
            for line in clone_environment("repository-read-token").decode().splitlines()
        )
        self.assertEqual(
            environment["HOMELAB_FORGEJO_CLONE_USERNAME"], "homelab-ci-source"
        )
        self.assertEqual(
            environment["HOMELAB_FORGEJO_CLONE_TOKEN"], "repository-read-token"
        )

    def test_missing_or_injected_clone_credentials_fail_closed(self) -> None:
        for token in ["", "\nOTHER=value", "token\rOTHER=value", "token value"]:
            with self.subTest(token=token), self.assertRaises(ValueError):
                clone_environment(token)


class CurrentSourceTest(unittest.TestCase):
    def test_forgejo_tip_uses_read_only_api_identity(self) -> None:
        environment = {
            "CI_COMMIT_SHA": SHA,
            "FORGEJO_SOURCE_READ_TOKEN": "read-only-fixture",
        }
        response = io.BytesIO(json.dumps({"commit": {"id": SHA}}).encode())
        with (
            patch(
                "scripts.ci.operation.subprocess.check_output", return_value=SHA
            ) as git,
            patch(
                "scripts.ci.operation.urllib.request.urlopen", return_value=response
            ) as request,
        ):
            current_source(environment)
        self.assertEqual(git.call_count, 1)
        self.assertEqual(
            request.call_args.args[0].get_header("Authorization"),
            "token read-only-fixture",
        )

    def test_forgejo_tip_change_rejects_operation(self) -> None:
        environment = {
            "CI_COMMIT_SHA": SHA,
            "FORGEJO_SOURCE_READ_TOKEN": "read-only-fixture",
        }
        response = io.BytesIO(json.dumps({"commit": {"id": "b" * 40}}).encode())
        with (
            patch("scripts.ci.operation.subprocess.check_output", return_value=SHA),
            patch("scripts.ci.operation.urllib.request.urlopen", return_value=response),
            self.assertRaisesRegex(ValueError, "current main"),
        ):
            current_source(environment)

    def test_runner_preserves_only_disjoint_ancestor_sources(self) -> None:
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        environment = {"CI_COMMIT_SHA": SHA, "FORGEJO_SOURCE_READ_TOKEN": "fixture"}
        for path, allowed in [
            ("services/led-matrix/app.py", True),
            ("flake/modules/kiosk.nix", False),
            ("unknown", False),
        ]:
            with (
                self.subTest(path=path),
                patch(
                    "scripts.ci.operation._fetch",
                    return_value=json.dumps({"commit": {"id": "b" * 40}}).encode(),
                ),
                patch(
                    "scripts.ci.operation.subprocess.check_output",
                    side_effect=[SHA, (path + "\0").encode()],
                ),
                patch("scripts.ci.operation.subprocess.run") as git,
            ):
                if allowed:
                    current_source(environment, "deploy-fleet", catalog)
                else:
                    with self.assertRaises(SupersededSource):
                        current_source(environment, "deploy-fleet", catalog)
                self.assertEqual(git.call_count, 2)
                self.assertIn("--is-ancestor", git.call_args.args[0])

    @unittest.skipUnless(shutil.which("git"), "git is required")
    def test_moved_main_is_judged_in_a_ci_shaped_clone(self) -> None:
        """A depth-1, tree-filtered clone reaches the private origin only with
        the read identity; ancestry and diff must carry it to fetch trees."""
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def git(*args: str, cwd: Path = root, **kwargs: Any) -> str:
                return subprocess.run(
                    ["git", *args],
                    cwd=cwd,
                    check=True,
                    capture_output=True,
                    text=True,
                    **kwargs,
                ).stdout.strip()

            source = root / "source"
            source.mkdir()
            git("init", "-q", "-b", "main", cwd=source)
            git("config", "user.email", "ci@example.invalid", cwd=source)
            git("config", "user.name", "ci", cwd=source)
            (source / "services/led-matrix").mkdir(parents=True)
            (source / "services/led-matrix/app.py").write_text("one\n")
            (source / "flake/modules").mkdir(parents=True)
            (source / "flake/modules/kiosk.nix").write_text("{ }\n")
            git("add", ".", cwd=source)
            git("commit", "-q", "-m", "validated", cwd=source)
            validated = git("rev-parse", "HEAD", cwd=source)
            (source / "services/led-matrix/app.py").write_text("two\n")
            git("commit", "-q", "-am", "unrelated main change", cwd=source)
            moved = git("rev-parse", "HEAD", cwd=source)

            server = root / "server.git"
            git("clone", "-q", "--bare", str(source), str(server))
            git("config", "uploadpack.allowFilter", "true", cwd=server)
            git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=server)
            private = "https://forge.invalid/homelab.git"
            identity = {
                **os.environ,
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"url.{server.as_uri()}.insteadOf",
                "GIT_CONFIG_VALUE_0": private,
            }
            clone = root / "clone"
            clone.mkdir()
            git("init", "-q", "-b", "main", cwd=clone)
            git("remote", "add", "origin", private, cwd=clone)
            git(
                "fetch",
                "-q",
                "--no-tags",
                "--depth=1",
                "--filter=tree:0",
                "origin",
                f"+{validated}:",
                cwd=clone,
                env=identity,
            )
            git("reset", "-q", "--hard", validated, cwd=clone, env=identity)

            environment = {"CI_COMMIT_SHA": validated, "FORGEJO_SOURCE_READ_TOKEN": "x"}
            tip = json.dumps({"commit": {"id": moved}}).encode()
            cwd = os.getcwd()
            os.chdir(clone)
            try:
                with (
                    patch("scripts.ci.operation._fetch", return_value=tip),
                    patch(
                        "scripts.ci.operation._source_git_env", return_value=identity
                    ),
                ):
                    current_source(environment, "deploy-fleet", catalog)
                    with self.assertRaises(SupersededSource):
                        current_source(environment, "matrix-publish", catalog)
            finally:
                os.chdir(cwd)

    def test_forgejo_gateway_errors_are_retried(self) -> None:
        environment = {
            "CI_COMMIT_SHA": SHA,
            "FORGEJO_SOURCE_READ_TOKEN": "read-only-fixture",
        }
        gateway = urllib.error.HTTPError("url", 502, "Bad Gateway", Message(), None)
        response = io.BytesIO(json.dumps({"commit": {"id": SHA}}).encode())
        with (
            patch("scripts.ci.operation.subprocess.check_output", return_value=SHA),
            patch(
                "scripts.ci.operation.urllib.request.urlopen",
                side_effect=[gateway, urllib.error.URLError("refused"), response],
            ) as request,
            patch("scripts.ci.operation.time.sleep") as sleep,
        ):
            current_source(environment)
        self.assertEqual(request.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_forgejo_client_errors_are_not_retried(self) -> None:
        environment = {
            "CI_COMMIT_SHA": SHA,
            "FORGEJO_SOURCE_READ_TOKEN": "read-only-fixture",
        }
        denied = urllib.error.HTTPError("url", 401, "Unauthorized", Message(), None)
        with (
            patch("scripts.ci.operation.subprocess.check_output", return_value=SHA),
            patch(
                "scripts.ci.operation.urllib.request.urlopen", side_effect=denied
            ) as request,
            patch("scripts.ci.operation.time.sleep"),
            self.assertRaises(urllib.error.HTTPError),
        ):
            current_source(environment)
        self.assertEqual(request.call_count, 1)


class SupersededOperationTest(unittest.TestCase):
    def superseded_main(self, event: str) -> None:
        with (
            patch.dict(os.environ, {"CI_PIPELINE_EVENT": event, "CI_COMMIT_SHA": SHA}),
            patch("sys.argv", ["operation", "opnsense-plan"]),
            patch(
                "scripts.ci.operation.run",
                side_effect=SupersededSource(
                    "Operation source must be the current main commit"
                ),
            ),
        ):
            operation_main()

    def test_automatic_work_for_an_older_main_skips_instead_of_failing(self) -> None:
        for event in ["push", "cron"]:
            with self.subTest(event=event):
                self.superseded_main(event)

    def test_operator_deployment_for_an_older_main_still_fails(self) -> None:
        with self.assertRaisesRegex(ValueError, "current main"):
            self.superseded_main("deployment")


class PolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        self.request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "event": "push",
                "ref": "refs/heads/main",
                "commit": SHA,
                "author": "rupan",
                "parent": 1,
            },
        }
        self.parent = {
            "number": 1,
            "event": "push",
            "ref": "refs/heads/main",
            "status": "success",
            "commit": SHA,
            "finished": int(time.time()),
            "workflows": [{"name": VALIDATION, "state": "success"}],
        }

    def test_repository_yaml_cannot_select_host_or_privileged_execution(self) -> None:
        self.request["configuration"] = [
            {
                "name": "attack",
                "data": "labels: {tier: deploy}\nsteps: [{privileged: true}]",
            }
        ]
        for event in ["push", "pull_request", "tag", "manual", "cron"]:
            self.request["pipeline"]["event"] = event
            workflow = yaml.safe_load(
                configuration(self.request, self.catalog)["configs"][0]["data"]
            )
            self.assertEqual(workflow["labels"], {"tier": "sandbox", "type": "docker"})
            self.assertEqual(
                workflow["steps"][0]["environment"]["CI_LINT_EXTERNAL"], "1"
            )
            self.assertEqual(
                workflow["steps"][0]["environment"]["TF_PLUGIN_CACHE_DIR"],
                "/tmp/tofu-plugin-cache",
            )
            self.assertTrue(VALIDATION_COMMAND.startswith("nix develop ./flake#ci "))
            self.assertEqual(
                workflow["steps"][0]["commands"],
                [build_users.setup_command(), VALIDATION_COMMAND],
            )
            self.assertNotIn("from_secret", json.dumps(workflow))

    def deployment(self) -> dict:
        self.request["pipeline"].update(event="deployment", deploy_to="opnsense-apply")
        return configuration(self.request, self.catalog, self.parent, SHA)

    def test_pr_lifecycle_does_not_replace_mandatory_source_validation(self) -> None:
        for event in ["pull_request_closed", "pull_request_metadata"]:
            self.request["pipeline"]["event"] = event
            result = configuration(self.request, self.catalog, current=SHA)
            self.assertEqual(
                [item["name"] for item in result["configs"]], ["pr-lifecycle.yaml"]
            )
            workflow = yaml.safe_load(result["configs"][0]["data"])
            self.assertEqual(workflow["labels"], {"tier": "sandbox", "type": "docker"})
            self.assertNotEqual(workflow["steps"][0]["name"], VALIDATION)
            self.assertNotIn("from_secret", json.dumps(workflow))

    def test_only_current_main_push_gets_automatic_secret_workflows(self) -> None:
        result = configuration(self.request, self.catalog, current=SHA)
        self.assertEqual(
            [item["name"] for item in result["configs"]],
            [
                VALIDATION + ".yaml",
                "opnsense-plan.yaml",
                "cloudflare-plan.yaml",
                "cloudflare-access-plan.yaml",
                "registry-lock-import.yaml",
            ],
        )
        for item in result["configs"][1:]:
            workflow = yaml.safe_load(item["data"])
            self.assertEqual(workflow["depends_on"], [VALIDATION])
            self.assertEqual(workflow["concurrency"]["limit"], 1)
        for event in ["pull_request", "tag", "manual"]:
            self.request["pipeline"]["event"] = event
            self.assertEqual(
                len(configuration(self.request, self.catalog, current=SHA)["configs"]),
                1,
            )
        self.request["pipeline"].update(event="push", from_fork=True)
        self.assertEqual(
            len(configuration(self.request, self.catalog, current=SHA)["configs"]), 1
        )

    def test_job_nix_builds_as_users_the_host_does_not_own(self) -> None:
        # The image's nixbld UIDs equal the host's, and a host nix-daemon
        # SIGKILLs every process of a build UID around its own builds; root
        # builders can create /homeless-shelter and fail every later build.
        result = configuration(self.request, self.catalog, current=SHA)
        result["configs"] += self.deployment()["configs"]
        for item in result["configs"]:
            for step in yaml.safe_load(item["data"])["steps"]:
                nix_config = step.get("environment", {}).get("NIX_CONFIG")
                if nix_config is None:
                    continue
                settings = {
                    key.strip(): value.strip()
                    for key, _, value in (
                        line.partition("=") for line in nix_config.splitlines()
                    )
                }
                with self.subTest(workflow=item["name"], step=step["name"]):
                    self.assertEqual(settings["sandbox"], "false")
                    # niks3 is the only local cache; Attic is retired.
                    self.assertEqual(
                        settings["extra-substituters"],
                        "http://10.0.30.20:8090?priority=30",
                    )
                    self.assertEqual(settings["build-users-group"], build_users.GROUP)
                    self.assertEqual(step["commands"][0], build_users.setup_command())

    def test_nixos_publish_is_manual_and_forgejo_sourced(self) -> None:
        operation = self.catalog["nixos-publish"]
        self.assertFalse(operation["automatic"])
        self.assertTrue(operation["mutation"])
        self.assertEqual(operation["group"], "nix-cache")
        self.assertEqual(
            operation["environment"]["NIKS3_TOKEN"],
            {"from_secret": "niks3_token"},
        )
        self.assertNotIn("ATTIC_TOKEN", operation["environment"])
        self.assertEqual(
            operation["environment"]["FORGEJO_SOURCE_READ_TOKEN"],
            {"from_secret": "forgejo_source_read_token"},
        )
        self.assertTrue(
            all("nixos_publish.sh" in command for command in operation["commands"])
        )
        script = (ROOT / "scripts/ci/nixos_publish.sh").read_text()
        for marker in [
            "branches/main",
            "rev-parse HEAD",
            "does not match resolved tip",
            'cache.sh "$work/nixos-config" "$target_set"',
        ]:
            self.assertIn(marker, script)

    def test_acl_ssh_authority_is_exclusive_to_approved_opnsense_deployment(
        self,
    ) -> None:
        apply = self.catalog["opnsense-apply"]
        self.assertTrue(apply["mutation"])
        self.assertFalse(apply["automatic"])
        self.assertIn("OPNSENSE_ACL_SSH_KEY", apply["file_secrets"])
        for name, operation in self.catalog.items():
            if name != "opnsense-apply":
                self.assertNotIn("OPNSENSE_ACL_SSH_KEY", operation["environment"])
        result = self.deployment()
        workflow = next(
            yaml.safe_load(item["data"])
            for item in result["configs"]
            if item["name"] == "opnsense-apply.yaml"
        )
        self.assertEqual(workflow["labels"]["tier"], "deploy")
        self.assertEqual(
            workflow["steps"][0]["environment"]["OPNSENSE_ACL_SSH_KEY"],
            {"from_secret": "opnsense_acl_ssh_key"},
        )
        commands = apply["commands"]
        plan = next(
            i for i, command in enumerate(commands) if "agent_acl plan " in command
        )
        converge = next(
            i for i, command in enumerate(commands) if "agent_acl apply " in command
        )
        check = next(
            i for i, command in enumerate(commands) if "agent_acl check " in command
        )
        self.assertLess(plan, converge)
        self.assertLess(converge, check)
        self.assertLess(
            plan, commands.index("tofu -chdir=tofu/opnsense apply desired.tfplan")
        )

    def test_push_lock_import_requires_lock_change_or_unknown_diff(self) -> None:
        names = [
            item["name"]
            for item in configuration(
                self.request, self.catalog, current=SHA, changed_files=("docs/x.md",)
            )["configs"]
        ]
        self.assertNotIn("registry-lock-import.yaml", names)
        for changed in [
            ("registry/images.lock.json",),
            ("registry/images.inventory.json",),
            None,
        ]:
            names = [
                item["name"]
                for item in configuration(
                    self.request, self.catalog, current=SHA, changed_files=changed
                )["configs"]
            ]
            self.assertIn("registry-lock-import.yaml", names)

    def test_maintenance_cron_imports_the_committed_lock(self) -> None:
        self.request["pipeline"].update(event="cron", cron="maintenance")
        result = configuration(self.request, self.catalog, current=SHA)
        item = next(
            item
            for item in result["configs"]
            if item["name"] == "registry-lock-import.yaml"
        )
        workflow = yaml.safe_load(item["data"])
        self.assertEqual(workflow["depends_on"], [VALIDATION])
        self.assertEqual(workflow["labels"], {"tier": "deploy", "type": "docker"})

    def nightly_workflows(self, **kwargs) -> dict[str, dict]:
        self.request["pipeline"].update(event="cron", cron="nightly")
        result = configuration(self.request, self.catalog, current=SHA, **kwargs)
        return {
            item["name"].removesuffix(".yaml"): yaml.safe_load(item["data"])
            for item in result["configs"]
        }

    def test_scheduled_fleet_deployment_previews_itself(self) -> None:
        # deploy-fleet previews every activation before its first switch, so
        # the nightly run no longer waits for a separate dry run.
        workflows = self.nightly_workflows()
        self.assertEqual(workflows["deploy-fleet"]["depends_on"], [VALIDATION])
        self.assertNotIn("deploy-fleet-dry-run", workflows)
        self.assertEqual(self.catalog["deploy-fleet"]["prerequisite"], "")
        self.assertEqual(self.catalog["deploy-ci-host"]["prerequisite"], "")

    def test_schedules_name_catalog_operations_agents_may_run(self) -> None:
        for name, targets in SCHEDULES.items():
            for target in targets:
                with self.subTest(schedule=name, target=target):
                    self.assertIn(target, self.catalog)
                    self.assertTrue(scheduled_target_allowed(self.catalog[target]))

    def test_an_operator_only_scheduled_mutation_fails_instead_of_running(
        self,
    ) -> None:
        catalog = copy.deepcopy(self.catalog)
        catalog["deploy-fleet"]["agent"] = False
        self.request["pipeline"].update(event="cron", cron="nightly")
        result = configuration(self.request, catalog, current=SHA)
        workflows = {
            item["name"].removesuffix(".yaml"): yaml.safe_load(item["data"])
            for item in result["configs"]
        }
        self.assertNotIn("deploy-fleet", workflows)
        step = workflows["deploy-fleet-operator-only"]["steps"][0]
        self.assertEqual(step["commands"][-1], "exit 1")
        self.assertIn("nixos-deploy", workflows)

    def test_held_scheduled_deployment_reports_and_the_rest_runs(self) -> None:
        workflows = self.nightly_workflows(
            held_targets={"deploy-fleet": ["flake/modules/approvals.nix"]}
        )
        self.assertNotIn("deploy-fleet", workflows)
        held = workflows["deploy-fleet-held"]
        self.assertEqual(held["labels"]["tier"], "sandbox")
        self.assertIn("flake/modules/approvals.nix", held["steps"][0]["commands"][0])
        self.assertIn("nixos-deploy", workflows)

    def test_scheduled_host_deployments_get_the_agent_authority_check(self) -> None:
        # A cron run skips the agent deployment check; without this, the
        # nightly deploy-fleet would activate changes awaiting the operator.
        class Mirror:
            def __init__(self, changes, grant="g"):
                self.changes, self.grant, self.calls = changes, grant, []

            def authority_changes(self, commit, netrc, baseline, paths, host):
                self.calls.append((commit, paths, host))
                return self.changes, self.grant

        request = {"pipeline": {"event": "cron", "cron": "nightly", "commit": SHA}}
        mirror = Mirror(["flake/modules/approvals.nix"])
        held = held_schedule_targets(
            request, self.catalog, mirror, {}, lambda grant: False
        )
        self.assertEqual(held, {"deploy-fleet": ["flake/modules/approvals.nix"]})
        # Only host deployments are checked, not the dry runs or the laptop.
        self.assertEqual([call[2] for call in mirror.calls], [True])
        self.assertEqual(
            held_schedule_targets(
                request, self.catalog, mirror, {}, lambda grant: True
            ),
            {},
        )
        self.assertEqual(
            held_schedule_targets(
                request, self.catalog, Mirror([]), {}, lambda g: False
            ),
            {},
        )
        self.assertIn(
            "deploy-fleet",
            held_schedule_targets(request, self.catalog, None, None, lambda g: False),
        )
        self.assertEqual(
            held_schedule_targets(
                {"pipeline": {"event": "cron", "cron": "promote", "commit": SHA}},
                self.catalog,
                mirror,
                {},
                lambda grant: False,
            ),
            {},
        )

    def test_fleet_schedules_cover_the_reboot_window_through_daylight_saving(
        self,
    ) -> None:
        crons = json.loads((ROOT / "config/ci/woodpecker-crons.json").read_text())
        self.assertEqual(SCHEDULES["fleet-reboot"], ("fleet-reboot",))
        self.assertEqual(SCHEDULES["fleet-lock"], ("fleet-lock-update",))
        # 02:20, 03:20 and 04:20 CST; 03:20, 04:20 and 05:20 CDT: two runs land
        # in the 03:00-04:30 start window either way, clear of :00 backups.
        self.assertEqual(crons["fleet-reboot"]["schedule"], "20 8,9,10 * * *")
        # The lock PR has hours to merge before the 08:17 UTC delivery.
        self.assertEqual(crons["fleet-lock"]["schedule"], "23 5 * * *")

    def test_schedules_split_fast_maintenance_from_nightly_work(self) -> None:
        for name, targets in SCHEDULES.items():
            self.request["pipeline"].update(event="cron", cron=name)
            result = configuration(self.request, self.catalog, current=SHA)
            names = [item["name"].removesuffix(".yaml") for item in result["configs"]]
            self.assertEqual(sorted(names), sorted([VALIDATION, *targets]))
            for item in result["configs"][1:]:
                workflow = yaml.safe_load(item["data"])
                operation = self.catalog[item["name"].removesuffix(".yaml")]
                expected = (
                    "resource-" + operation["group"]
                    if operation["mutation"]
                    else "scheduled-read-only"
                )
                self.assertEqual(workflow["concurrency"]["group"], expected)
        self.assertNotIn("deploy-fleet-dry-run", SCHEDULES["maintenance"])
        # The whole-lock read-back takes minutes; every 30 minutes it used a
        # sixth of the runners' registry time.
        self.assertNotIn("registry-drift-check", SCHEDULES["maintenance"])
        self.assertIn("registry-drift-check", SCHEDULES["nightly"])
        self.assertIn("registry-promote-first-party", SCHEDULES["promote"])
        # Each promotion leaves the committed live snapshot behind the lock,
        # so enforcing drift would block every later scheduled promotion.
        self.assertIn(
            "--allow-observed-drift",
            "\n".join(self.catalog["registry-promote-first-party"]["commands"]),
        )
        self.assertIn("cache-publish", SCHEDULES["maintenance"])
        # The VIP probe must cross OPNsense often and alert on its own: a
        # nightly-only proof missed a six-hour FRR route dropout.
        self.assertIn("vip-dataplane-watch", SCHEDULES["maintenance"])
        watch = self.catalog["vip-dataplane-watch"]
        self.assertEqual(watch["needs"], [])
        self.assertFalse(watch["mutation"])
        self.assertEqual(
            watch["environment"]["NTFY_TOKEN"], {"from_secret": "ntfy_token"}
        )
        self.assertIn("scripts.ci.notify vip-dataplane", watch["commands"][0])
        # A cordon the CI host's self-deployment strands is released within
        # one maintenance interval. Its own group keeps it from queueing
        # behind a running deployment (the fleet lease already excludes
        # one), and it gets the scheduled host-deployment authority check.
        self.assertIn("fleet-cordon-heal", SCHEDULES["maintenance"])
        heal = self.catalog["fleet-cordon-heal"]
        self.assertTrue(heal["mutation"])
        self.assertNotEqual(heal["group"], self.catalog["deploy-fleet"]["group"])
        self.assertEqual(heal["commands"][-1], "just deploy-fleet --heal-cordons")
        self.assertTrue(host_operation(heal))
        self.request["pipeline"].update(event="cron", cron="unknown")
        self.assertEqual(
            len(configuration(self.request, self.catalog, current=SHA)["configs"]), 1
        )

    def test_scheduled_operations_start_after_their_needs(self) -> None:
        for name, targets in SCHEDULES.items():
            self.request["pipeline"].update(event="cron", cron=name)
            result = configuration(self.request, self.catalog, current=SHA)
            for item in result["configs"][1:]:
                target = item["name"].removesuffix(".yaml")
                needs = self.catalog[target]["needs"]
                # A prerequisite the same schedule runs goes first, so the
                # nightly deploy-fleet follows its own dry run.
                prerequisite = self.catalog[target]["prerequisite"]
                ordered = [prerequisite] if prerequisite in targets else []
                with self.subTest(schedule=name, operation=target):
                    self.assertTrue(set(needs) <= set(targets))
                    if target != "webhook-watchdog":
                        self.assertEqual(
                            yaml.safe_load(item["data"])["depends_on"],
                            [VALIDATION, *needs, *ordered],
                        )
        self.assertIn("opnsense-plan", self.catalog["opnsense-dataplane"]["needs"])

    def test_operations_serialize_per_resource(self) -> None:
        result = configuration(self.request, self.catalog, current=SHA)
        groups = {
            item["name"]: yaml.safe_load(item["data"])["concurrency"]["group"]
            for item in result["configs"][1:]
        }
        self.assertEqual(
            groups["opnsense-plan.yaml"], "resource-opnsense-control-plane"
        )
        self.assertEqual(groups["cloudflare-plan.yaml"], "resource-cloudflare-tunnel")
        self.assertEqual(
            groups["registry-lock-import.yaml"], "resource-registry-content"
        )

    def test_cron_reuses_main_validation_and_reports_overlap(self) -> None:
        self.request["pipeline"].update(event="cron", cron="promote")
        reused = configuration(
            self.request, self.catalog, current=SHA, main_validation="validated"
        )
        names = [item["name"] for item in reused["configs"]]
        self.assertNotIn(VALIDATION + ".yaml", names)
        for item in reused["configs"]:
            self.assertNotIn("depends_on", yaml.safe_load(item["data"]))
        overlap = configuration(
            self.request, self.catalog, current=SHA, schedule_overlap=True
        )
        self.assertEqual(
            [item["name"] for item in overlap["configs"]], ["schedule-overlap.yaml"]
        )
        step = yaml.safe_load(overlap["configs"][0]["data"])["steps"][0]
        # A skipped overlap passes: the run still going does the work.
        self.assertNotIn("exit 1", step["commands"])
        stuck = configuration(
            self.request,
            self.catalog,
            current=SHA,
            schedule_overlap=True,
            schedule_stuck=True,
        )
        step = yaml.safe_load(stuck["configs"][0]["data"])["steps"][0]
        self.assertEqual(step["commands"][-1], "exit 1")

    def test_only_an_hour_old_overlapping_run_is_stuck(self) -> None:
        request = {"pipeline": {"cron": "promote", "number": 9, "event": "cron"}}
        now = 100_000

        def run(age: int, **fields: Any) -> dict[str, Any]:
            item = {
                "event": "cron",
                "sender": "promote",
                "status": "running",
                "number": 8,
                "created": now - age,
            }
            return item | fields

        self.assertFalse(schedule_stuck(request, [run(1200)], now))
        self.assertTrue(schedule_stuck(request, [run(3600)], now))
        for other in (
            run(4000, sender="maintenance"),
            run(4000, status="success"),
            run(4000, number=9),
            run(STRANDED_SCHEDULE_SECONDS + 1),
        ):
            self.assertFalse(schedule_stuck(request, [other], now), other)

    def test_schedules_read_main_pipelines_past_a_branch_burst(self) -> None:
        """fleet-reboot ran 74 minutes late on 2026-12-22: 52 Renovate pipelines
        hid main's validated push from the 50 newest of every branch."""
        urls: list[str] = []

        def get(url: str) -> list[dict]:
            urls.append(url)
            page = int(url.rpartition("&page=")[2])
            return [
                {"number": page * 100 + index} for index in range(50 if page < 3 else 7)
            ]

        now = 1_798_000_000
        pipelines = main_pipelines(get, now)
        self.assertEqual(len(pipelines), 107)
        self.assertEqual(len(urls), 3)
        for url in urls:
            self.assertIn("branch=main", url)
            self.assertIn("event=push,manual,cron", url)
            self.assertIn("after=2026-12-22T04:26:40Z", url)
        endless = main_pipelines(lambda url: [{}] * 50, now)
        self.assertEqual(len(endless), 50 * MAIN_PIPELINE_PAGES)

    def test_schedule_state_reads_sender_and_validation(self) -> None:
        request = {
            "pipeline": {"cron": "promote", "commit": SHA, "number": 9, "event": "cron"}
        }
        pipelines = [
            {
                "number": 8,
                "event": "cron",
                "sender": "promote",
                "status": "running",
                "commit": SHA,
                "branch": "main",
                "created": 990,
            },
            {
                "number": 7,
                "event": "cron",
                "sender": "maintenance",
                "status": "running",
                "commit": SHA,
                "branch": "main",
                "created": 980,
            },
            {
                "number": 6,
                "event": "push",
                "sender": "rupan",
                "status": "success",
                "commit": SHA,
                "branch": "main",
                "created": 970,
            },
        ]
        details = {
            8: {"workflows": [{"name": VALIDATION, "state": "running"}]},
            7: {"workflows": [{"name": VALIDATION, "state": "failure"}]},
            6: {"workflows": [{"name": VALIDATION, "state": "success"}]},
        }
        self.assertEqual(
            schedule_state(request, pipelines, details.__getitem__, 1000),
            (True, "validated"),
        )
        idle = [dict(item, status="success") for item in pipelines]
        idle[2]["created"] = 1000 - 90000
        # Pipeline 7's validation failed 20 seconds ago; once that is older
        # than the retry interval nothing current remains.
        self.assertEqual(
            schedule_state(request, idle, details.__getitem__, 1000),
            (False, "failed"),
        )
        idle[1]["created"] = 1000 - 3700
        self.assertEqual(
            schedule_state(request, idle, details.__getitem__, 1000), (False, "none")
        )
        running = {6: {"workflows": [{"name": VALIDATION, "state": "running"}]}}
        self.assertEqual(
            schedule_state(
                request,
                [dict(pipelines[2], status="running")],
                running.__getitem__,
                1000,
            )[1],
            "validating",
        )

    def test_a_stranded_schedule_run_does_not_block_its_successors(self) -> None:
        request = {
            "pipeline": {"cron": "promote", "commit": SHA, "number": 9, "event": "cron"}
        }
        now = 100000
        run = {
            "number": 8,
            "event": "cron",
            "sender": "promote",
            "status": "running",
            "commit": SHA,
            "branch": "main",
        }
        details = {8: {"workflows": []}}
        for age, overlap in (
            (STRANDED_SCHEDULE_SECONDS, True),
            (STRANDED_SCHEDULE_SECONDS + 1, False),
        ):
            with self.subTest(age=age):
                self.assertEqual(
                    schedule_state(
                        request,
                        [dict(run, created=now - age)],
                        details.__getitem__,
                        now,
                    )[0],
                    overlap,
                )

    def test_schedules_wait_for_main_validation_in_flight(self) -> None:
        self.request["pipeline"].update(event="cron", cron="maintenance")
        result = configuration(
            self.request, self.catalog, current=SHA, main_validation="validating"
        )
        self.assertEqual(
            [item["name"] for item in result["configs"]],
            ["webhook-watchdog.yaml", "cache-publish.yaml"],
        )
        for item in result["configs"]:
            self.assertNotIn("depends_on", yaml.safe_load(item["data"]))
        self.request["pipeline"].update(cron="promote")
        result = configuration(
            self.request, self.catalog, current=SHA, main_validation="validating"
        )
        self.assertEqual(
            [item["name"] for item in result["configs"]],
            ["awaiting-main-validation.yaml"],
        )

    def test_schedules_skip_a_recently_failed_main_commit(self) -> None:
        """Every promote run revalidated a red main: ten sandbox minutes in fifteen."""
        self.request["pipeline"].update(event="cron", cron="promote")
        result = configuration(
            self.request, self.catalog, current=SHA, main_validation="failed"
        )
        self.assertEqual(
            [item["name"] for item in result["configs"]],
            ["main-validation-failed.yaml"],
        )
        step = yaml.safe_load(result["configs"][0]["data"])["steps"][0]
        self.assertNotIn("exit 1", step["commands"])
        # The cache stays warm and the watchdog keeps reporting while red.
        self.request["pipeline"].update(cron="maintenance")
        result = configuration(
            self.request, self.catalog, current=SHA, main_validation="failed"
        )
        self.assertEqual(
            [item["name"] for item in result["configs"]],
            ["webhook-watchdog.yaml", "cache-publish.yaml"],
        )
        # A schedule that validates for itself still gates cache-publish.
        result = configuration(self.request, self.catalog, current=SHA)
        configs = {
            item["name"]: yaml.safe_load(item["data"]) for item in result["configs"]
        }
        self.assertIn(VALIDATION + ".yaml", configs)
        self.assertEqual(configs["cache-publish.yaml"]["depends_on"], [VALIDATION])

    def test_schedule_state_retries_a_failed_commit_hourly(self) -> None:
        request = {
            "pipeline": {"cron": "promote", "commit": SHA, "number": 9, "event": "cron"}
        }
        failed = {
            "number": 6,
            "event": "push",
            "sender": "rupan",
            "status": "failure",
            "commit": SHA,
            "branch": "main",
            "created": 4000,
            "finished": 4600,
        }
        details = {6: {"workflows": [{"name": VALIDATION, "state": "failure"}]}}
        state = lambda now, pipelines=[failed]: schedule_state(  # noqa: E731
            request, pipelines, details.__getitem__, now
        )[1]
        self.assertEqual(state(4600 + 3600), "failed")
        self.assertEqual(state(4600 + 3601), "none")
        # A validation still running for the commit outranks the failure.
        running = dict(failed, number=7, status="running", finished=0)
        details[7] = {"workflows": [{"name": VALIDATION, "state": "running"}]}
        self.assertEqual(state(4700, [failed, running]), "validating")
        self.assertEqual(state(4700, [running, failed]), "validating")

    def test_same_repository_prs_defer_to_the_branch_push(self) -> None:
        pull = {
            "state": "open",
            "base": {"ref": "main"},
            "head": {"sha": SHA, "repo": {"full_name": "JEFF7712/homelab"}},
        }
        pipeline = {"commit": SHA, "from_fork": False}
        self.assertTrue(defers_to_branch_push(pipeline, pull))
        for change in (
            {"from_fork": True},
            {"commit": "b" * 40},
        ):
            self.assertFalse(defers_to_branch_push(dict(pipeline, **change), pull))
        fork = copy.deepcopy(pull)
        fork["head"]["repo"]["full_name"] = "someone/homelab"
        self.assertFalse(defers_to_branch_push(pipeline, fork))
        closed = dict(pull, state="closed")
        self.assertFalse(defers_to_branch_push(pipeline, closed))

    def test_scheduled_crons_match_policy(self) -> None:
        crons = json.loads((ROOT / "config/ci/woodpecker-crons.json").read_text())
        self.assertEqual(set(crons), set(SCHEDULES))
        settings = json.loads(
            (ROOT / "config/ci/woodpecker-repository.json").read_text()
        )
        # Woodpecker cancels across schedules on the same branch, so overlap
        # is detected per schedule by the policy instead.
        self.assertNotIn("cron", settings["cancel_previous_pipeline_events"])

    def test_cron_reconciliation_creates_enabled_and_removes_unowned(self) -> None:
        desired = {"nightly": {"schedule": "17 8 * * *", "branch": "main"}}
        live = [
            {
                "id": 1,
                "name": "maintenance",
                "schedule": "*/30 * * * *",
                "branch": "main",
                "enabled": True,
            },
        ]
        changes = cron_changes(desired, live)
        self.assertEqual(changes[0][0:2], ("create", "nightly"))
        self.assertIs(changes[0][2]["enabled"], True)
        self.assertEqual(changes[1], ("delete", "maintenance", {"id": 1}))
        disabled = [dict(live[0], name="nightly", schedule="17 8 * * *", enabled=False)]
        self.assertEqual(cron_changes(desired, disabled)[0][0], "update")
        enabled = [dict(disabled[0], enabled=True)]
        self.assertEqual(cron_changes(desired, enabled), [])

    def test_deployment_requires_fresh_current_main_and_operator(self) -> None:
        result = self.deployment()
        workflow = yaml.safe_load(result["configs"][0]["data"])
        self.assertEqual(workflow["labels"], {"tier": "deploy", "type": "docker"})
        self.assertEqual(
            workflow["concurrency"]["group"],
            "resource-" + self.catalog["opnsense-apply"]["group"],
        )
        for field, value in [
            ("ref", "refs/heads/feature"),
            ("author", "attacker"),
            ("from_fork", True),
            ("deploy_to", "arbitrary-command"),
            ("variables", {"NIX_CONFIG": "sandbox = false"}),
        ]:
            saved = copy.deepcopy(self.request)
            self.request["pipeline"][field] = value
            with self.assertRaises(ValueError):
                configuration(self.request, self.catalog, self.parent, SHA)
            self.request = saved

    def test_machine_user_runs_routine_operations_with_unchanged_authority(
        self,
    ) -> None:
        self.assertEqual(DEPLOY_AUTHORS, {"rupan", "JEFF7712", "homelab-agent"})
        self.request["pipeline"].update(author="homelab-agent", event="deployment")
        for operation in [
            "opnsense-apply",
            "deploy-fleet",
            "cloudflare-apply",
            "deploy-ci-host",
            "matrix-publish",
        ]:
            with self.subTest(operation=operation):
                self.request["pipeline"]["deploy_to"] = operation
                self.assertTrue(
                    configuration(
                        self.request,
                        self.catalog,
                        self.parent,
                        SHA,
                        authority_changes=[],
                    )["configs"]
                )
                with self.assertRaisesRegex(
                    ValueError, "authorization or storage source changed"
                ):
                    configuration(
                        self.request,
                        self.catalog,
                        self.parent,
                        SHA,
                        authority_changes=["scripts/ci/policy.py"],
                    )
                with self.assertRaisesRegex(ValueError, "cannot verify"):
                    configuration(self.request, self.catalog, self.parent, SHA)
        self.request["pipeline"].update(author="JEFF7712", deploy_to="deploy-fleet")
        self.assertTrue(
            configuration(
                self.request,
                self.catalog,
                self.parent,
                SHA,
                authority_changes=["scripts/ci/policy.py"],
            )["configs"]
        )

    def test_authority_provisioning_requires_an_operator(self) -> None:
        self.request["pipeline"].update(
            author="homelab-agent",
            event="deployment",
            deploy_to="provision-darkbit-publisher",
        )
        with self.assertRaisesRegex(ValueError, "authority or is destructive"):
            configuration(
                self.request, self.catalog, self.parent, SHA, authority_changes=[]
            )

    def test_compatible_ancestor_keeps_its_exact_validation_parent(self) -> None:
        self.request["pipeline"].update(
            author="homelab-agent", event="deployment", deploy_to="deploy-fleet"
        )
        self.assertTrue(
            configuration(
                self.request,
                self.catalog,
                self.parent,
                "b" * 40,
                source_compatible=True,
                authority_changes=[],
            )["configs"]
        )
        self.parent["commit"] = "b" * 40
        with self.assertRaisesRegex(ValueError, "Successful validation"):
            configuration(
                self.request,
                self.catalog,
                self.parent,
                "b" * 40,
                source_compatible=True,
                authority_changes=[],
            )

    def test_failed_unrelated_main_operation_does_not_block_validated_deployment(
        self,
    ) -> None:
        self.parent["status"] = "failure"
        self.assertTrue(self.deployment()["configs"])
        self.parent["workflows"] = [{"name": VALIDATION, "state": "failure"}]
        with self.assertRaises(ValueError):
            self.deployment()

    def test_home_assistant_deploy_checkpoints_the_baseline_last(self) -> None:
        # Apply leaves already-converged resources out of the baseline.
        command = self.catalog["deploy-home-assistant"]["commands"][-1].split()
        self.assertIn("verify", command)
        self.assertIn("--checkpoint", command)

    def test_home_assistant_drift_check_alerts_and_keeps_its_exit_status(self) -> None:
        operation = self.catalog["home-assistant-drift-nightly"]
        self.assertFalse(operation["mutation"])
        self.assertNotIn("--checkpoint", " ".join(operation["commands"]))
        for name, operations in SCHEDULES.items():
            self.assertEqual(
                operations.count("home-assistant-drift-nightly"), int(name == "nightly")
            )
        for verify_exit, notify_exit in [(0, 0), (1, 0), (1, 5), (3, 0)]:
            with (
                self.subTest(verify=verify_exit, notify=notify_exit),
                tempfile.TemporaryDirectory() as tmp,
            ):
                stub = Path(tmp) / "python"
                stub.write_text(
                    '#!/bin/sh\necho "$2" >> calls\n'
                    'case "$2" in scripts.ci.notify) exit "$NOTIFY_EXIT";; esac\n'
                    'exit "$VERIFY_EXIT"\n'
                )
                stub.chmod(0o755)
                result = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c"]
                    + ["\n".join(operation["commands"][-2:])],
                    cwd=tmp,
                    env={
                        "PATH": f"{tmp}:{os.environ['PATH']}",
                        "VERIFY_EXIT": str(verify_exit),
                        "NOTIFY_EXIT": str(notify_exit),
                    },
                    check=False,
                )
                self.assertEqual(result.returncode, verify_exit)
                calls = (Path(tmp) / "calls").read_text().split()
                self.assertEqual("scripts.ci.notify" in calls, verify_exit != 0)

    def test_home_assistant_drift_notice_names_resources_or_the_failure(self) -> None:
        title, message = notify.summarise_home_assistant(
            {"status": "drift_detected", "mismatches": ["device/collection"]}
        )
        self.assertEqual(title, "Home Assistant drift: 1 resource(s)")
        self.assertIn("device/collection", message)
        title, message = notify.summarise_home_assistant(
            {"status": "unavailable", "error": "timed out"}
        )
        self.assertEqual(title, "Home Assistant check failed")
        self.assertIn("timed out", message)

    def test_home_assistant_dry_run_passes_pending_changes_but_not_conflicts(
        self,
    ) -> None:
        command = self.catalog["deploy-home-assistant-dry-run"]["commands"][-1]
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "python"
            stub.write_text('#!/bin/sh\nexit "$DIFF_EXIT"\n')
            stub.chmod(0o755)
            for diff_exit, passes in [(0, True), (1, True), (2, False), (3, False)]:
                with self.subTest(diff_exit=diff_exit):
                    result = subprocess.run(
                        ["bash", "-euo", "pipefail", "-c", command],
                        env={
                            "PATH": f"{tmp}:{os.environ['PATH']}",
                            "DIFF_EXIT": str(diff_exit),
                        },
                        check=False,
                    )
                    self.assertEqual(result.returncode == 0, passes)

    def test_agent_operations_are_exactly_the_automatic_ship_mutations(self) -> None:
        routes = json.loads((ROOT / "config/ci/ship-routes.json").read_text())
        automatic = {
            operation
            for route in routes["routes"]
            if route["auto"]
            for operation in route["operations"]
            if self.catalog[operation]["mutation"]
        }
        marked = {name for name, spec in self.catalog.items() if spec.get("agent")}
        self.assertTrue(automatic <= marked)

    def test_old_or_incomplete_validation_cannot_authorize_deployment(self) -> None:
        for field, value in [
            ("status", "error"),
            ("commit", "b" * 40),
            ("finished", 1),
            ("workflows", [{"name": "old-offline-checks", "state": "success"}]),
            ("event", "pull_request"),
        ]:
            parent = self.parent.copy()
            self.parent[field] = value
            with self.assertRaises(ValueError):
                self.deployment()
            self.parent = parent
        self.request["pipeline"].update(event="deployment", deploy_to="opnsense-apply")
        with self.assertRaises(ValueError):
            configuration(self.request, self.catalog, self.parent, "b" * 40)

    def test_pr_deduplication_reuses_passed_push_validation(self) -> None:
        pr_request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "id": 441,
                "number": 441,
                "event": "pull_request",
                "ref": "refs/pull/89/head",
                "commit": SHA,
                "author": "rupan",
                "from_fork": False,
            },
        }
        pr_info = {
            "state": "open",
            "base": {"ref": "main", "sha": "b" * 40},
            "head": {"ref": "feature", "sha": SHA},
            "merge_base": "b" * 40,
        }
        pipelines = [
            {
                "id": 440,
                "number": 440,
                "event": "push",
                "ref": "refs/heads/feature",
                "commit": SHA,
                "status": "success",
                "finished": 1000,
                "created": 900,
                "from_fork": False,
            }
        ]
        reusable = find_reusable_validation(
            pr_request,
            self.catalog,
            now=1050,
            pipelines=pipelines,
            pr_getter=lambda _: pr_info,
        )
        self.assertIsNotNone(reusable)
        self.assertEqual(reusable["id"], 440)

        result = configuration(pr_request, self.catalog, reusable=reusable)
        self.assertEqual(len(result["configs"]), 1)
        self.assertEqual(result["configs"][0]["name"], "pr-validation-reused.yaml")
        workflow = yaml.safe_load(result["configs"][0]["data"])
        self.assertEqual(workflow["steps"][0]["name"], "pr-validation-reused")
        self.assertIn("440", workflow["steps"][0]["commands"][0])
        self.assertNotEqual(workflow["steps"][0]["name"], VALIDATION)

    def test_pr_deduplication_reuses_active_push_validation(self) -> None:
        pr_request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "id": 441,
                "number": 441,
                "event": "pull_request",
                "ref": "refs/pull/89/head",
                "commit": SHA,
                "author": "rupan",
                "from_fork": False,
            },
        }
        pr_info = {
            "state": "open",
            "base": {"ref": "main"},
            "head": {"sha": SHA},
        }
        for status in ("pending", "running"):
            pipelines = [
                {
                    "id": 440,
                    "number": 440,
                    "event": "push",
                    "commit": SHA,
                    "status": status,
                    "created": 1000,
                    "from_fork": False,
                }
            ]
            reusable = find_reusable_validation(
                pr_request,
                self.catalog,
                now=1050,
                pipelines=pipelines,
                pr_getter=lambda _: pr_info,
            )
            self.assertIsNotNone(reusable)
            self.assertEqual(reusable["id"], 440)

    def test_pr_deduplication_invalidation_guards(self) -> None:
        base_pr_request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "id": 441,
                "number": 441,
                "event": "pull_request",
                "ref": "refs/pull/89/head",
                "commit": SHA,
                "author": "rupan",
                "from_fork": False,
            },
        }
        base_pr_info = {
            "state": "open",
            "base": {"ref": "main"},
            "head": {"sha": SHA},
        }
        base_pipeline = {
            "id": 440,
            "number": 440,
            "event": "push",
            "commit": SHA,
            "status": "success",
            "finished": 1000,
            "created": 900,
            "from_fork": False,
        }

        # Fork PR
        fork_request = copy.deepcopy(base_pr_request)
        fork_request["pipeline"]["from_fork"] = True
        self.assertIsNone(
            find_reusable_validation(
                fork_request,
                self.catalog,
                now=1050,
                pipelines=[base_pipeline],
                pr_getter=lambda _: base_pr_info,
            )
        )

        # Base branch changed (targeting non-main)
        non_main_pr = copy.deepcopy(base_pr_info)
        non_main_pr["base"]["ref"] = "develop"
        self.assertIsNone(
            find_reusable_validation(
                base_pr_request,
                self.catalog,
                now=1050,
                pipelines=[base_pipeline],
                pr_getter=lambda _: non_main_pr,
            )
        )

        # Force push / commit mismatch in PR
        out_of_sync_pr = copy.deepcopy(base_pr_info)
        out_of_sync_pr["head"]["sha"] = "c" * 40
        self.assertIsNone(
            find_reusable_validation(
                base_pr_request,
                self.catalog,
                now=1050,
                pipelines=[base_pipeline],
                pr_getter=lambda _: out_of_sync_pr,
            )
        )

        # PR closed
        closed_pr = copy.deepcopy(base_pr_info)
        closed_pr["state"] = "closed"
        self.assertIsNone(
            find_reusable_validation(
                base_pr_request,
                self.catalog,
                now=1050,
                pipelines=[base_pipeline],
                pr_getter=lambda _: closed_pr,
            )
        )

        # Expired validation (> 86400s)
        expired_pipeline = copy.deepcopy(base_pipeline)
        expired_pipeline["finished"] = 1000
        self.assertIsNone(
            find_reusable_validation(
                base_pr_request,
                self.catalog,
                now=1000 + 86401,
                pipelines=[expired_pipeline],
                pr_getter=lambda _: base_pr_info,
            )
        )

        # Failed validation
        failed_pipeline = copy.deepcopy(base_pipeline)
        failed_pipeline["status"] = "failure"
        self.assertIsNone(
            find_reusable_validation(
                base_pr_request,
                self.catalog,
                now=1050,
                pipelines=[failed_pipeline],
                pr_getter=lambda _: base_pr_info,
            )
        )

        # Self match (pipeline 441 matches candidate 441)
        self_pipeline = copy.deepcopy(base_pipeline)
        self_pipeline["id"] = 441
        self.assertIsNone(
            find_reusable_validation(
                base_pr_request,
                self.catalog,
                now=1050,
                pipelines=[self_pipeline],
                pr_getter=lambda _: base_pr_info,
            )
        )

        # Pipeline created before policy start time
        old_policy_pipeline = copy.deepcopy(base_pipeline)
        old_policy_pipeline["created"] = 800
        self.assertIsNone(
            find_reusable_validation(
                base_pr_request,
                self.catalog,
                now=1050,
                pipelines=[old_policy_pipeline],
                pr_getter=lambda _: base_pr_info,
                policy_start_time=850,
            )
        )

    def test_pr_injects_merge_base_and_main_uses_scoped_validation(self) -> None:
        pr_request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "id": 441,
                "event": "pull_request",
                "ref": "refs/pull/89/head",
                "commit": SHA,
                "author": "rupan",
            },
        }
        result = configuration(pr_request, self.catalog, merge_base="b" * 40)
        workflow = yaml.safe_load(result["configs"][0]["data"])
        self.assertEqual(workflow["steps"][0]["environment"]["CI_MERGE_BASE"], "b" * 40)

        main_request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "id": 442,
                "event": "push",
                "ref": "refs/heads/main",
                "commit": SHA,
                "author": "rupan",
            },
        }
        result_main = configuration(main_request, self.catalog, current=SHA)
        workflow_main = yaml.safe_load(result_main["configs"][0]["data"])
        self.assertNotIn("CI_FULL_VALIDATION", workflow_main["steps"][0]["environment"])

    def test_branch_push_carries_branch_files_and_main_does_not(self) -> None:
        def request(ref: str) -> dict[str, Any]:
            return {
                "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
                "pipeline": {
                    "id": 443,
                    "event": "push",
                    "ref": ref,
                    "commit": SHA,
                    "author": "homelab-agent",
                },
            }

        def environment(result: dict[str, Any]) -> dict[str, str]:
            for config in result["configs"]:
                workflow = yaml.safe_load(config["data"])
                for step in workflow["steps"]:
                    if step["name"] == VALIDATION:
                        return step["environment"]
            raise AssertionError("no validation step")

        files = ("gitops/a.yaml", "docs/b.md")
        branch = environment(
            configuration(
                request("refs/heads/feat/x"), self.catalog, branch_files=files
            )
        )
        self.assertEqual(json.loads(branch["CI_SCOPE_FILES"]), list(files))
        for result in (
            configuration(request("refs/heads/feat/x"), self.catalog),
            configuration(
                request("refs/heads/feat/x"),
                self.catalog,
                branch_files=tuple(f"docs/{n}.md" for n in range(1001)),
            ),
            configuration(
                request("refs/heads/main"),
                self.catalog,
                current=SHA,
                branch_files=files,
            ),
        ):
            self.assertNotIn("CI_SCOPE_FILES", environment(result))

    def test_push_for_a_superseded_main_commit_is_rejected(self) -> None:
        def request(event: str) -> dict[str, Any]:
            return {
                "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
                "pipeline": {
                    "id": 445,
                    "event": event,
                    "ref": "refs/heads/main",
                    "branch": "main",
                    "commit": SHA,
                    "author": "homelab-agent",
                    "sender": "nightly",
                },
            }

        with self.assertRaises(StaleMainPush):
            configuration(request("push"), self.catalog, current="b" * 40)
        self.assertTrue(
            configuration(request("push"), self.catalog, current=SHA)["configs"]
        )
        self.assertTrue(
            configuration(request("cron"), self.catalog, current="b" * 40)["configs"]
        )

    def test_ci_nix_bounds_unreachable_substituter_stalls(self) -> None:
        request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "id": 446,
                "event": "push",
                "ref": "refs/heads/feat/x",
                "commit": SHA,
                "author": "homelab-agent",
            },
        }
        workflow = yaml.safe_load(
            configuration(request, self.catalog)["configs"][0]["data"]
        )
        settings = {
            key.strip(): value.strip()
            for key, _, value in (
                line.partition("=")
                for line in workflow["steps"][0]["environment"][
                    "NIX_CONFIG"
                ].splitlines()
            )
        }
        # A dead resolver costs connect-timeout * download-attempts per nix
        # invocation before the local cache takes over; Nix defaults to 75s.
        self.assertLessEqual(
            int(settings["connect-timeout"]) * int(settings["download-attempts"]), 15
        )

    def test_validation_writes_no_bytecode_into_the_flake_source(self) -> None:
        request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "id": 447,
                "event": "push",
                "ref": "refs/heads/feat/x",
                "commit": SHA,
                "author": "homelab-agent",
            },
        }
        workflow = yaml.safe_load(
            configuration(request, self.catalog)["configs"][0]["data"]
        )
        self.assertEqual(
            workflow["steps"][0]["environment"]["PYTHONDONTWRITEBYTECODE"], "1"
        )

    def test_cve_audit_scans_then_audits_without_mutating(self) -> None:
        operation = self.catalog["registry-cve-audit"]
        commands = "\n".join(operation["commands"])
        self.assertIn("scripts.registry scan", commands)
        self.assertIn("scripts.registry audit-cves", commands)
        self.assertLess(
            commands.index("scripts.registry scan"),
            commands.index("scripts.registry audit-cves"),
        )
        self.assertFalse(operation["mutation"])
        self.assertIn("REGISTRY_NODE_PASSWORD_FILE", operation["file_secrets"])
        self.assertIn("registry-cve-audit", SCHEDULES["weekly"])

    def test_lock_import_verifies_each_record_once(self) -> None:
        # copy already verifies every record it reuses or copies; a second
        # serial verify pass doubled the main pipeline's lock-import time.
        commands = "\n".join(self.catalog["registry-lock-import"]["commands"])
        self.assertIn("scripts.registry copy", commands)
        self.assertNotIn("scripts.registry verify", commands)

    def test_catalog_commands_parse_and_predecessors_exist(self) -> None:
        import subprocess

        for operation in self.catalog.values():
            subprocess.run(
                ["bash", "-n"],
                input="\n".join(operation["commands"]),
                text=True,
                check=True,
            )
            for predecessor in operation["needs"]:
                self.assertIn(predecessor, self.catalog)
        for name in ["opnsense-apply", "cloudflare-apply"]:
            self.assertIn(
                self.catalog[name]["prerequisite"], self.catalog[name]["needs"]
            )
            self.assertNotIn("plan -out", "\n".join(self.catalog[name]["commands"]))

    def test_nix_agent_promotion_is_scoped_and_auto_merges_after_required_ci(
        self,
    ) -> None:
        operation = self.catalog["registry-promote-nix-agent"]
        self.assertTrue(operation["mutation"])
        self.assertEqual(
            operation["environment"]["FORGEJO_SOURCE_READ_TOKEN"],
            {"from_secret": "forgejo_source_read_token"},
        )
        self.assertEqual(operation["environment"]["TF_HTTP_USERNAME"], "deploy")
        self.assertEqual(
            operation["environment"]["TF_HTTP_PASSWORD"],
            {"from_secret": "state_deploy_password"},
        )
        self.assertEqual(
            operation["environment"]["STATE_CA_FILE"],
            {"from_secret": "state_ca_file"},
        )
        self.assertIn("STATE_CA_FILE", operation["file_secrets"])
        self.assertEqual(
            operation["environment"]["CI_AUTO_MERGE_PROMOTION"], "nix-agent-site"
        )
        command = "\n".join(operation["commands"])
        self.assertIn("--only apps/nix-agent-site", command)
        self.assertIn("--allow-observed-drift", command)
        self.assertIn("just check-registry", command)

        self.request["pipeline"].update(
            event="cron",
            ref="refs/heads/main",
            cron="promote",
            from_fork=False,
        )
        result = configuration(self.request, self.catalog, current=SHA)
        workflows = {item["name"] for item in result["configs"]}
        self.assertIn("registry-promote-nix-agent.yaml", workflows)
        self.assertIn("registry-promote-first-party.yaml", workflows)

    def test_signatures_bind_body_target_and_freshness(self) -> None:
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        body = json.dumps(self.request).encode()
        digest = (
            "sha-256=:" + base64.b64encode(hashlib.sha256(body).digest()).decode() + ":"
        )
        parameters = '("@request-target" "content-digest");created=1000;alg="ed25519"'
        signed = f'"@request-target": /config\n"content-digest": {digest}\n"@signature-params": {parameters}'
        signature = base64.b64encode(private.sign(signed.encode())).decode()
        headers = {
            "Signature-Input": "woodpecker-ci-extensions=" + parameters,
            "Content-Digest": digest,
            "Signature": f"woodpecker-ci-extensions=:{signature}:",
        }
        verify_request(headers, body, public, 1000)
        for altered, now in [(body + b" ", 1000), (body, 1100)]:
            with self.assertRaises(ValueError):
                verify_request(headers, altered, public, now)


class SourceMirrorTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.origin = self.root / "origin"
        self.origin.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.commit("README.md", "baseline")
        self.git("checkout", "-q", "-b", "feature")
        self.commit("gitops/site.yaml", "feature")
        self.git("checkout", "-q", "main")
        self.commit("justfile", "main moves on")
        self.git("checkout", "-q", "feature")
        self.mirror = SourceMirror(self.root / "mirror.git", remote=str(self.origin))

    def git(self, *args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=self.origin, text=True
        ).strip()

    def commit(self, name: str, message: str) -> None:
        path = self.origin / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(message + "\n")
        self.git("add", name)
        self.git("commit", "-qm", message)

    def test_new_branch_reports_only_its_own_changes(self) -> None:
        changes = self.mirror.branch_changes(self.git("rev-parse", "HEAD"), {})
        self.assertEqual(changes, ("gitops/site.yaml",))

    def test_branch_updated_from_main_excludes_main_changes(self) -> None:
        self.git("merge", "-q", "--no-edit", "main")
        changes = self.mirror.branch_changes(self.git("rev-parse", "HEAD"), {})
        self.assertEqual(changes, ("gitops/site.yaml",))

    def test_unreachable_or_invalid_commit_yields_none(self) -> None:
        self.assertIsNone(self.mirror.branch_changes("f" * 40, {}))
        self.assertIsNone(self.mirror.branch_changes("not-a-sha", {}))

    def test_policy_scopes_branch_pushes_through_the_mirror(self) -> None:
        commit = self.git("rev-parse", "HEAD")
        request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "id": 444,
                "event": "push",
                "ref": "refs/heads/feature",
                "commit": commit,
                "author": "homelab-agent",
            },
            "netrc": {"login": "reader", "password": "token"},
        }
        result = resolve_configuration(request, {}, (), (), self.mirror)
        steps = [
            step
            for config in result["configs"]
            for step in yaml.safe_load(config["data"])["steps"]
            if step["name"] == VALIDATION
        ]
        self.assertEqual(
            json.loads(steps[0]["environment"]["CI_SCOPE_FILES"]),
            ["gitops/site.yaml"],
        )


class GrantPolicyTest(unittest.TestCase):
    DIGEST = "d" * 64

    def resolve(self, granted: bool) -> dict:
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        request = {
            "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
            "pipeline": {
                "number": 7,
                "event": "deployment",
                "deploy_to": "deploy-ci-host",
                "ref": "refs/heads/main",
                "commit": SHA,
                "author": "homelab-agent",
            },
            "netrc": {"login": "reader", "password": "token"},
        }
        parent = {
            "number": 7,
            "event": "push",
            "ref": "refs/heads/main",
            "status": "success",
            "commit": SHA,
            "finished": int(time.time()),
            "workflows": [{"name": VALIDATION, "state": "success"}],
        }
        mirror = unittest.mock.Mock()
        mirror.authority_changes.return_value = (["scripts/ci/policy.py"], self.DIGEST)
        asked: list[str] = []

        def lookup(digest: str) -> bool:
            asked.append(digest)
            return granted

        def fake_api(url: str, token: str) -> dict:
            del token
            return {"commit": {"id": SHA}} if "branches/main" in url else parent

        with (
            unittest.mock.patch("scripts.ci.policy.api", side_effect=fake_api),
            unittest.mock.patch.dict(os.environ, {"POLICY_API_TOKEN": "t"}),
        ):
            result = resolve_configuration(
                request, catalog, (), (), mirror, {}, grant_lookup=lookup
            )
        self.assertEqual(asked, [self.DIGEST])
        return result

    def test_granted_protected_changes_deploy_as_the_agent(self) -> None:
        self.assertTrue(self.resolve(True)["configs"])

    def test_ungranted_changes_name_their_grant_digest(self) -> None:
        with self.assertRaisesRegex(
            ValueError, rf"grant {self.DIGEST}\): scripts/ci/policy.py"
        ):
            self.resolve(False)

    def test_unreachable_approvals_service_is_no_grant(self) -> None:
        with unittest.mock.patch(
            "scripts.ci.policy.GRANTS_URL", "http://127.0.0.1:9/api/grants"
        ):
            self.assertFalse(grant_approved(self.DIGEST))


class StateTest(unittest.TestCase):
    def test_switch_states_require_encryption_and_use_independent_locks(self) -> None:
        envelope = json.dumps(
            {
                "serial": 1,
                "lineage": "switch",
                "encrypted_data": "ciphertext",
                "encryption_version": "v0",
            }
        ).encode()
        for name in ("switches-upstairs", "switches-downstairs"):
            self.assertEqual(
                self.store.request("GET", name, False, "plan", "plan", b"", "")[0], 404
            )
            self.assertEqual(
                self.store.request(
                    "LOCK", name, True, "deploy", "deploy", self.lock, ""
                )[0],
                200,
            )
            self.assertEqual(
                self.store.request(
                    "POST", name, False, "plan", "plan", envelope, "lock-1"
                )[0],
                403,
            )
            self.assertEqual(
                self.store.request(
                    "POST", name, False, "deploy", "deploy", self.original, "lock-1"
                )[0],
                400,
            )
            self.assertEqual(
                self.store.request(
                    "POST", name, False, "deploy", "deploy", envelope, "lock-1"
                )[0],
                200,
            )
            self.assertEqual(
                self.store.request("GET", name, False, "plan", "plan", b"", "")[1],
                envelope,
            )
        self.assertEqual(self.request("GET"), (200, self.original))

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = Store(Path(self.temporary.name) / "state.sqlite")
        self.original = json.dumps(
            {"serial": 3, "lineage": "preserved", "resources": []}
        ).encode()
        self.store.import_state("opnsense", self.original)
        self.lock = b'{"ID":"lock-1","Operation":"test"}'

    def request(
        self,
        method: str,
        *,
        lock: bool = False,
        user: str = "deploy",
        body: bytes = b"",
        lock_id: str = "",
    ) -> tuple[int, bytes]:
        return self.store.request(method, "opnsense", lock, user, user, body, lock_id)

    def test_plan_reads_and_locks_but_cannot_write_state(self) -> None:
        self.assertEqual(self.request("GET", user="plan"), (200, self.original))
        self.assertEqual(
            self.request("LOCK", user="plan", lock=True, body=self.lock)[0], 200
        )
        self.assertEqual(
            self.request("POST", user="plan", body=self.original, lock_id="lock-1")[0],
            403,
        )
        self.assertEqual(
            self.request("UNLOCK", user="plan", lock=True, body=self.lock)[0], 200
        )

    def test_access_state_bootstraps_without_replacing_existing_states(self) -> None:
        with self.assertRaises(ValueError):
            self.store.check_ready()
        self.store.import_state("cloudflare", self.original)
        self.store.check_ready()
        self.assertEqual(
            self.store.request(
                "GET", "cloudflare-access", False, "plan", "plan", b"", ""
            )[0],
            404,
        )
        self.assertEqual(
            self.store.request(
                "LOCK", "cloudflare-access", True, "deploy", "deploy", self.lock, ""
            )[0],
            200,
        )
        self.assertEqual(
            self.store.request(
                "POST",
                "cloudflare-access",
                False,
                "plan",
                "plan",
                self.original,
                "lock-1",
            )[0],
            403,
        )
        self.assertEqual(
            self.store.request(
                "POST",
                "cloudflare-access",
                False,
                "deploy",
                "deploy",
                self.original,
                "lock-1",
            )[0],
            200,
        )
        self.store.check_ready()
        self.assertEqual(self.request("GET"), (200, self.original))

    def test_state_writes_require_matching_owner_and_preserve_lineage(self) -> None:
        self.assertEqual(self.request("POST", body=self.original)[0], 409)
        self.request("LOCK", lock=True, body=self.lock)
        self.assertEqual(
            self.request("POST", body=self.original, lock_id="wrong")[0], 409
        )
        self.assertEqual(
            self.request("UNLOCK", user="plan", lock=True, body=self.lock)[0], 409
        )
        altered = json.dumps({"serial": 4, "lineage": "different"}).encode()
        self.assertEqual(self.request("POST", body=altered, lock_id="lock-1")[0], 409)
        updated = json.dumps(
            {"serial": 4, "lineage": "preserved", "resources": ["new"]}
        ).encode()
        self.assertEqual(self.request("POST", body=updated, lock_id="lock-1")[0], 200)
        self.assertEqual(self.request("GET")[1], updated)

    def test_concurrent_locks_have_exactly_one_winner_and_survive_restart(self) -> None:
        def lock(index: int) -> int:
            body = json.dumps({"ID": str(index)}).encode()
            return self.store.request(
                "LOCK", "opnsense", True, "deploy", "deploy", body, ""
            )[0]

        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(pool.map(lock, range(8)))
        self.assertEqual(statuses.count(200), 1)
        self.assertEqual(statuses.count(423), 7)
        restored = Store(self.store.path)
        self.assertEqual(
            restored.request("LOCK", "opnsense", True, "plan", "plan", self.lock, "")[
                0
            ],
            423,
        )

    def test_artifacts_are_immutable_and_expire(self) -> None:
        self.assertEqual(
            self.store.artifact("POST", "source/plan", b"saved-plan")[0], 201
        )
        self.assertEqual(
            self.store.artifact("POST", "source/plan", b"tampered")[0], 409
        )
        self.assertEqual(
            self.store.artifact("GET", "source/plan", b"")[1], b"saved-plan"
        )
        with self.store.connection() as db:
            db.execute("UPDATE artifacts SET created=0")
        self.assertEqual(self.store.artifact("GET", "source/plan", b"")[0], 410)

    def test_sqlite_restore_preserves_exact_state_and_versions(self) -> None:
        target = Path(self.temporary.name) / "restore/state.sqlite"
        snapshot_database(self.store.path, target)
        restored = Store(target)
        self.assertEqual(
            restored.request("GET", "opnsense", False, "plan", "plan", b"", "")[1],
            self.original,
        )
        with closing(sqlite3.connect(target)) as db:
            self.assertEqual(
                db.execute("SELECT body FROM versions").fetchone()[0], self.original
            )
        with self.assertRaises(sqlite3.IntegrityError):
            restored.import_state("opnsense", self.original)


class ArtifactTest(unittest.TestCase):
    def test_roundtrip_and_reject_traversal_or_wrong_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "tofu").mkdir()
            (root / "tofu/desired.tfplan").write_bytes(b"binary-plan")
            body = pack(root, ["tofu/desired.tfplan"], SHA, "plan")
            destination = root / "restored"
            destination.mkdir()
            unpack(destination, body, SHA, "plan", ["tofu/desired.tfplan"])
            self.assertEqual(
                (destination / "tofu/desired.tfplan").read_bytes(), b"binary-plan"
            )
            with self.assertRaises(ValueError):
                unpack(destination, body, "b" * 40, "plan", ["tofu/desired.tfplan"])
            attack = json.dumps(
                {"sha": SHA, "operation": "plan", "files": {"../escape": "eA=="}}
            ).encode()
            with self.assertRaises(ValueError):
                unpack(destination, attack, SHA, "plan", ["tofu/"])
            self.assertFalse((root / "escape").exists())


class NativeBackendTest(unittest.TestCase):
    def test_opentofu_plan_apply_tls_locking_and_disabled_authority(self) -> None:
        if not shutil.which("tofu"):
            self.skipTest("OpenTofu is required for native backend integration")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root / "state.sqlite")
            original = {
                "version": 4,
                "terraform_version": "1.9.0",
                "serial": 1,
                "lineage": "acb90877-7cff-4cc1-95b9-230654773655",
                "outputs": {},
                "resources": [],
            }
            store.import_state("opnsense", json.dumps(original).encode())
            select(store.path, "woodpecker")
            credentials = {
                "plan": {
                    "password": "plan-fixture",
                    "role": "plan",
                    "authority": "woodpecker",
                },
                "deploy": {
                    "password": "deploy-fixture",
                    "role": "deploy",
                    "authority": "woodpecker",
                },
            }
            cert, key = certificate("localhost")
            (root / "cert.pem").write_bytes(cert)
            (root / "key.pem").write_bytes(key)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler(store, credentials))
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(root / "cert.pem", root / "key.pem")
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                endpoint = f"https://localhost:{server.server_port}/state/opnsense"
                (root / "main.tf").write_text(
                    'terraform {\n  backend "http" {}\n}\nresource "terraform_data" "proof" { input = "verified" }\n'
                )
                environment = {
                    key: value
                    for key, value in os.environ.items()
                    if not key.startswith("TF_")
                }
                environment.update(
                    TF_HTTP_ADDRESS=endpoint,
                    TF_HTTP_LOCK_ADDRESS=endpoint + "/lock",
                    TF_HTTP_UNLOCK_ADDRESS=endpoint + "/lock",
                    TF_HTTP_USERNAME="plan",
                    TF_HTTP_PASSWORD="plan-fixture",
                    TF_HTTP_CLIENT_CA_CERTIFICATE_PEM=cert.decode(),
                    TF_HTTP_RETRY_MAX="0",
                )

                def tofu(
                    *args: str, success: bool = True
                ) -> subprocess.CompletedProcess[str]:
                    result = subprocess.run(
                        ["tofu", *args],
                        cwd=root,
                        env=environment,
                        text=True,
                        capture_output=True,
                        check=False,
                    )
                    if success:
                        self.assertEqual(
                            result.returncode, 0, result.stdout + result.stderr
                        )
                    else:
                        self.assertNotEqual(result.returncode, 0)
                    return result

                tofu("init", "-input=false")
                tofu("plan", "-input=false", "-out=saved.tfplan")
                environment.update(
                    TF_HTTP_USERNAME="deploy", TF_HTTP_PASSWORD="deploy-fixture"
                )
                tofu("apply", "-input=false", "saved.tfplan")
                updated = json.loads(
                    store.request(
                        "GET", "opnsense", False, "deploy", "deploy", b"", ""
                    )[1]
                )
                self.assertEqual(updated["lineage"], original["lineage"])
                self.assertGreater(updated["serial"], original["serial"])
                self.assertEqual(updated["resources"][0]["type"], "terraform_data")
                select(store.path, "disabled")
                tofu("plan", "-input=false", success=False)
                select(store.path, "woodpecker")
                lock = b'{"ID":"active-lock"}'
                store.request("LOCK", "opnsense", True, "deploy", "deploy", lock, "")
                with self.assertRaises(ValueError):
                    select(store.path, "disabled")
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    unittest.main()
