from __future__ import annotations

import contextlib
import copy
import io
import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.registry import provision_application as app

REPO = "/api/repos/77"
NAME = "JEFF7712/biotech-media"
USER = "forgejo-residue"
NODE, PACKAGE, ADMIN = "fake-reader", "fake-package", "fake-admin"
ORIGINAL = b"node:fake-hash\nmaintenance:other-hash\n"


class ApplicationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.users = self.root / "htpasswd"
        self.policy = self.root / "access-control.json"
        self.users.write_bytes(ORIGINAL)
        self.desired = app.render_access_control(
            app.load_lock(app.ROOT / "registry/images.lock.json")
        )
        live = copy.deepcopy(self.desired)
        del live["repositories"]["apps/residue"]
        self.policy.write_text(json.dumps(live))
        self.api: dict[str, Any] = {
            "/api/user": {"admin": True},
            app.PLATFORM: {"full_name": app.REPOSITORY_NAME},
            app.HTPASSWD: {
                "repo_id": 1,
                "name": "registry_htpasswd_file",
                "events": ["deployment", "cron"],
                "images": ["trusted"],
            },
            REPO: {"id": 77, "full_name": NAME, "active": True},
            REPO + "/secrets": [],
        }
        self.fail_key = ""
        self.wrong_events = False
        self.writes: list[tuple[str, str]] = []
        self.commands: list[str] = []
        self.output = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.output))
        self.enterContext(contextlib.redirect_stderr(self.output))
        self.enterContext(patch.object(app, "token", return_value=ADMIN))
        self.enterContext(patch.object(app, "request", self.request))
        self.enterContext(
            patch.object(
                app.publisher,
                "remote",
                lambda cmd: (self.root / Path(cmd).name).read_bytes(),
            )
        )
        self.login = self.enterContext(
            patch.object(app.Registry, "request", return_value=(200, {}, b""))
        )
        self.enterContext(patch.object(app.time, "sleep"))
        self.enterContext(
            patch.object(
                app.secrets, "token_urlsafe", side_effect=["fake-first", "fake-next"]
            )
        )
        self.confirm = self.enterContext(patch("builtins.input", return_value=NAME))
        self.prompt = self.enterContext(
            patch.object(app.getpass, "getpass", side_effect=[NODE, PACKAGE] * 2)
        )

        # Exercise the real staging, checksums, renames, rollback and stdin
        # handshake in a temporary directory. Only htpasswd and bash run locally.
        popen = subprocess.Popen

        def local(argv: list[str], **kwargs: Any) -> subprocess.Popen:
            self.commands.extend(argv)
            if argv[0] == "htpasswd":
                return popen(argv, **kwargs)
            self.assertEqual(argv[:3], ["ssh", "-T", app.publisher.REGISTRY_HOST])
            script = shlex.split(argv[-1])[-1].split("\n", 1)[1]
            fake = 'systemctl() { echo "$*" >> calls; }\n'
            return popen(["bash", "-c", fake + script], cwd=self.root, **kwargs)

        self.enterContext(patch.object(app.subprocess, "Popen", local))

    def request(
        self,
        method: str,
        path: str,
        auth: str,
        body: Any = None,
        *,
        missing_ok: bool = False,
    ) -> Any:
        self.assertEqual(auth, ADMIN)
        if method == "GET":
            if missing_ok and path not in self.api:
                return None
            return self.api[path]
        if body["name"] == self.fail_key:
            raise RuntimeError(str(body) + auth)
        self.writes.append((method, path))
        if method == "POST":
            self.assertEqual(path, REPO + "/secrets")
            path += "/" + body["name"]
            self.assertNotIn(path, self.api)
        else:
            self.assertEqual(method, "PATCH")
            self.assertIn(path, self.api)
        self.api[path] = dict(body, repo_id=int(path.split("/")[3]))
        if self.wrong_events and path.startswith(REPO):
            self.api[path]["events"] = ["push", "pull_request"]

    def assert_private(self, error: str = "") -> None:
        for secret in (
            NODE,
            PACKAGE,
            ADMIN,
            "fake-first",
            "fake-next",
            "fake-hash",
            "$2y$",
        ):
            self.assertNotIn(
                secret, self.output.getvalue() + str(self.commands) + error
            )

    def test_scope_requires_exact_writer_without_other_grants(self) -> None:
        self.assertEqual(app.scope(self.desired, "residue"), USER)
        self.assertEqual(app.scope(self.desired, "pulse-site"), "forgejo-pulse-site")
        for project in ("unknown", "song-timeline", "residue/other"):
            with self.assertRaises(app.ProvisionError):
                app.scope(self.desired, project)
        for change in ("admin", "other", "delete", "missing"):
            policy = copy.deepcopy(self.desired)
            writer = policy["repositories"]["apps/residue"]["policies"][1]
            if change == "admin":
                policy["adminPolicy"]["users"].append(USER)
            elif change == "other":
                policy["repositories"]["apps/**"]["policies"].append(writer)
            elif change == "delete":
                writer["actions"].append("delete")
            else:
                writer["actions"].remove("update")
            with self.subTest(change=change), self.assertRaises(app.ProvisionError):
                app.scope(policy, "residue")

    def test_declines_drift_even_in_target_or_admin(self) -> None:
        for target in ("apps/residue", "upstream/**", "adminPolicy"):
            live = copy.deepcopy(self.desired)
            rule = (
                live["adminPolicy"]
                if target == "adminPolicy"
                else live["repositories"][target]["policies"][0]
            )
            rule["users"].append("unexpected")
            self.policy.write_text(json.dumps(live))
            with (
                self.subTest(target=target),
                self.assertRaisesRegex(app.ProvisionError, "declined"),
            ):
                app.provision("residue", 77)
            self.assertIn(target, self.output.getvalue())
            self.assertIn("unexpected", self.output.getvalue())
        self.assertFalse(self.commands or self.writes)
        self.prompt.assert_not_called()

    def test_create_then_rotate_once_per_run(self) -> None:
        for method, password in (("POST", "fake-first"), ("PATCH", "fake-next")):
            old = self.users.read_bytes(), self.policy.read_bytes()
            self.writes.clear()
            app.provision("residue", 77)
            self.assertEqual(self.writes[0], ("PATCH", app.HTPASSWD))
            self.assertEqual([verb for verb, _ in self.writes[1:]], [method] * 3)
            meta = self.api[app.HTPASSWD]
            self.assertEqual(meta["events"], ["deployment", "cron"])
            self.assertEqual(meta["images"], ["trusted"])
            self.assertEqual(self.users.read_text(), meta["value"])
            self.assertTrue(self.users.read_bytes().startswith(ORIGINAL))
            self.assertEqual(self.users.read_text().count(USER + ":"), 1)
            self.assertEqual(json.loads(self.policy.read_bytes()), self.desired)
            for name, value in (
                ("residue_registry_password", password),
                ("registry_read_password", NODE),
                ("supply_read_password", PACKAGE),
            ):
                secret = self.api[REPO + "/secrets/" + name]
                self.assertEqual(secret["value"], value)
                self.assertEqual(secret["events"], ["push"])
                self.assertEqual(secret["images"], [])
            backup = max(self.root.glob("application-provision-*"))
            self.assertIn(backup.name, self.output.getvalue())
            self.assertEqual((backup / "htpasswd").read_bytes(), old[0])
            self.assertEqual((backup / "access-control.json").read_bytes(), old[1])
            self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
            for path in (self.users, self.policy):
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assert_private()
        self.assertEqual(self.confirm.call_count, 2)
        self.assertEqual((self.root / "calls").read_text().count("restart zot"), 2)
        self.assertIn(NAME, self.output.getvalue())

    def test_no_writes_on_bad_input_or_inactive_repository(self) -> None:
        self.api[REPO]["active"] = False
        with self.assertRaisesRegex(app.ProvisionError, "Activate"):
            app.provision("residue", 77)
        self.api[REPO]["active"] = True
        self.prompt.side_effect = [NODE, "", NODE, PACKAGE]
        with self.assertRaisesRegex(app.ProvisionError, "required"):
            app.provision("residue", 77)
        self.login.side_effect = RuntimeError(NODE)
        with self.assertRaisesRegex(app.ProvisionError, "node password") as caught:
            app.provision("residue", 77)
        self.assertFalse(self.writes or self.commands)
        self.assert_private(str(caught.exception))

    def test_verification_failure_restores_both_files_before_any_secret_write(
        self,
    ) -> None:
        old = self.policy.read_bytes()
        self.login.side_effect = [(200, {}, b"")] + [RuntimeError("fake-first")] * 30
        with self.assertRaisesRegex(app.ProvisionError, "Restored") as caught:
            app.provision("residue", 77)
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
                app.install(old, (b"users", b"policy"), USER, "fake-first")
            self.assertEqual(path.read_bytes(), b"concurrent")
        self.assertNotIn("restart", (self.root / "calls").read_text())
        self.login.assert_not_called()

    def test_read_access_and_confirmation_required_even_for_empty_repo(self) -> None:
        self.api[REPO + "/secrets"] = None
        with self.assertRaisesRegex(app.ProvisionError, "list"):
            app.provision("residue", 77)
        self.api[REPO + "/secrets"] = []
        self.confirm.return_value = "wrong/repository"
        with self.assertRaisesRegex(app.ProvisionError, "confirmation"):
            app.provision("residue", 77)
        self.prompt.assert_not_called()
        self.assertFalse(self.commands or self.writes)

    def test_retry_after_partial_update_redacts_errors_and_fills_missing_secrets(
        self,
    ) -> None:
        self.fail_key = "registry_read_password"
        with self.assertRaisesRegex(app.ProvisionError, self.fail_key) as caught:
            app.provision("residue", 77)
        self.assert_private(str(caught.exception))
        self.fail_key = ""
        self.writes.clear()
        app.provision("residue", 77)
        self.assertEqual(
            [verb for verb, _ in self.writes], ["PATCH", "PATCH", "POST", "POST"]
        )
        self.assertEqual(
            self.api[REPO + "/secrets/residue_registry_password"]["value"], "fake-next"
        )

    def test_rejects_broader_events_on_readback(self) -> None:
        self.wrong_events = True
        with self.assertRaisesRegex(app.ProvisionError, "residue_registry_password"):
            app.provision("residue", 77)
        self.assertEqual(len(self.writes), 2)

    def test_protects_homelab_and_enrolled_node_test_repositories(self) -> None:
        with self.assertRaises(app.ProvisionError):
            app.provision("residue", 1)
        self.api[REPO]["full_name"] = "JEFF7712/homelab"
        with self.assertRaises(app.ProvisionError):
            app.provision("residue", 77)
        self.api["/api/repos/4"] = {
            "id": 4,
            "full_name": "JEFF7712/rupan-dev",
            "active": True,
        }
        with self.assertRaisesRegex(app.ProvisionError, "node_test"):
            app.provision("rupan-dev", 4)
        self.assertFalse(self.commands or self.writes)
