import json
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts import forgejo_provision

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config/forgejo/organization.json").read_text())
SPEC = {"private": False, "default_branch": "main", "github_mirror": "JEFF7712/demo"}
DECLARED = {"organization": "JEFF7712", "teams": {}, "repositories": {"demo": SPEC}}


class FakeForgejo:
    """An in-memory organization answering the endpoints the reconciler uses."""

    def __init__(self) -> None:
        self.repos: dict[str, dict[str, Any]] = {}
        self.mirrors: dict[str, list[dict[str, Any]]] = {}
        self.admins: dict[str, set[str]] = {}
        self.synced: list[str] = []
        self.writes: list[tuple[str, str]] = []

    def call(
        self, method: str, path: str, body: Any = None, *, absent: bool = False
    ) -> Any:
        path = path.split("?")[0]
        if method != "GET":
            self.writes.append((method, path))
        if path == "/orgs/JEFF7712/teams":
            return []
        if method == "POST" and path == "/orgs/JEFF7712/repos":
            self.repos[body["name"]] = {
                "private": body["private"],
                "default_branch": body["default_branch"],
                "empty": True,
            }
            return {"id": 7}
        parts = path.split("/")
        repo = self.repos.get(parts[3])
        if repo is None:
            if absent:
                return None
            raise SystemExit(f"{method} {path}: HTTP 404")
        name, rest = parts[3], "/".join(parts[4:])
        if rest == "" and method == "GET":
            return dict(repo)
        if rest == "" and method == "PATCH":
            repo.update(body)
            return repo
        if rest == "push_mirrors" and method == "GET":
            return list(self.mirrors.get(name, []))
        if rest == "push_mirrors" and method == "POST":
            mirror = {
                "remote_address": body["remote_address"],
                "public_key": "ssh-ed25519 KEY",
            }
            self.mirrors.setdefault(name, []).append(mirror)
            return mirror
        if rest == "push_mirrors-sync":
            self.synced.append(name)
            return None
        if rest.startswith("collaborators/") and rest.endswith("/permission"):
            user = parts[5]
            return {
                "permission": "admin"
                if user in self.admins.get(name, set())
                else "read"
            }
        if rest.startswith("collaborators/") and method == "PUT":
            self.admins.setdefault(name, set()).add(parts[5])
            return None
        raise AssertionError(f"unexpected {method} {path}")


class PlanTest(unittest.TestCase):
    def test_a_missing_repository_is_created_mirrored_and_monitored(self) -> None:
        changes = forgejo_provision.plan_repository(
            "JEFF7712", "demo", SPEC, None, [], None
        )
        self.assertEqual(
            [(method, path) for method, path, _, _ in changes],
            [
                ("POST", "/orgs/JEFF7712/repos"),
                ("POST", "/repos/JEFF7712/demo/push_mirrors"),
                ("PUT", "/repos/JEFF7712/demo/collaborators/repo-monitor"),
            ],
        )
        mirror = changes[1][3]
        self.assertEqual(mirror["remote_address"], "git@github.com:JEFF7712/demo.git")
        self.assertTrue(mirror["use_ssh"])
        self.assertTrue(mirror["sync_on_commit"])
        self.assertFalse(changes[0][3]["auto_init"])

    def test_an_existing_mirror_to_the_target_is_kept_whatever_its_scheme(self) -> None:
        live = {"private": False, "default_branch": "main"}
        for address in (
            "https://github.com/JEFF7712/Demo.git",
            "git@github.com:jeff7712/demo.git",
            "ssh://git@github.com/JEFF7712/demo",
        ):
            mirrors = [{"remote_address": address}]
            self.assertEqual(
                forgejo_provision.plan_repository(
                    "JEFF7712", "demo", SPEC, live, mirrors, "admin"
                ),
                [],
                address,
            )

    def test_a_mirror_to_another_target_does_not_count(self) -> None:
        live = {"private": False, "default_branch": "main"}
        mirrors = [{"remote_address": "git@github.com:JEFF7712/demo-old.git"}]
        changes = forgejo_provision.plan_repository(
            "JEFF7712", "demo", SPEC, live, mirrors, "admin"
        )
        self.assertEqual(
            [c[2] for c in changes], ["mirror JEFF7712/demo to JEFF7712/demo"]
        )

    def test_visibility_and_branch_drift_is_corrected(self) -> None:
        live = {"private": True, "default_branch": "master"}
        changes = forgejo_provision.plan_repository(
            "JEFF7712", "demo", SPEC, live, [], "admin"
        )
        self.assertEqual(changes[0][:2], ("PATCH", "/repos/JEFF7712/demo"))
        self.assertEqual(changes[0][3], {"private": False, "default_branch": "main"})

    def test_a_repository_without_a_mirror_needs_no_monitor_admin(self) -> None:
        spec = {"private": True, "default_branch": "main"}
        self.assertEqual(
            forgejo_provision.plan_repository("JEFF7712", "demo", spec, None, [], None)[
                1:
            ],
            [],
        )


class ApplyTest(unittest.TestCase):
    def test_apply_converges_and_reports_the_mirror_key(self) -> None:
        forgejo = FakeForgejo()
        lines: list[str] = []
        forgejo_provision.apply(forgejo, DECLARED, lines.append)
        self.assertEqual(forgejo.repos["demo"]["default_branch"], "main")
        self.assertEqual(forgejo.admins["demo"], {"repo-monitor"})
        self.assertIn(
            "mirror JEFF7712/demo -> JEFF7712/demo key: ssh-ed25519 KEY", lines
        )
        # An empty repository has nothing to push yet.
        self.assertEqual(forgejo.synced, [])
        self.assertEqual(forgejo_provision.plan(forgejo, DECLARED), [])

    def test_a_second_run_only_requests_a_sync(self) -> None:
        forgejo = FakeForgejo()
        forgejo_provision.apply(forgejo, DECLARED, lambda line: None)
        forgejo.repos["demo"]["empty"] = False
        forgejo.writes.clear()
        forgejo_provision.apply(forgejo, DECLARED, lambda line: None)
        self.assertEqual(
            forgejo.writes, [("POST", "/repos/JEFF7712/demo/push_mirrors-sync")]
        )

    def test_undeclared_repositories_are_never_read_or_written(self) -> None:
        forgejo = FakeForgejo()
        forgejo.repos["other"] = {
            "private": True,
            "default_branch": "main",
            "empty": False,
        }
        forgejo_provision.apply(forgejo, DECLARED, lambda line: None)
        self.assertNotIn("other", forgejo.mirrors)
        self.assertNotIn("other", forgejo.synced)
        self.assertNotIn("other", forgejo.admins)


class TokenTest(unittest.TestCase):
    def run_main(
        self, outputs: dict[str, subprocess.CompletedProcess[str]]
    ) -> list[str]:
        commands: list[str] = []

        def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            command = argv[-1].split()[-1]
            commands.append(command)
            return outputs[command]

        with (
            patch.object(forgejo_provision.subprocess, "run", side_effect=run),
            patch.object(forgejo_provision, "plan", return_value=[]),
        ):
            try:
                forgejo_provision.main(["plan"])
            except SystemExit:
                pass
        return commands

    def test_the_owner_token_is_revoked_even_when_minting_fails(self) -> None:
        ok = subprocess.CompletedProcess([], 0, "", "")
        bad = subprocess.CompletedProcess([], 0, "warning only\n", "")
        self.assertEqual(self.run_main({"mint": bad, "revoke": ok}), ["mint", "revoke"])

    def test_a_minted_token_is_used_then_revoked(self) -> None:
        ok = subprocess.CompletedProcess([], 0, "", "")
        token = subprocess.CompletedProcess([], 0, "a" * 40 + "\n", "")
        self.assertEqual(
            self.run_main({"mint": token, "revoke": ok}), ["mint", "revoke"]
        )

    def test_mint_rejects_output_that_is_not_a_token(self) -> None:
        with (
            patch.object(forgejo_provision, "owner_token", return_value="oops\n"),
            self.assertRaisesRegex(SystemExit, "no token"),
        ):
            forgejo_provision.mint()


class ConfigTest(unittest.TestCase):
    def test_declared_mirrors_are_watched_by_repo_monitor(self) -> None:
        projects = json.loads((ROOT / "config/ci/projects.json").read_text())
        watched = {
            project["forgejo_repo"]: project["github_repo"]
            for project in projects["projects"]
            if project.get("github_mirror")
        }
        for name, spec in CONFIG["repositories"].items():
            if spec.get("github_mirror"):
                self.assertEqual(watched.get(f"JEFF7712/{name}"), spec["github_mirror"])

    def test_the_operation_is_an_agent_mutation_on_nas_01(self) -> None:
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        operation = catalog["forgejo-provision"]
        self.assertTrue(operation["agent"])
        self.assertTrue(operation["mutation"])
        self.assertFalse(operation["automatic"])
        self.assertEqual(
            operation["commands"][-1], "python -m scripts.forgejo_provision apply"
        )
        self.assertEqual(forgejo_provision.NAS_HOST.split("@")[1], "10.0.30.20")


if __name__ == "__main__":
    unittest.main()
