from __future__ import annotations

import argparse
import io
import json
import subprocess
import tempfile
import unittest
import unittest.mock
import urllib.error
from pathlib import Path
from unittest.mock import patch

from scripts.agent import ship
from scripts.agent.ship import (
    PATCH_BEGIN,
    PATCH_END,
    REQUIRED_CONTEXT,
    ShipError,
    extract_patch,
    kustomization_state,
    kustomizations_for,
    load_routes,
    plan_operations,
    required_status,
)

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40


class ShipPlanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        self.routes = load_routes()

    def test_routes_name_only_catalog_operations(self) -> None:
        for route in self.routes:
            for operation in route.operations:
                with self.subTest(route=route.name, operation=operation):
                    self.assertIn(operation, self.catalog)

    def test_application_changes_run_their_auto_route(self) -> None:
        plan = plan_operations(
            ["services/led-matrix/ha_matrix_streamer.py", "home-assistant/a.yaml"],
            self.routes,
            "auto",
            self.catalog,
        )
        self.assertEqual(
            plan.run,
            ["matrix-publish", "deploy-home-assistant"],
        )
        self.assertEqual(plan.held, {})

    def test_infrastructure_routes_run_automatically(self) -> None:
        changed = ["flake/hosts/homelab-04/default.nix", "tofu/opnsense/rules.tf"]
        plan = plan_operations(changed, self.routes, "auto", self.catalog)
        self.assertIn("deploy-ci-host", plan.run)
        self.assertIn("opnsense-apply", plan.run)
        self.assertEqual(plan.held, {})
        explicit = plan_operations(changed, self.routes, "opnsense-apply", self.catalog)
        self.assertEqual(explicit.run, ["opnsense-plan", "opnsense-apply"])
        self.assertEqual(
            plan_operations(changed, self.routes, "none", self.catalog).run, []
        )

    def test_shared_inventory_routes_both_consumers(self) -> None:
        for path in ("inventory/hosts.nix", "inventory/networks.nix"):
            with self.subTest(path=path):
                plan = plan_operations([path], self.routes, "auto", self.catalog)
                self.assertEqual(
                    set(plan.run),
                    {
                        "deploy-fleet",
                        "opnsense-plan",
                        "opnsense-apply",
                    },
                )
                self.assertEqual(plan.held, {})

    def test_tunnel_ingress_changes_apply_the_cloudflare_stack(self) -> None:
        plan = plan_operations(
            ["gitops/cloudflare/ingress-config.yaml"], self.routes, "auto", self.catalog
        )
        self.assertEqual(plan.run, ["cloudflare-plan", "cloudflare-apply"])
        plan = plan_operations(
            ["gitops/cloudflare/approvals-service.yaml"],
            self.routes,
            "auto",
            self.catalog,
        )
        self.assertEqual(plan.run, [])

    def test_unknown_operation_is_rejected(self) -> None:
        with self.assertRaises(ShipError):
            plan_operations([], self.routes, "rm-rf", self.catalog)

    def test_docs_only_change_deploys_nothing(self) -> None:
        plan = plan_operations(["docs/a.md"], self.routes, "auto", self.catalog)
        self.assertEqual((plan.run, plan.held), ([], {}))

    def test_ci_host_changes_do_not_also_deploy_the_fleet(self) -> None:
        plan = plan_operations(
            ["flake/modules/woodpecker.nix"], self.routes, "auto", self.catalog
        )
        # The deployment previews each activation itself, so no dry-run
        # operation precedes it.
        self.assertEqual(plan.run, ["deploy-ci-host"])
        plan = plan_operations(
            ["flake/modules/woodpecker.nix", "flake/modules/k3s-server.nix"],
            self.routes,
            "auto",
            self.catalog,
        )
        self.assertEqual(plan.run, ["deploy-fleet"])


class ShipTimingTest(unittest.TestCase):
    def test_queue_and_execution_have_separate_measurements(self):
        self.assertEqual(
            ship.pipeline_timings({"created": 100, "started": 520, "finished": 550}),
            {"queue_seconds": 420, "execution_seconds": 30},
        )
        self.assertEqual(ship.pipeline_timings({"created": 0, "started": 0}), {})
        self.assertEqual(ship.pipeline_timings({"created": 100, "started": 99}), {})


class ShipNetworkTest(unittest.TestCase):
    def test_refused_connections_are_retried_then_reported(self) -> None:
        response = unittest.mock.MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = b'{"ok": true}'
        refused = urllib.error.URLError(ConnectionRefusedError(111, "refused"))
        with (
            patch.object(
                ship.urllib.request, "urlopen", side_effect=[refused, refused, response]
            ),
            patch.object(ship.time, "sleep"),
        ):
            self.assertEqual(ship.http("GET", "http://x", {}), (200, {"ok": True}))
        with (
            patch.object(ship.urllib.request, "urlopen", side_effect=refused),
            patch.object(ship.time, "sleep"),
            self.assertRaisesRegex(ShipError, "unreachable"),
        ):
            ship.http("GET", "http://x", {})

    def test_a_transient_unauthorized_read_is_retried_but_not_a_write(self) -> None:
        def unauthorized() -> urllib.error.HTTPError:
            return urllib.error.HTTPError(
                "http://x", 401, "Unauthorized", {}, io.BytesIO(b'{"message": ""}')
            )

        response = unittest.mock.MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = b'{"ok": true}'
        with (
            patch.object(
                ship.urllib.request,
                "urlopen",
                side_effect=[unauthorized(), unauthorized(), response],
            ),
            patch.object(ship.time, "sleep"),
        ):
            self.assertEqual(ship.http("GET", "http://x", {}), (200, {"ok": True}))
        with (
            patch.object(
                ship.urllib.request,
                "urlopen",
                side_effect=[unauthorized() for _ in range(10)],
            ) as opened,
            patch.object(ship.time, "sleep"),
        ):
            self.assertEqual(ship.http("GET", "http://x", {})[0], 401)
        self.assertEqual(opened.call_count, ship.UNAUTHORIZED_RETRIES + 1)
        with (
            patch.object(
                ship.urllib.request, "urlopen", side_effect=[unauthorized(), response]
            ) as opened,
            patch.object(ship.time, "sleep"),
        ):
            self.assertEqual(ship.http("POST", "http://x", {})[0], 401)
        self.assertEqual(opened.call_count, 1)


class ShipOperatorTest(unittest.TestCase):
    def shipper(self) -> ship.Shipper:
        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.woodpecker = unittest.mock.Mock()
        shipper.woodpecker.deploy.side_effect = ShipError("stop after deploy")
        shipper.woodpecker.inflight.return_value = None
        return shipper

    def approval_shipper(self) -> ship.Shipper:
        shipper = self.shipper()
        shipper.summary = {
            "branch": "feat/x",
            "pull_request": "https://git/pulls/9",
            "operations": [{"operation": "opnsense-plan", "pipeline": 41}],
        }
        shipper.deadline = ship.time.monotonic() + 60
        shipper.say = unittest.mock.Mock()
        shipper.woodpecker.headers = {"Authorization": "Bearer agent"}
        shipper.woodpecker.pipeline.side_effect = ShipError("following deployment")
        return shipper

    def test_held_operations_wait_for_dashboard_approval(self) -> None:
        shipper = self.approval_shipper()
        responses = [
            (201, {"id": "abc", "url": "https://approvals/r/abc"}),
            (200, {"state": "pending"}),
            (200, {"state": "approved", "pipeline": 77}),
        ]
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(ship.Path, "home", return_value=Path("/nonexistent")),
            patch.object(ship, "http", side_effect=responses) as http,
            patch.object(ship.time, "sleep"),
            self.assertRaisesRegex(ShipError, "following deployment"),
        ):
            number = shipper.approved(10, "cloudflare-apply")
            shipper.woodpecker.pipeline(number)
        shipper.woodpecker.deploy.assert_not_called()
        shipper.woodpecker.pipeline.assert_called_once_with(77)
        method, url, headers, body = http.call_args_list[0].args
        self.assertEqual((method, url), ("POST", f"{ship.APPROVALS}/api/requests"))
        self.assertEqual(headers, {"Authorization": "Bearer agent"})
        self.assertEqual(body["operation"], "cloudflare-apply")
        self.assertEqual(body["parent"], 10)
        self.assertEqual(body["evidence"], [41])

    def test_superseded_approvals_retry_on_the_new_main(self) -> None:
        shipper = self.approval_shipper()
        responses = [
            (201, {"id": "abc", "url": "https://approvals/r/abc"}),
            (200, {"state": "superseded"}),
        ]
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(ship.Path, "home", return_value=Path("/nonexistent")),
            patch.object(ship, "http", side_effect=responses),
            self.assertRaisesRegex(ShipError, ship.SUPERSEDED),
        ):
            shipper.approved(10, "cloudflare-apply")

    def test_declined_approvals_stop_the_ship(self) -> None:
        shipper = self.approval_shipper()
        responses = [
            (201, {"id": "abc", "url": "https://approvals/r/abc"}),
            (200, {"state": "declined"}),
        ]
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(ship.Path, "home", return_value=Path("/nonexistent")),
            patch.object(ship, "http", side_effect=responses),
            self.assertRaisesRegex(ShipError, "declined on the approvals dashboard"),
        ):
            shipper.approved(10, "cloudflare-apply")
        shipper.woodpecker.pipeline.assert_not_called()

    def finished(self, shipper, status: str, log: str) -> list[str]:
        """Run an operation whose pipeline ends in status; return what ship said."""
        said: list[str] = []
        shipper.say = said.append
        shipper.remaining = lambda: 60.0
        shipper.woodpecker.pipeline.return_value = {"number": 88, "status": status}
        shipper.woodpecker.failure_report.return_value = log
        with patch.object(ship.time, "sleep"):
            try:
                shipper.run_operation(10, "deploy-fleet")
            except ShipError:
                pass
        return said

    def test_another_ships_run_is_followed_not_duplicated(self) -> None:
        # Regression (2026-11-11): two ships each dispatched deploy-fleet for
        # the same validation, and one reported the refused duplicate as a
        # failure.
        shipper = self.shipper()
        shipper.woodpecker.inflight.return_value = 88
        said = self.finished(shipper, "success", "")
        shipper.woodpecker.deploy.assert_not_called()
        shipper.woodpecker.inflight.assert_called_once_with(10, "deploy-fleet")
        self.assertIn("following pipeline #88", said[0])

    def test_a_refused_duplicate_is_not_reported_as_a_failure(self) -> None:
        for log in (ship.ALREADY_COMPLETED, ship.SUPERSEDED):
            with self.subTest(log=log):
                shipper = self.shipper()
                shipper.woodpecker.deploy.side_effect = None
                shipper.woodpecker.deploy.return_value = {"number": 88}
                said = self.finished(shipper, "failure", f"ValueError: {log}")
                self.assertFalse(any(line.endswith(": failure") for line in said))
        shipper = self.shipper()
        shipper.woodpecker.deploy.side_effect = None
        shipper.woodpecker.deploy.return_value = {"number": 88}
        said = self.finished(shipper, "failure", "drain timed out")
        self.assertIn("deploy-fleet: failure", said)

    def test_held_operations_use_the_operator_token(self) -> None:
        shipper = self.shipper()
        operator = unittest.mock.Mock()
        operator.deploy.side_effect = ShipError("operator deployed")
        with (
            patch.dict("os.environ", {"WOODPECKER_OPERATOR_TOKEN": "t"}),
            patch.object(ship, "Woodpecker", return_value=operator),
            # Every current mutation is agent-granted, so use a catalog entry
            # without the grant.
            patch.object(
                ship.Path, "read_text", return_value='{"held": {"mutation": true}}'
            ),
            self.assertRaisesRegex(ShipError, "operator deployed"),
        ):
            shipper.run_operation(10, "held")
        shipper.woodpecker.deploy.assert_not_called()

    GRANT = "d" * 64
    REJECTION = (
        "Woodpecker POST: HTTP 400 {'message': '... <p>Message: Human approval "
        "required: authorization or storage source changed (grant "
        + "d" * 64
        + "): scripts/ci/policy.py, .sops.yaml.</p>'}"
    )

    def test_protected_changes_are_granted_then_deployed_as_the_agent(self) -> None:
        shipper = self.approval_shipper()
        shipper.woodpecker.deploy.side_effect = [
            ShipError(self.REJECTION),
            {"number": 88},
        ]
        responses = [
            (201, {"id": "g", "url": "https://approvals/r/g"}),
            (200, {"state": "approved", "pipeline": None}),
        ]
        with (
            patch.object(ship, "http", side_effect=responses) as http,
            self.assertRaisesRegex(ShipError, "following deployment"),
        ):
            shipper.run_operation(10, "deploy-ci-host")
        body = http.call_args_list[0].args[3]
        self.assertEqual(body["digest"], self.GRANT)
        self.assertEqual(body["paths"], ["scripts/ci/policy.py", ".sops.yaml"])
        self.assertNotIn("files", body, "identities that miss the digest are not sent")
        self.assertEqual(shipper.woodpecker.deploy.call_count, 2)
        shipper.woodpecker.pipeline.assert_called_with(88)

    def test_grant_requests_carry_file_versions_that_reproduce_the_digest(
        self,
    ) -> None:
        from scripts.ci.deployment_risk import authority_digest

        files = {"scripts/ci/policy.py": "100644 " + "1" * 40, ".sops.yaml": "absent"}
        digest = authority_digest(list(files), files)
        shipper = self.approval_shipper()
        shipper.woodpecker.deploy.side_effect = [
            ShipError(self.REJECTION.replace(self.GRANT, digest)),
            {"number": 88},
        ]
        responses = [(201, {"id": "g", "state": "approved", "url": "u"})]
        responses.append((200, {"state": "approved", "pipeline": None}))
        with (
            patch.object(shipper, "tree_identities", return_value=files),
            patch.object(ship, "http", side_effect=responses) as http,
            self.assertRaisesRegex(ShipError, "following deployment"),
        ):
            shipper.run_operation(10, "deploy-ci-host")
        self.assertEqual(http.call_args_list[0].args[3]["files"], files)

    def test_identities_fetch_a_merge_commit_made_on_the_server(self) -> None:
        # Ship merges through the API, so the deployed merge commit is often
        # missing locally. Without fetching it no identities go out, and the
        # operator approves at deploy what they already approved at merge.
        def git(cwd: Path, *command: str) -> str:
            return subprocess.run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", *command],
                cwd=cwd,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        with tempfile.TemporaryDirectory() as directory:
            origin, clone = Path(directory) / "origin", Path(directory) / "clone"
            origin.mkdir()
            git(origin, "init", "-q", "-b", "main")
            (origin / "policy.py").write_text("v1\n")
            git(origin, "add", ".")
            git(origin, "commit", "-q", "-m", "one")
            git(Path(directory), "clone", "-q", str(origin), str(clone))
            (origin / "policy.py").write_text("v2\n")
            git(origin, "commit", "-q", "-am", "server-side merge")
            merge = git(origin, "rev-parse", "HEAD")
            blob = git(origin, "rev-parse", "HEAD:policy.py")
            shipper = self.shipper()
            shipper.woodpecker.pipeline.side_effect = None
            shipper.woodpecker.pipeline.return_value = {"commit": merge}
            with patch.object(ship, "ROOT", clone):
                self.assertFalse(shipper.has_commit(merge))
                files = shipper.tree_identities(10, ["policy.py", "absent.py"])
            self.assertEqual(
                files, {"policy.py": f"100644 {blob}", "absent.py": "absent"}
            )

    def test_a_granted_digest_rejected_again_fails_instead_of_looping(self) -> None:
        shipper = self.approval_shipper()
        shipper.woodpecker.deploy.side_effect = [
            ShipError(self.REJECTION),
            ShipError(self.REJECTION),
        ]
        responses = [
            (201, {"id": "g", "url": "https://approvals/r/g"}),
            (200, {"state": "approved", "pipeline": None}),
        ]
        with (
            patch.object(ship, "http", side_effect=responses),
            self.assertRaisesRegex(ShipError, "still rejects approved grant"),
        ):
            shipper.run_operation(10, "deploy-ci-host")

    def test_agent_operations_use_the_agent_token(self) -> None:
        shipper = self.shipper()
        with self.assertRaisesRegex(ShipError, "stop after deploy"):
            shipper.run_operation(10, "matrix-publish")
        shipper.woodpecker.deploy.assert_called_once_with(10, "matrix-publish")

    def test_risky_routine_operation_falls_back_to_passkey_approval(self) -> None:
        shipper = self.approval_shipper()
        shipper.woodpecker.deploy.side_effect = ShipError(
            "Human approval required: authorization source changed"
        )
        responses = [
            (201, {"id": "abc", "url": "https://approvals/r/abc"}),
            (200, {"state": "approved", "pipeline": 77}),
        ]
        with (
            patch.object(ship, "http", side_effect=responses),
            self.assertRaisesRegex(ShipError, "following deployment"),
        ):
            shipper.run_operation(10, "deploy-fleet")
        shipper.woodpecker.deploy.assert_called_once_with(10, "deploy-fleet")
        shipper.woodpecker.pipeline.assert_called_once_with(77)


class ShipPlanRetryTest(unittest.TestCase):
    def test_superseded_operations_resume_on_the_new_main(self) -> None:
        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.summary = {"operations": [], "promotions": []}
        messages = []
        shipper.say = messages.append
        shipper.remaining = lambda: 60.0
        parents = iter([("a" * 40, 10), ("b" * 40, 11)])
        shipper.main_pipeline = lambda merged: next(parents)
        shipper.completed_operations = lambda parent: set()
        calls = []

        def run_operation(parent, operation):
            calls.append((parent, operation))
            if (parent, operation) == (10, "deploy"):
                raise ShipError("deploy failed\n" + ship.SUPERSEDED)
            return {"pipeline": len(calls), "log": ""}

        shipper.run_operation = run_operation
        catalog = {"dry-run": {}, "deploy": {"prerequisite": "dry-run"}}
        shipper.run_plan(["dry-run", "deploy"], "c" * 40, catalog)
        self.assertEqual(
            calls, [(10, "dry-run"), (10, "deploy"), (11, "dry-run"), (11, "deploy")]
        )
        self.assertEqual(shipper.summary["validation_pipeline"], 11)
        self.assertTrue(
            any(
                "Main movement does not invalidate exact-content grants" in message
                for message in messages
            )
        )

    def test_other_operation_failures_are_not_retried(self) -> None:
        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.summary = {"operations": [], "promotions": []}
        shipper.say = lambda message: None
        shipper.remaining = lambda: 60.0
        shipper.main_pipeline = lambda merged: ("a" * 40, 10)
        shipper.completed_operations = lambda parent: set()

        def run_operation(parent, operation):
            raise ShipError("deploy failed: HTTP 401")

        shipper.run_operation = run_operation
        with self.assertRaisesRegex(ShipError, "401"):
            shipper.run_plan(["deploy"], "c" * 40, {"deploy": {}})

    def test_prerequisite_already_run_by_main_pipeline_is_skipped(self) -> None:
        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.summary = {"operations": [], "promotions": []}
        shipper.say = lambda message: None
        shipper.remaining = lambda: 60.0
        shipper.main_pipeline = lambda merged: ("a" * 40, 10)
        shipper.woodpecker = unittest.mock.Mock()
        shipper.woodpecker.pipelines_for.return_value = []
        shipper.woodpecker.pipeline.return_value = {
            "workflows": [
                {"name": "validation-v2", "state": "success"},
                {"name": "opnsense-plan", "state": "success"},
                {"name": "cloudflare-plan", "state": "failure"},
            ]
        }
        calls = []

        def run_operation(parent, operation):
            calls.append((parent, operation))
            return {"pipeline": 20, "log": ""}

        shipper.run_operation = run_operation
        catalog = {
            "opnsense-plan": {},
            "opnsense-apply": {"prerequisite": "opnsense-plan"},
            "cloudflare-plan": {},
        }
        shipper.run_plan(
            ["opnsense-plan", "opnsense-apply", "cloudflare-plan"], "c" * 40, catalog
        )
        self.assertEqual(calls, [(10, "opnsense-apply"), (10, "cloudflare-plan")])
        self.assertEqual(
            shipper.summary["operations"][0],
            {"operation": "opnsense-plan", "pipeline": 10},
        )

    def test_operations_another_agent_completed_are_skipped(self) -> None:
        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.woodpecker = unittest.mock.Mock()
        shipper.woodpecker.pipeline.return_value = {"commit": "c" * 40, "workflows": []}
        shipper.woodpecker.pipelines_for.return_value = [
            {
                "event": "deployment",
                "parent": 10,
                "status": "success",
                "deploy_to": "deploy-agent-workspace-host-dry-run",
            },
            {
                "event": "deployment",
                "parent": 10,
                "status": "failure",
                "deploy_to": "deploy-ci-host",
            },
            {
                "event": "deployment",
                "parent": 9,
                "status": "success",
                "deploy_to": "deploy-fleet",
            },
        ]
        self.assertEqual(
            shipper.completed_operations(10), {"deploy-agent-workspace-host-dry-run"}
        )

    def test_a_concurrent_duplicate_run_counts_as_completed(self) -> None:
        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.summary = {"operations": [], "promotions": []}
        shipper.say = lambda message: None
        shipper.remaining = lambda: 60.0
        shipper.main_pipeline = lambda merged: ("a" * 40, 10)
        shipper.completed_operations = lambda parent: set()
        calls = []

        def run_operation(parent, operation):
            calls.append(operation)
            if operation == "dry-run":
                raise ShipError("dry-run failed\nValueError: " + ship.ALREADY_COMPLETED)
            return {"pipeline": 21, "log": ""}

        shipper.run_operation = run_operation
        catalog = {"dry-run": {}, "deploy": {"prerequisite": "dry-run"}}
        shipper.run_plan(["dry-run", "deploy"], "c" * 40, catalog)
        self.assertEqual(calls, ["dry-run", "deploy"])
        self.assertEqual(
            shipper.summary["operations"][0], {"operation": "dry-run", "pipeline": 10}
        )


class ShipMainPipelineTest(unittest.TestCase):
    def shipper(self, statuses: list[str]) -> tuple[ship.Shipper, list[int]]:
        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.say = lambda message: None
        shipper.remaining = lambda: 60.0
        shipper.forgejo = unittest.mock.Mock()
        shipper.forgejo.call.return_value = {"commit": {"id": SHA}}
        pipelines = [
            {"number": 10, "event": "push", "branch": "main", "status": statuses[0]}
        ]
        restarts: list[int] = []

        def restart(number: int) -> dict[str, int]:
            restarts.append(number)
            created = len(pipelines) + 10
            pipelines.append(
                {
                    "number": created,
                    "event": "push",
                    "branch": "main",
                    "status": statuses[len(pipelines)],
                }
            )
            return {"number": created}

        shipper.woodpecker = unittest.mock.Mock()
        shipper.woodpecker.pipelines_for = lambda sha: list(pipelines)
        shipper.woodpecker.restart = restart
        return shipper, restarts

    def test_killed_tip_pipeline_is_restarted_once(self) -> None:
        shipper, restarts = self.shipper(["killed", "success"])
        with patch.object(ship.time, "sleep"):
            self.assertEqual(shipper.main_pipeline(SHA), (SHA, 11))
        self.assertEqual(restarts, [10])

    def test_killed_again_after_restart_fails_instead_of_waiting(self) -> None:
        shipper, restarts = self.shipper(["killed", "killed"])
        with (
            patch.object(ship.time, "sleep"),
            self.assertRaisesRegex(ShipError, "killed again"),
        ):
            shipper.main_pipeline(SHA)
        self.assertEqual(restarts, [10])

    def test_failed_unrelated_plan_does_not_block_successful_source_validation(
        self,
    ) -> None:
        shipper, _ = self.shipper(["failure"])
        shipper.woodpecker.failure_report.return_value = "source validation failed"
        shipper.woodpecker.pipeline.return_value = {
            "workflows": [
                {"name": "validation-v2", "state": "success"},
                {"name": "cloudflare-plan", "state": "failure"},
            ]
        }
        self.assertEqual(shipper.main_pipeline(SHA), (SHA, 10))
        shipper.woodpecker.pipeline.return_value["workflows"][0]["state"] = "failure"
        with self.assertRaisesRegex(ShipError, "successful parent"):
            shipper.main_pipeline(SHA)


class ShipKilledValidationTest(unittest.TestCase):
    KILLED = {"number": 6117, "event": "push", "status": "killed"}
    REUSED = {"number": 6118, "event": "pull_request", "status": "success"}

    def shipper(
        self, statuses: list[str], pipelines: list[dict], restarted_status: str
    ) -> ship.Shipper:
        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.say = lambda message: None
        shipper.remaining = lambda: 60.0
        shipper.reported = {}
        shipper.restarted = {}
        shipper.forgejo = unittest.mock.Mock()
        shipper.forgejo.call.side_effect = lambda method, path: {
            "statuses": [
                {
                    "context": REQUIRED_CONTEXT,
                    "status": statuses.pop(0) if len(statuses) > 1 else statuses[0],
                }
            ]
        }
        shipper.woodpecker = unittest.mock.Mock()
        shipper.woodpecker.pipelines_for.return_value = pipelines
        shipper.woodpecker.restart.return_value = {"number": 6128}
        shipper.woodpecker.pipeline.return_value = {
            "number": 6128,
            "status": restarted_status,
        }
        shipper.woodpecker.failure_report.return_value = "report"
        patcher = patch.object(ship.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)
        return shipper

    def test_a_killed_validation_is_restarted_once_and_followed(self) -> None:
        shipper = self.shipper(
            ["failure", "failure", "success"], [self.KILLED, self.REUSED], "running"
        )
        shipper.wait_status(SHA, "PR #4")
        shipper.woodpecker.restart.assert_called_once_with(6117)

    def test_a_second_kill_fails_instead_of_restarting_again(self) -> None:
        shipper = self.shipper(["failure"], [self.KILLED, self.REUSED], "killed")
        with self.assertRaisesRegex(ShipError, "restarted pipeline #6128 did not"):
            shipper.wait_status(SHA, "PR #4")
        shipper.woodpecker.restart.assert_called_once_with(6117)

    def test_a_real_failure_is_reported_without_a_restart(self) -> None:
        failed = {"number": 6117, "event": "push", "status": "failure"}
        shipper = self.shipper(["failure"], [failed], "running")
        with self.assertRaisesRegex(ShipError, "Required validation failed"):
            shipper.wait_status(SHA, "PR #4")
        shipper.woodpecker.restart.assert_not_called()

    def test_only_the_latest_kill_of_a_validation_event_is_restartable(self) -> None:
        from scripts.agent.ship import killed_validation

        self.assertEqual(killed_validation([self.KILLED, self.REUSED]), self.KILLED)
        newer = {"number": 6130, "event": "push", "status": "running"}
        self.assertIsNone(killed_validation([self.KILLED, newer]))
        deploy = {"number": 6131, "event": "deployment", "status": "failure"}
        self.assertEqual(killed_validation([self.KILLED, deploy]), self.KILLED)
        failed = {"number": 6116, "event": "push", "status": "failure"}
        self.assertIsNone(killed_validation([failed, self.KILLED]))

    def test_a_failed_run_whose_only_bad_steps_were_killed_is_a_kill(self) -> None:
        from scripts.agent.ship import killed_validation

        # 2026-11-21: Woodpecker marked both runs "failure" after killing
        # clone; the push run reports the required status, the PR run does not.
        push = {"number": 19379, "event": "push", "status": "failure"}
        pull = {"number": 19380, "event": "pull_request", "status": "failure"}
        workflows = {
            19379: [
                {
                    "name": "validation-v2",
                    "children": [
                        {"name": "clone", "state": "killed"},
                        {"name": "validation", "state": "killed"},
                    ],
                }
            ],
            19380: [
                {
                    "name": "pr-validation-reused",
                    "children": [{"name": "clone", "state": "killed"}],
                }
            ],
        }

        def detail(pipeline: dict) -> dict:
            return {"workflows": workflows[pipeline["number"]]}

        self.assertEqual(killed_validation([push, pull], detail), push)
        workflows[19379][0]["children"][1]["state"] = "failure"
        self.assertIsNone(killed_validation([push, pull], detail))

    def test_a_replacement_from_an_earlier_ship_is_awaited(self) -> None:
        from scripts.agent.ship import replacement_in_flight

        killed = {"number": 19379, "event": "push", "status": "killed"}
        replacement = {"number": 19385, "event": "push", "status": "running"}
        other = {"number": 19386, "event": "pull_request", "status": "running"}
        self.assertTrue(replacement_in_flight([killed, replacement]))
        self.assertFalse(replacement_in_flight([killed, other]))
        replacement["status"] = "success"
        self.assertFalse(replacement_in_flight([killed, replacement]))


class ShipLostWebhookTest(unittest.TestCase):
    """A PR head whose validation never starts lost its forge webhook."""

    def shipper(self, pipelines: list[list[dict]]) -> ship.Shipper:
        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.say = lambda message: None
        shipper.remaining = lambda: 60.0
        shipper.reported = {}
        shipper.restarted = {}
        shipper.nudged = {}
        self.patches: list[tuple[str, str, dict]] = []
        self.status = "missing"

        def call(method: str, path: str, body: dict | None = None) -> dict:
            if method == "PATCH":
                self.patches.append((method, path, body or {}))
                return {}
            return {"statuses": [{"context": REQUIRED_CONTEXT, "status": self.status}]}

        shipper.forgejo = unittest.mock.Mock()
        shipper.forgejo.call.side_effect = call
        shipper.woodpecker = unittest.mock.Mock()
        shipper.woodpecker.pipelines_for.side_effect = pipelines
        clock = iter(range(0, 100000, 60))
        for name, value in (
            ("sleep", lambda seconds: None),
            ("monotonic", lambda: next(clock)),
        ):
            patcher = patch.object(ship.time, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        return shipper

    def test_lost_event_reopens_the_pr_then_validation_runs(self) -> None:
        running = [{"number": 7001, "event": "pull_request", "status": "running"}]

        def pipelines(sha: str) -> list[dict]:
            if not self.patches:
                return []
            self.status = "success"
            return running

        shipper = self.shipper([])
        shipper.woodpecker.pipelines_for.side_effect = pipelines
        shipper.wait_status(SHA, "PR #4", 4)
        self.assertEqual(
            self.patches,
            [
                ("PATCH", "/pulls/4", {"state": "closed"}),
                ("PATCH", "/pulls/4", {"state": "open"}),
            ],
        )

    def test_gives_up_with_instructions_after_two_reopens(self) -> None:
        shipper = self.shipper([[]] * 10)
        with self.assertRaisesRegex(ShipError, "Push a new head"):
            shipper.wait_status(SHA, "PR #4", 4)
        self.assertEqual(len(self.patches), 2 * ship.LOST_EVENT_NUDGES)

    def test_a_queued_pipeline_is_not_nudged(self) -> None:
        queued = [{"number": 7002, "event": "pull_request", "status": "pending"}]
        shipper = self.shipper([queued, queued])

        def pipelines(sha: str) -> list[dict]:
            if shipper.woodpecker.pipelines_for.call_count >= 2:
                self.status = "success"
            return queued

        shipper.woodpecker.pipelines_for.side_effect = pipelines
        shipper.wait_status(SHA, "PR #4", 4)
        self.assertEqual(self.patches, [])


class ShipResumeTest(unittest.TestCase):
    def shipper(self) -> ship.Shipper:
        from argparse import Namespace

        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.args = Namespace(deploy="auto")
        shipper.summary = {"operations": []}
        shipper.say = unittest.mock.Mock()
        shipper.git = unittest.mock.Mock(
            side_effect=["", "", SHA, "b" * 40, "services/led-matrix/server.py"]
        )
        shipper.contains = unittest.mock.Mock(return_value=True)
        shipper.run_plan = unittest.mock.Mock()
        shipper.push = unittest.mock.Mock()
        shipper.pull_request = unittest.mock.Mock()
        return shipper

    def test_merged_deployment_resumes_without_push_or_new_pr(self) -> None:
        shipper = self.shipper()
        summary = shipper.resume(Path("/repo"), SHA)
        self.assertEqual(summary["state"], "deployed")
        self.assertEqual(shipper.run_plan.call_args.args[:2], (["matrix-publish"], SHA))
        shipper.push.assert_not_called()
        shipper.pull_request.assert_not_called()

    def test_unmerged_revision_is_rejected(self) -> None:
        shipper = self.shipper()
        shipper.contains.return_value = False
        with self.assertRaisesRegex(ShipError, "already merged"):
            shipper.resume(Path("/repo"), SHA)
        shipper.run_plan.assert_not_called()

    def test_dirty_checkout_is_rejected_before_delivery(self) -> None:
        shipper = self.shipper()
        shipper.git.side_effect = [" M scripts/ci/policy.py"]
        with self.assertRaisesRegex(ShipError, "tracked changes"):
            shipper.resume(Path("/repo"), SHA)
        shipper.run_plan.assert_not_called()


class ShipRolloutTest(unittest.TestCase):
    def test_kustomizations_follow_changed_paths(self) -> None:
        items = [
            {"metadata": {"name": "media"}, "spec": {"path": "./gitops/media"}},
            {
                "metadata": {"name": "mediaserver"},
                "spec": {"path": "./gitops/mediaserver"},
            },
            {"metadata": {"name": "voice"}, "spec": {"path": "./gitops/voice"}},
        ]
        self.assertEqual(
            kustomizations_for(["gitops/media/jellyfin.yaml"], items), ["media"]
        )
        self.assertEqual(kustomizations_for(["docs/a.md"], items), [])

    def test_kustomization_ready_requires_applied_revision(self) -> None:
        ready = {"type": "Ready", "status": "True", "message": "Applied"}
        stale = {
            "status": {
                "lastAppliedRevision": "main@sha1:" + "b" * 40,
                "conditions": [ready],
            }
        }
        fresh = {
            "status": {"lastAppliedRevision": "main@sha1:" + SHA, "conditions": [ready]}
        }
        includes = {SHA, "c" * 40}.__contains__
        self.assertFalse(kustomization_state(stale, includes)[0])
        self.assertTrue(kustomization_state(fresh, includes)[0])
        descendant = {
            "status": {
                "lastAppliedRevision": "main@sha1:" + "c" * 40,
                "conditions": [ready],
            }
        }
        self.assertTrue(kustomization_state(descendant, includes)[0])
        failing = {
            "status": {
                "lastAppliedRevision": "main@sha1:" + SHA,
                "conditions": [
                    {"type": "Ready", "status": "False", "message": "HealthCheckFailed"}
                ],
            }
        }
        self.assertEqual(
            kustomization_state(failing, includes), (False, "HealthCheckFailed")
        )

    def test_required_status_uses_latest_required_context(self) -> None:
        statuses = [
            {
                "context": REQUIRED_CONTEXT,
                "status": "pending",
                "updated_at": "2026-10-18T01:00:00Z",
                "id": 1,
            },
            {
                "context": REQUIRED_CONTEXT,
                "status": "success",
                "updated_at": "2026-10-18T01:05:00Z",
                "id": 2,
            },
            {
                "context": "ci/woodpecker/pr-validation-reused",
                "status": "failure",
                "updated_at": "2026-10-18T01:06:00Z",
                "id": 3,
            },
        ]
        self.assertEqual(required_status(statuses), "success")
        self.assertEqual(required_status([]), "missing")

    def test_promotion_patch_extraction(self) -> None:
        log = f"noise\n{PATCH_BEGIN} -----\n--- a/x\n+++ b/x\n{PATCH_END}\nmore"
        self.assertEqual(extract_patch(log), "--- a/x\n+++ b/x\n")
        self.assertIsNone(extract_patch("no patch here"))
        import base64

        patch = "--- a/x\n+++ b/x\n-  },\n+  {\n"
        encoded = base64.b64encode(patch.encode()).decode()
        chunks = "\n".join(encoded[i : i + 8] for i in range(0, len(encoded), 8))
        log = f"noise\n{PATCH_BEGIN} (base64) -----\n{chunks}\n{PATCH_END}\n"
        self.assertEqual(extract_patch(log), patch)


class ShipLiveVerificationTest(unittest.TestCase):
    def test_failed_acceptance_does_not_report_verified(self):
        runner = ship.Shipper.__new__(ship.Shipper)
        runner.args = unittest.mock.Mock(verify=["exit 7"])
        runner.say = lambda _: None
        runner.remaining = lambda: 10
        runner.summary = {"state": "deployed"}
        with self.assertRaisesRegex(
            ShipError, "verification 1 failed with exit code 7"
        ):
            runner.verify_live(ROOT)
        self.assertEqual(runner.summary["state"], "deployed")
        self.assertEqual(runner.summary["verification"], [{"check": 1, "exit_code": 7}])

    def test_successful_acceptance_is_recorded(self):
        runner = ship.Shipper.__new__(ship.Shipper)
        runner.args = unittest.mock.Mock(verify=["test -f README.md", "true"])
        runner.say = lambda _: None
        runner.remaining = lambda: 10
        runner.summary = {}
        runner.verify_live(ROOT)
        self.assertEqual(runner.summary["state"], "verified")
        self.assertEqual(len(runner.summary["verification"]), 2)


class ShipBranchCleanupTest(unittest.TestCase):
    def test_fetch_prunes_deleted_refs_even_with_main_only_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote, local = root / "remote.git", root / "local"
            subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
            subprocess.run(
                ["git", "clone", "-q", str(remote), str(local)],
                check=True,
                capture_output=True,
            )

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(local), *args], text=True
                ).strip()

            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.com")
            git("checkout", "-qb", "main")
            (local / "file").write_text("base")
            git("add", "file")
            git("commit", "-qm", "base")
            git("push", "-q", "origin", "main", "HEAD:refs/heads/temporary")
            git("fetch", "-q", "origin")
            git("push", "-q", "origin", ":refs/heads/temporary")
            git(
                "config",
                "remote.origin.fetch",
                "+refs/heads/main:refs/remotes/origin/main",
            )
            runner = ship.Shipper.__new__(ship.Shipper)
            runner.fetch(local)
            refs = git("for-each-ref", "--format=%(refname)", "refs/remotes/origin/")
            self.assertNotIn("temporary", refs)
            self.assertIn("refs/remotes/origin/main", refs)

    def test_promotion_deletes_only_successfully_merged_branch(self):
        for succeeds in (True, False):
            with (
                self.subTest(succeeds=succeeds),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)

                def git(*args, cwd=None):
                    return subprocess.check_output(
                        ["git", "-C", str(cwd or root), *args], text=True
                    ).strip()

                git("init", "-q")
                git("config", "user.name", "Fixture")
                git("config", "user.email", "fixture@example.com")
                (root / "file").write_text("before\n")
                git("add", "file")
                git("commit", "-qm", "base")
                git("update-ref", "refs/remotes/origin/main", "HEAD")
                (root / "file").write_text("after\n")
                patch_body = git("diff", "--no-ext-diff") + "\n"
                git("checkout", "--", "file")
                runner = ship.Shipper.__new__(ship.Shipper)
                runner.args = argparse.Namespace()
                runner.deadline = 9999999999
                runner.summary = {"promotions": []}
                runner.git = git
                runner.fetch = lambda *args: None
                runner.say = lambda _: None
                nested = unittest.mock.Mock()

                def promote(worktree):
                    self.assertEqual((worktree / "file").read_text(), "after\n")
                    if not succeeds:
                        raise ShipError("fixture failed")
                    return {"merged": "a" * 40, "state": "deployed"}

                nested.ship.side_effect = promote
                with patch.object(ship, "Shipper", return_value=nested):
                    if succeeds:
                        runner.promote(patch_body, "fixture")
                    else:
                        with self.assertRaisesRegex(ShipError, "fixture failed"):
                            runner.promote(patch_body, "fixture")
                branches = git("branch", "--list", "ship/promote-*").splitlines()
                self.assertEqual(len(branches), 0 if succeeds else 1)
                self.assertEqual(
                    len(git("worktree", "list", "--porcelain").split("worktree ")) - 1,
                    1,
                )


class AwaitingReviewTest(unittest.TestCase):
    PULL = {
        "number": 7,
        "html_url": "https://git.rupan.dev/JEFF7712/homelab/pulls/7",
        # Forgejo 15 keeps reviewers here after they approve.
        "requested_reviewers": [{"login": "rupan"}],
    }

    def review(self, login: str, state: str, official: bool = True) -> dict:
        return {"user": {"login": login}, "state": state, "official": official}

    def test_open_code_owner_request_stops_the_merge(self) -> None:
        from scripts.agent.ship import awaiting_review

        message = awaiting_review(self.PULL, [self.review("rupan", "REQUEST_REVIEW")])
        assert message is not None
        self.assertIn("awaits review from rupan", message)
        self.assertIn(self.PULL["html_url"], message)

    def test_answered_request_allows_the_merge(self) -> None:
        from scripts.agent.ship import awaiting_review

        self.assertIsNone(
            awaiting_review(self.PULL, [self.review("rupan", "APPROVED")])
        )
        self.assertIsNone(awaiting_review(self.PULL, []))

    def test_unofficial_request_does_not_block(self) -> None:
        from scripts.agent.ship import awaiting_review

        self.assertIsNone(
            awaiting_review(
                self.PULL, [self.review("someone", "REQUEST_REVIEW", official=False)]
            )
        )


class PolicyVerdictTest(unittest.TestCase):
    HEAD = "b" * 40
    PULL = {"number": 9, "head": {"sha": HEAD}, "html_url": "https://x/pulls/9"}

    def comment(self, head: str, outcome: str) -> dict:
        return {
            "body": f"<!-- merge-policy head={head} outcome={outcome} -->\n- finding"
        }

    def run_policy(
        self,
        state: str,
        comments: list[dict],
        requests: list | None = None,
        states: list[str] | None = None,
        said: list | None = None,
    ) -> tuple[str, list]:
        from scripts.agent import ship

        calls: list = []

        class Forge:
            def call(self, method: str, path: str, body=None):
                calls.append((method, path, body))
                if path.startswith("/commits/"):
                    current = states.pop(0) if states else state
                    return {
                        "statuses": [
                            {"context": ship.POLICY_CONTEXT, "status": current}
                        ]
                    }
                if path.endswith("/comments"):
                    return comments
                return {}

        class Stub:
            forgejo = Forge()

            def merge_request(self, number: int, sha: str):
                calls.append(("APPROVALS", f"/api/merges/{number}", sha))
                current = requests.pop(0) if requests else None
                return None if current is None else {"url": "https://a/r/1", **current}

            def remaining(self) -> None:
                pass

            def say(self, message: str) -> None:
                (said if said is not None else []).append(message)

        try:
            ship.Shipper.wait_policy(Stub(), self.PULL)  # type: ignore[arg-type]
        except ship.ShipError as error:
            return str(error), calls
        return "passed", calls

    def test_success_returns_without_escalating(self) -> None:
        outcome, calls = self.run_policy("success", [])
        self.assertEqual(outcome, "passed")
        self.assertFalse(any("requested_reviewers" in path for _, path, _ in calls))

    def test_repairable_rejection_goes_back_to_the_agent(self) -> None:
        outcome, calls = self.run_policy(
            "failure", [self.comment(self.HEAD, "rejected")]
        )
        self.assertIn("1 rejected heads", outcome)
        self.assertFalse(any("requested_reviewers" in path for _, path, _ in calls))

    def test_authority_finding_escalates_immediately(self) -> None:
        outcome, calls = self.run_policy(
            "failure", [self.comment(self.HEAD, "escalated")]
        )
        self.assertIn("escalated to rupan", outcome)
        self.assertIn("approvals dashboard has no request", outcome)
        self.assertFalse(any("/reviews" in str(call) for call in calls))

    def test_exhausted_repairs_notify_the_operator(self) -> None:
        comments = [self.comment(c * 40, "rejected") for c in "cd"] + [
            self.comment(self.HEAD, "rejected")
        ]
        outcome, calls = self.run_policy("failure", comments)
        self.assertIn("escalated to rupan after 3 rejected heads", outcome)
        notes = [body for method, path, body in calls if method == "POST"]
        self.assertTrue(any("@rupan" in (body or {}).get("body", "") for body in notes))

    def test_escalated_head_waits_on_the_dashboard_until_approved(self) -> None:
        said: list = []
        with patch.object(ship.time, "sleep"):
            outcome, calls = self.run_policy(
                "success",
                [self.comment(self.HEAD, "escalated")],
                requests=[
                    {"state": "pending"},
                    {"state": "pending"},
                    {"state": "approved"},
                ],
                states=["failure", "failure", "failure", "success"],
                said=said,
            )
        self.assertEqual(outcome, "passed")
        links = [m for m in said if "needs operator approval at https://a/r/1" in m]
        self.assertEqual(len(links), 1, said)
        self.assertFalse(any("/reviews" in str(call) for call in calls))

    def test_a_declined_merge_stops_the_ship(self) -> None:
        with patch.object(ship.time, "sleep"):
            outcome, _ = self.run_policy(
                "failure",
                [self.comment(self.HEAD, "escalated")],
                requests=[{"state": "declined"}],
            )
        self.assertIn("merge approval declined on the approvals dashboard", outcome)

    def await_operator(
        self, states: list[str], requests: list, said: list
    ) -> list[str]:
        """Run await_operator; returns the statuses it read, in order."""
        read: list[str] = []

        class Forge:
            def call(self, method: str, path: str, body=None):
                if path == "/pulls/9":
                    return {"number": 9, "head": {"sha": PolicyVerdictTest.HEAD}}
                if path.startswith("/commits/"):
                    read.append(states.pop(0))
                    return {
                        "statuses": [
                            {"context": ship.POLICY_CONTEXT, "status": read[-1]}
                        ]
                    }
                raise AssertionError(path)

        class Stub:
            forgejo = Forge()
            lease = None

            def merge_request(self, number: int, sha: str):
                current = requests.pop(0) if requests else None
                return None if current is None else {"url": "https://a/r/1", **current}

            def remaining(self) -> None:
                # The wait must not hold the lease that remaining() renews.
                assert self.lease is None

            def say(self, message: str) -> None:
                said.append(message)

        with (
            patch.object(ship, "policy_required", return_value=True),
            patch.object(ship.time, "sleep"),
        ):
            ship.Shipper.await_operator(Stub(), 9)  # type: ignore[arg-type]
        return read

    def test_escalated_head_waits_for_the_passkey_before_queueing(self) -> None:
        said: list = []
        read = self.await_operator(
            ["pending", "failure", "failure", "failure"],
            [{"state": "pending"}, {"state": "pending"}, {"state": "approved"}],
            said,
        )
        self.assertEqual(read, ["pending", "failure", "failure", "failure"])
        waits = [m for m in said if "waiting before queueing" in m]
        self.assertEqual(len(waits), 1, said)

    def test_heads_without_a_pending_approval_queue_at_once(self) -> None:
        for states, requests in (
            (["success"], []),
            (["failure"], [None]),
            (["failure"], [{"state": "declined"}]),
            (["failure"], [{"state": "approved"}]),
        ):
            with self.subTest(states=states, requests=requests):
                said: list = []
                read = self.await_operator(list(states), list(requests), said)
                self.assertEqual(read, states)
                self.assertEqual(said, [])

    def test_policy_requirement_follows_branch_protection(self) -> None:
        from scripts.agent.ship import POLICY_CONTEXT, policy_required

        for contexts, expected in (([], False), ([POLICY_CONTEXT], True)):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "config/ci").mkdir(parents=True)
                (root / "config/ci/forgejo-protection.json").write_text(
                    json.dumps({"status_check_contexts": contexts})
                )
                self.assertEqual(policy_required(root), expected)


if __name__ == "__main__":
    unittest.main()
