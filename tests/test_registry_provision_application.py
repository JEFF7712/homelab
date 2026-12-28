from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

from scripts.ci import policy
from scripts.registry import application_enrollment as enrollment
from scripts.registry import provision_application as app

REPO = "/api/repos/77"
NAME = "JEFF7712/biotech-media"
USER = "forgejo-residue"
NODE, PACKAGE, TOKEN = "fake-reader", "fake-package", "fake-agent"
OWNER = "fake-owner"
ORIGINAL = b"node:fake-hash\nmaintenance:other-hash\n"
PUBLISHER = "residue_registry_password"
COLLABORATOR = f"/repos/{NAME}/collaborators/homelab-agent"


class ApplicationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.users = self.root / "htpasswd"
        self.policy = self.root / "access-control.json"
        self.users.write_bytes(ORIGINAL)
        # Start before the first release: a published image records its own grant.
        lock = app.load_lock(app.ROOT / "registry/images.lock.json")
        lock["images"] = [
            image
            for image in lock["images"]
            if image["destination_repository"] != "apps/residue"
        ]
        self.enterContext(patch.object(app, "load_lock", return_value=lock))
        self.desired = app.render_access_control(lock)
        live = copy.deepcopy(self.desired)
        del live["repositories"]["apps/residue"]
        self.policy.write_text(json.dumps(live))
        self.repo: dict[str, Any] = {"id": 41, "full_name": NAME, "private": True}
        self.wp: dict[str, Any] = {
            "id": 77,
            "full_name": NAME,
            "forge_remote_id": "41",
            "active": False,
            "private": True,
            "visibility": "private",
        }
        self.direct: str | None = None
        self.grants: list[str] = []
        self.fail_activation = False
        self.fail_grant = False
        self.no_enrollment = False
        self.fail_removal = 0
        self.ignore_delete = False
        self.api: dict[str, Any] = {}
        self.writes: list[tuple[str, str]] = []
        self.commands: list[str] = []
        self.output = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.output))
        self.enterContext(contextlib.redirect_stderr(self.output))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "NIX_SSHOPTS": "-o StrictHostKeyChecking=yes",
                    "WOODPECKER_TOKEN": TOKEN,
                    "REGISTRY_READ_PASSWORD": NODE,
                    "SUPPLY_READ_PASSWORD": PACKAGE,
                },
            )
        )
        self.enterContext(patch.object(enrollment, "forge", self.forge))
        # Enrolled applications hold their real Woodpecker IDs, which differ from
        # the fixture's, so start every test before the source is enrolled.
        catalog = [
            entry
            for entry in enrollment.load_catalog(
                app.ROOT / "config/ci/applications.json"
            )
            if entry.repository != NAME
        ]
        self.enterContext(
            patch.object(enrollment, "load_catalog", return_value=catalog)
        )
        self.enterContext(
            patch.object(
                enrollment.oplock, "held", return_value=contextlib.nullcontext()
            )
        )
        self.mint = self.enterContext(
            patch.object(enrollment.forgejo_provision, "mint", return_value=OWNER)
        )
        self.revoke = self.enterContext(
            patch.object(enrollment.forgejo_provision, "owner_token")
        )
        for module in (app, enrollment):
            self.enterContext(patch.object(module, "request", self.request))
        self.enterContext(
            patch.object(
                app, "read_remote", lambda name: (self.root / name).read_bytes()
            )
        )
        self.login = self.enterContext(
            patch.object(app.Registry, "request", return_value=(200, {}, b""))
        )
        self.enterContext(patch.object(app.time, "sleep"))
        self.generate = self.enterContext(
            patch.object(
                app.secrets, "token_urlsafe", side_effect=["fake-first", "fake-next"]
            )
        )

        # Run the real staging, checksums, renames and rollback in a temporary
        # directory. The only local executables are htpasswd and the shell fixture.
        popen = subprocess.Popen

        def local(argv: list[str], **kwargs: Any) -> subprocess.Popen:
            self.commands.extend(argv)
            if argv[0] == "htpasswd":
                return popen(argv, **kwargs)
            self.assertEqual(
                argv[:-1],
                [
                    "ssh",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-T",
                    app.publisher.REGISTRY_HOST,
                ],
            )
            script = shlex.split(argv[-1])[-1].split("\n", 1)[1]
            fake = 'systemctl() { echo "$*" >> calls; }\n'
            return popen(["bash", "-c", fake + script], cwd=self.root, **kwargs)

        self.enterContext(patch.object(app.subprocess, "Popen", local))

    def forge(
        self,
        auth: str,
        method: str,
        path: str,
        permission: str | None = None,
        *,
        absent: bool = False,
    ) -> Any:
        # The CI source token cannot see application repositories, so every
        # Forgejo call must use the short-lived owner token.
        self.assertEqual(auth, OWNER)
        if path == f"/repos/{NAME}" and method == "GET":
            return self.repo
        if path == COLLABORATOR + "/permission":
            return {"permission": self.direct or "write"}
        self.assertEqual(path, COLLABORATOR)
        if method == "GET":
            return True if self.direct else None
        if method == "DELETE":
            self.grants.append("delete")
            if self.fail_removal:
                self.fail_removal -= 1
                raise RuntimeError(OWNER)
            if not self.ignore_delete:
                self.direct = None
        else:
            self.assertEqual(method, "PUT")
            assert permission
            self.grants.append(permission)
            self.direct = permission
            if permission == "admin" and self.fail_grant:
                raise RuntimeError(OWNER)

    def request(
        self,
        method: str,
        path: str,
        auth: str,
        body: Any = None,
        *,
        missing_ok: bool = False,
    ) -> Any:
        self.assertEqual(auth, TOKEN)
        if path == "/api/user":
            return {"login": "homelab-agent"}
        if path == "/api/repos/lookup/" + NAME:
            if self.no_enrollment and not self.wp["active"]:
                return None
            return self.wp
        if path == "/api/repos?forge_remote_id=41":
            self.assertEqual(self.direct, "admin")
            self.assertEqual(method, "POST")
            if self.fail_activation:
                raise RuntimeError(TOKEN)
            self.wp["active"] = True
            return self.wp
        self.assertNotEqual(self.direct, "admin")
        self.assertTrue(self.wp["active"])
        self.assertTrue(path.startswith(REPO + "/secrets"))
        if method == "GET":
            if path == REPO + "/secrets":
                return list(self.api) or None  # null when empty, as live
            if missing_ok and path not in self.api:
                return None
            return {**self.api[path], "value": ""}
        if method == "POST":
            self.assertEqual(path, REPO + "/secrets")
            path += "/" + body["name"]
            self.assertNotIn(path, self.api)
        else:
            self.assertEqual(method, "PATCH")
            self.assertIn(path, self.api)
        self.writes.append((method, body["name"]))
        self.api[path] = dict(body, repo_id=77)

    def assert_private(self, error: str = "") -> None:
        for secret in (
            NODE,
            PACKAGE,
            TOKEN,
            OWNER,
            "fake-first",
            "fake-next",
            "fake-hash",
            "$2y$",
        ):
            self.assertNotIn(
                secret, self.output.getvalue() + str(self.commands) + error
            )

    def test_activation_then_rerun_only_refreshes_readers(self) -> None:
        self.no_enrollment = True
        prior = self.policy.read_bytes()
        app.main()
        self.assertEqual(self.grants, ["admin", "delete"])
        self.assertIsNone(self.direct)
        self.assertIn(NAME, self.output.getvalue())
        self.assertIn("77", self.output.getvalue())
        self.assertEqual(
            self.writes,
            [
                ("POST", key)
                for key in (PUBLISHER, "registry_read_password", "supply_read_password")
            ],
        )
        for key, value in (
            (PUBLISHER, "fake-first"),
            ("registry_read_password", NODE),
            ("supply_read_password", PACKAGE),
        ):
            secret = self.api[f"{REPO}/secrets/{key}"]
            self.assertEqual(secret["events"], ["push"])
            self.assertEqual(secret["images"], [])
            self.assertEqual(secret["value"], value)
        self.assertEqual(json.loads(self.policy.read_bytes()), self.desired)
        self.assertTrue(self.users.read_bytes().startswith(ORIGINAL))
        self.assertEqual(self.users.read_text().count(USER + ":"), 1)
        (backup,) = self.root.glob("application-provision-*")
        self.assertEqual((backup / "htpasswd").read_bytes(), ORIGINAL)
        self.assertEqual((backup / "access-control.json").read_bytes(), prior)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        before = self.users.read_bytes()
        self.writes.clear()
        app.main()
        self.assertEqual(
            self.writes,
            [("PATCH", "registry_read_password"), ("PATCH", "supply_read_password")],
        )
        self.mint.assert_called_once()
        self.revoke.assert_called_once_with("revoke")
        self.generate.assert_called_once()
        self.assertEqual(self.users.read_bytes(), before)
        self.assertEqual((self.root / "calls").read_text().count("restart zot"), 1)
        self.assert_private()

    def test_two_publishers_share_one_restart(self) -> None:
        second = app.Application("other", "JEFF7712/other")
        first = app.declarations()[0]
        with (
            patch.dict(
                enrollment.RESERVED_FORGEJO_FIRST_PARTY, {"apps/other": second.source}
            ),
            patch.object(app, "declarations", return_value=[first, second]),
            patch.object(app, "enroll", return_value={first: 77, second: 78}),
            patch.object(app, "secret_names", return_value=set()),
            patch.object(app, "save_secret") as save,
        ):
            app.main()
        self.assertEqual(save.call_count, 6)
        self.assertEqual(self.login.call_count, 3)
        self.assertIn("forgejo-other:", self.users.read_text())
        self.assertIn(USER + ":", self.users.read_text())
        self.assertEqual((self.root / "calls").read_text().count("restart zot"), 1)
        self.assert_private()

    def test_missing_entry_rotates_existing_secret_and_keeps_direct_write(self) -> None:
        self.direct = "write"
        self.api[f"{REPO}/secrets/{PUBLISHER}"] = {
            "repo_id": 77,
            "name": PUBLISHER,
            "events": ["push"],
            "images": [],
        }
        app.main()
        self.assertEqual(self.grants, ["admin", "write"])
        self.assertEqual(self.direct, "write")
        self.assertIn(("PATCH", PUBLISHER), self.writes)

    def test_admin_grant_with_lost_response_still_restores_access(self) -> None:
        self.fail_grant = True
        with self.assertRaisesRegex(SystemExit, "Activation failed") as caught:
            app.main()
        self.assertEqual(self.grants, ["admin", "delete"])
        self.assertIsNone(self.direct)
        self.revoke.assert_called_once_with("revoke")
        self.assertFalse(self.commands or self.writes)
        self.assert_private(str(caught.exception))

    def test_persistent_removal_error_never_claims_success(self) -> None:
        self.fail_removal = 2
        with self.assertRaisesRegex(SystemExit, "CRITICAL.*admin removal") as caught:
            app.main()
        self.assertEqual(self.grants, ["admin", "delete", "delete"])
        self.revoke.assert_called_once_with("revoke")
        self.assertFalse(self.commands or self.writes)
        self.assert_private(str(caught.exception))

    def test_owner_revocation_error_is_redacted_and_fatal(self) -> None:
        self.revoke.side_effect = SystemExit(OWNER)
        with self.assertRaisesRegex(SystemExit, "revocation failed") as caught:
            app.main()
        self.assertIsNone(self.direct)
        self.assertFalse(self.commands or self.writes)
        self.assert_private(str(caught.exception))

    def test_secret_api_cannot_echo_secret_or_widen_events(self) -> None:
        with patch.object(app, "request", side_effect=RuntimeError(TOKEN + NODE)):
            with self.assertRaisesRegex(app.ProvisionError, "metadata") as caught:
                app.save_secret(TOKEN, 77, "registry_read_password", NODE, create=False)
            self.assert_private(str(caught.exception))
        wrong = {
            "name": PUBLISHER,
            "repo_id": 77,
            "events": ["push", "pull_request"],
            "images": [],
        }
        with (
            patch.object(app, "request", side_effect=[None, wrong]),
            self.assertRaisesRegex(app.ProvisionError, "metadata"),
        ):
            app.save_secret(TOKEN, 77, PUBLISHER, "fake-first", create=True)

    def test_activation_error_unwinds_admin_and_token(self) -> None:
        self.fail_activation = True
        with self.assertRaisesRegex(SystemExit, "Activation failed") as caught:
            app.main()
        self.assertEqual(self.grants, ["admin", "delete"])
        self.assertIsNone(self.direct)
        self.revoke.assert_called_once_with("revoke")
        self.assertFalse(self.commands or self.writes)
        self.assert_private(str(caught.exception))

    def test_removal_api_error_retries_verifies_and_fails_loudly(self) -> None:
        self.fail_removal = 1
        with self.assertRaisesRegex(SystemExit, "Admin removal API failed") as caught:
            app.main()
        self.assertEqual(self.grants, ["admin", "delete", "delete"])
        self.assertIsNone(self.direct)
        self.revoke.assert_called_once_with("revoke")
        self.assertFalse(self.commands or self.writes)
        self.assert_private(str(caught.exception))

    def test_silent_removal_failure_is_critical(self) -> None:
        self.ignore_delete = True
        with self.assertRaisesRegex(SystemExit, "CRITICAL.*admin removal"):
            app.main()
        self.revoke.assert_called_once_with("revoke")
        self.assertFalse(self.commands or self.writes)

    def test_undeclared_public_unknown_and_conflicting_sources_refused(self) -> None:
        with self.assertRaisesRegex(app.ProvisionError, "undeclared"):
            enrollment.activate(TOKEN, app.Application("other", NAME))
        for name in (
            "JEFF7712/missing",
            "other/biotech-media",
            "JEFF7712/homelab",
            "JEFF7712/../homelab",
        ):
            with (
                patch.dict(
                    enrollment.RESERVED_FORGEJO_FIRST_PARTY, {"apps/residue": name}
                ),
                self.assertRaises(SystemExit),
            ):
                app.main()
        for changes in ({"id": 1}, {"visibility": "public"}):
            with patch.dict(self.wp, changes), self.assertRaises(SystemExit):
                app.main()
        self.mint.assert_not_called()
        for record, changes in [
            (self.repo, {"private": False}),
            (self.repo, {"full_name": "other/repo"}),
            (self.wp, {"forge_remote_id": "22"}),
        ]:
            self.revoke.reset_mock()
            with patch.dict(record, changes), self.assertRaises(SystemExit):
                app.main()
            self.revoke.assert_called_once_with("revoke")
        self.assertFalse(self.commands or self.writes or self.grants)

    def test_scope_rejects_missing_extra_and_administrative_access(self) -> None:
        for change in ("admin", "other", "delete", "missing"):
            desired = copy.deepcopy(self.desired)
            writer = desired["repositories"]["apps/residue"]["policies"][1]
            if change == "admin":
                desired["adminPolicy"]["users"].append(USER)
            elif change == "other":
                desired["repositories"]["apps/**"]["policies"].append(writer)
            elif change == "delete":
                writer["actions"].append("delete")
            else:
                writer["actions"].remove("update")
            with self.subTest(change=change), self.assertRaises(app.ProvisionError):
                app.scope(desired, "residue")

    def test_drift_stops_before_activation(self) -> None:
        for target in ("apps/residue", "upstream/**", "adminPolicy"):
            live = copy.deepcopy(self.desired)
            rule = (
                live["adminPolicy"]
                if target == "adminPolicy"
                else live["repositories"][target]["policies"][0]
            )
            rule["users"].append("unexpected")
            self.policy.write_text(json.dumps(live))
            with self.assertRaises(SystemExit) as caught:
                app.main()
            self.assertIn(target, str(caught.exception))
        self.mint.assert_not_called()
        self.assertFalse(self.commands or self.writes or self.grants)

    def test_failed_login_restores_both_files_before_any_secret_write(self) -> None:
        old = self.policy.read_bytes()
        self.login.side_effect = [(200, {}, b"")] + [RuntimeError("fake-first")] * 30
        with self.assertRaisesRegex(SystemExit, "Restored") as caught:
            app.main()
        self.assertEqual(self.users.read_bytes(), ORIGINAL)
        self.assertEqual(self.policy.read_bytes(), old)
        self.assertEqual(self.writes, [])
        calls = (self.root / "calls").read_text().splitlines()
        self.assertEqual(calls.count("restart zot"), 2)
        self.assertEqual(calls[-1], "start zot-credentials.path")
        self.assert_private(str(caught.exception))

    def test_concurrent_edit_to_either_file_aborts_install(self) -> None:
        for path in (self.users, self.policy):
            old = self.users.read_bytes(), self.policy.read_bytes()
            path.write_bytes(b"concurrent")
            with self.assertRaisesRegex(app.ProvisionError, "concurrent"):
                app.install(old, (b"users", b"policy"), {USER: "fake-first"})
            self.assertEqual(path.read_bytes(), b"concurrent")
        self.assertNotIn("restart", (self.root / "calls").read_text())
        self.login.assert_not_called()


class CatalogTest(unittest.TestCase):
    def test_agent_deployment_renders_with_only_required_secrets(self) -> None:
        catalog = json.loads((app.ROOT / "config/ci/operations.json").read_text())
        target = "application-provision"
        op = catalog[target]
        self.assertTrue(op["agent"] and op["mutation"])
        self.assertFalse(op["automatic"])
        self.assertEqual(op["group"], "registry-platform")
        self.assertFalse(any(target in ops for ops in policy.SCHEDULES.values()))
        sha = "a" * 40
        pipeline = {
            "event": "deployment",
            "commit": sha,
            "ref": "refs/heads/main",
            "author": "homelab-agent",
            "deploy_to": target,
        }
        parent = {
            **pipeline,
            "event": "push",
            "status": "success",
            "number": 42,
            "finished": 100,
            "workflows": [{"name": policy.VALIDATION, "state": "success"}],
        }
        result = policy.configuration(
            {
                "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
                "pipeline": pipeline,
            },
            catalog,
            parent,
            sha,
            now=110,
            authority_changes=[],
        )
        workflow = yaml.safe_load(result["configs"][0]["data"])
        assert isinstance(workflow, dict)
        self.assertEqual(workflow["labels"]["tier"], "deploy")
        env = workflow["steps"][0]["environment"]
        self.assertEqual(
            {v["from_secret"] for v in env.values() if isinstance(v, dict)},
            {
                "registry_read_password",
                "supply_read_password",
                "woodpecker_token",
                "hosts_known",
                "fleet_deploy_ssh_key",
                "state_deploy_password",
                "state_ca_file",
                "forgejo_source_read_token",
            },
        )
