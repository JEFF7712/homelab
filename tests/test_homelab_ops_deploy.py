import importlib
import importlib.util
import itertools
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "gitops/homelab-ops"
with patch.dict(sys.modules), patch.object(sys, "path", [str(APP / "app"), *sys.path]):
    ops = importlib.import_module("operations")
spec = importlib.util.spec_from_file_location(
    "mcp_host_deploy", ROOT / "flake/modules/mcp_host_deploy.py"
)
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)

REV = "a" * 40
OTHER = "b" * 40
TARGET = "/nix/store/" + "c" * 32 + "-nixos-system-nas-01-27.05"
PREVIOUS = "/nix/store/" + "d" * 32 + "-nixos-system-nas-01-27.05"


def text(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


class DeployHostOperationTest(unittest.TestCase):
    def setUp(self) -> None:
        ops.writes.clear()
        self.args = {"host": "nas-01", "reason": "ship main"}

    def test_closed_arguments(self) -> None:
        self.assertEqual(
            ops.schema("deploy_host")["properties"]["host"]["enum"],
            ["adguard-netbird-01", "nas-01"],
        )
        self.assertEqual(ops.validate("deploy_host", self.args), "host")
        for bad in (
            {"host": "homelab-04"},
            {"host": "nas-01; id"},
            {"rev": "main"},
            {"rev": REV.upper()},
            {"path": TARGET},
            {"namespace": "x", "name": "y"},
            {"reason": " "},
            {"dry_run": False},
        ):
            with self.assertRaises(ops.Refused):
                ops.validate("deploy_host", {**self.args, **bad})
        self.assertEqual(
            ops.validate("deploy_host", {**self.args, "rev": REV, "dry_run": False}),
            "host",
        )

    def test_preview_runs_no_write(self) -> None:
        preview = {
            "rev": REV,
            "current": PREVIOUS,
            "target": TARGET,
            "changed": True,
            "diff": "openssh: 9.9 -> 10.0",
            "ignored": "x",
        }
        with (
            patch.object(ops, "deploy_ssh", return_value=preview) as ssh,
            patch.object(ops, "audit", return_value=True) as audit,
        ):
            result = ops.invoke("owner", "deploy_host", self.args)
        self.assertFalse(result["isError"])
        body = text(result)
        self.assertTrue(body["dry_run"])
        self.assertEqual(body["preview"]["rev"], REV)
        self.assertNotIn("ignored", body["preview"])
        ssh.assert_called_once_with("nas-01", "preview", 85)
        self.assertEqual(audit.call_args.args[0]["result"], "preview")
        self.assertEqual(ops.writes, [])

    def test_preview_refusal_is_an_error(self) -> None:
        with (
            patch.object(ops, "deploy_ssh", return_value={"error": "CI is pending"}),
            patch.object(ops, "audit", return_value=True),
        ):
            result = ops.invoke("owner", "deploy_host", self.args)
        self.assertTrue(result["isError"])
        self.assertIn("CI is pending", text(result)["error"])

    def run_apply(self, statuses: list[dict], audited: bool = True) -> tuple:
        calls = []

        def ssh(name: str, command: str, timeout: float) -> dict:
            calls.append(command)
            if command == "status":
                status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
                return {"time": 2**40, **status}
            return {}

        args = {**self.args, "rev": REV, "dry_run": False}
        with (
            patch.object(ops, "deploy_ssh", side_effect=ssh),
            patch.object(ops, "audit", return_value=audited),
            patch.object(ops.time, "sleep"),
        ):
            result = ops.invoke("owner", "deploy_host", args)
        return result, calls

    def test_apply_confirms_then_reports_switched(self) -> None:
        result, calls = self.run_apply(
            [
                {"phase": "idle"},
                {"phase": "activating", "rev": REV},
                {"phase": "awaiting-confirm", "rev": REV, "target": TARGET},
                {"phase": "switched", "rev": REV, "target": TARGET},
            ]
        )
        self.assertFalse(result["isError"])
        self.assertEqual(text(result)["outcome"]["phase"], "switched")
        self.assertIn("apply " + REV, calls)
        self.assertIn("confirm " + REV, calls)
        self.assertLess(calls.index("apply " + REV), calls.index("confirm " + REV))
        self.assertEqual(len(ops.writes), 1)

    def test_rollback_is_reported_as_an_error(self) -> None:
        result, calls = self.run_apply(
            [
                {"phase": "idle"},
                {"phase": "rolled-back", "rev": REV, "reason": "newly failed units"},
            ]
        )
        self.assertTrue(result["isError"])
        self.assertEqual(text(result)["outcome"]["phase"], "rolled-back")
        self.assertNotIn("confirm " + REV, calls)

    def test_resume_confirms_without_a_new_start(self) -> None:
        ops.reserve("deploy/nas-01")
        result, calls = self.run_apply(
            [
                {"phase": "awaiting-confirm", "rev": REV},
                {"phase": "awaiting-confirm", "rev": REV},
                {"phase": "switched", "rev": REV},
            ]
        )
        self.assertFalse(result["isError"])
        self.assertNotIn("apply " + REV, calls)
        self.assertIn("confirm " + REV, calls)

    def test_apply_needs_audit_and_respects_rate(self) -> None:
        result, calls = self.run_apply([{"phase": "idle"}], audited=False)
        self.assertTrue(result["isError"])
        self.assertEqual(calls, ["status"])
        result, calls = self.run_apply([{"phase": "idle"}])
        self.assertTrue(result["isError"])
        self.assertIn("rate limited", text(result)["error"])

    def test_stale_state_from_an_earlier_run_is_ignored(self) -> None:
        stale = {"phase": "rolled-back", "rev": REV, "time": 1}
        with (
            patch.object(ops, "deploy_ssh", return_value=stale),
            patch.object(ops.time, "sleep"),
            patch.object(ops.time, "monotonic", side_effect=[0, 0, 100]),
        ):
            status = ops.wait_phase("nas-01", REV, ops.DONE, 60, since=50)
        self.assertEqual(status, stale)
        with patch.object(ops, "deploy_ssh", return_value=stale) as ssh:
            ops.wait_phase("nas-01", REV, ops.DONE, 60, since=0)
        ssh.assert_called_once()

    def test_ssh_uses_the_deploy_account_and_fixed_commands(self) -> None:
        with patch.object(ops.subprocess, "run") as run:
            run.return_value.stdout = b'{"phase": "idle"}'
            self.assertEqual(ops.deploy_ssh("nas-01", "status", 10), {"phase": "idle"})
        argv = run.call_args.args[0]
        self.assertEqual(argv[-2:], ["mcp-deploy@10.0.30.20", "status"])
        self.assertIn("-oStrictHostKeyChecking=yes", argv)
        with patch.object(ops.subprocess, "run") as run:
            run.return_value.stdout = b"[]"
            with self.assertRaises(OSError):
                ops.deploy_ssh("nas-01", "status", 10)


class HostScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        base = Path(self.directory.name)
        (base / "requests").mkdir()
        (base / "state").mkdir()
        self.patches = [
            patch.object(host, "REQUESTS", str(base / "requests")),
            patch.object(host, "STATE", str(base / "state")),
            patch.object(host, "SETTLE_SECONDS", 0),
            patch.object(host, "CONFIRM_SECONDS", 0),
        ]
        for item in self.patches:
            item.start()
        self.base = base

    def tearDown(self) -> None:
        for item in self.patches:
            item.stop()
        self.directory.cleanup()

    def state(self) -> dict:
        return json.loads((self.base / "state/state.json").read_text())

    def test_dispatch_accepts_only_fixed_commands(self) -> None:
        for command in (
            "",
            "apply main",
            "apply " + REV + " ; id",
            "preview\n",
            "switch " + REV,
            "run",
            "apply " + TARGET,
        ):
            with patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": command}):
                with self.assertRaises(SystemExit) as exit_:
                    host.dispatch()
                self.assertEqual(exit_.exception.code, 64)

    def test_apply_writes_request_and_starts_one_unit(self) -> None:
        environment = {
            "SSH_ORIGINAL_COMMAND": "apply " + REV,
            "MCP_DEPLOY_SYSTEMCTL": "/bin/systemctl",
        }
        with (
            patch.dict(os.environ, environment),
            patch.object(host.os, "execv") as execv,
        ):
            host.dispatch()
        self.assertEqual(host.read_request("request"), REV)
        self.assertEqual(
            execv.call_args.args[1],
            [
                "sudo",
                "-n",
                "--",
                "/bin/systemctl",
                "--no-block",
                "start",
                "mcp-host-deploy.service",
            ],
        )

    def test_request_reader_ignores_links_and_garbage(self) -> None:
        secret = self.base / "secret"
        secret.write_text(REV)
        os.symlink(secret, self.base / "requests/request")
        self.assertIsNone(host.read_request("request"))
        (self.base / "requests/confirm").write_text("not a revision")
        self.assertIsNone(host.read_request("confirm"))

    def run_host(
        self, tip: str, switch_codes: list[int], failed: list[set], confirm: bool
    ) -> list:
        host.write_request("request", REV)
        switches = []

        def switch(system: str, action: str) -> int:
            switches.append((system, action))
            if confirm and action == "test" and system == TARGET:
                host.write_request("confirm", REV)
            return switch_codes.pop(0)

        with (
            patch.object(host, "preflight"),
            patch.object(host, "resolve", return_value=(tip, TARGET)),
            patch.object(host, "current", return_value=PREVIOUS),
            patch.object(host, "failed_units", side_effect=failed),
            patch.object(host, "switch", side_effect=switch),
            patch.object(host.subprocess, "run") as run,
            patch.object(host.time, "sleep"),
        ):
            host.CONFIRM_SECONDS = 5
            try:
                host.run()
            finally:
                host.CONFIRM_SECONDS = 0
        self.nix_env = run.call_args_list
        return switches

    def test_confirmed_deploy_becomes_the_boot_default(self) -> None:
        switches = self.run_host(REV, [0, 0], [set(), set()], confirm=True)
        self.assertEqual(switches, [(TARGET, "test"), (TARGET, "boot")])
        self.assertEqual(self.state()["phase"], "switched")
        self.assertIn("--set", self.nix_env[0].args[0])

    def test_unconfirmed_deploy_rolls_back(self) -> None:
        clock = itertools.count(0, 4)
        with patch.object(host.time, "time", side_effect=lambda: next(clock)):
            switches = self.run_host(REV, [0, 0], [set(), set()], confirm=False)
        self.assertEqual(switches, [(TARGET, "test"), (PREVIOUS, "test")])
        self.assertEqual(self.state()["phase"], "rolled-back")
        self.assertEqual(self.nix_env, [])

    def test_new_failed_unit_rolls_back(self) -> None:
        switches = self.run_host(REV, [0, 0], [set(), {"netbird.service"}], True)
        self.assertEqual(switches[-1], (PREVIOUS, "test"))
        self.assertIn("netbird.service", self.state()["reason"])

    def test_changed_or_unknown_data_layout_is_refused(self) -> None:
        def system(name: str, digest: str | None) -> str:
            mark = self.base / name / host.DATA_MARK
            mark.parent.mkdir(parents=True)
            if digest:
                mark.write_text(digest + "\n")
            return str(self.base / name)

        running = system("running", "a" * 64)
        host.check_data_layout(running, system("same", "a" * 64))
        with self.assertRaisesRegex(host.Refusal, "deploy-fleet"):
            host.check_data_layout(running, system("changed", "b" * 64))
        unknown = system("unknown", None)
        for pair in ((running, unknown), (unknown, running)):
            with self.assertRaisesRegex(host.Refusal, "missing"):
                host.check_data_layout(*pair)

    def test_main_moved_refuses_before_activation(self) -> None:
        switches = self.run_host(OTHER, [], [set()], confirm=True)
        self.assertEqual(switches, [])
        self.assertEqual(self.state()["phase"], "failed")
        self.assertIn("preview again", self.state()["reason"])


if __name__ == "__main__":
    unittest.main()
