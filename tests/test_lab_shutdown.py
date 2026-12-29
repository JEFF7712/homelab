import contextlib
import io
import json
import subprocess
import unittest
from unittest.mock import patch

from scripts import lab_shutdown

INVENTORY = json.loads(lab_shutdown.INVENTORY.read_text())
ADDRESSES = {name: host["ip"] for name, host in INVENTORY["hosts"].items()}


class LabShutdownTests(unittest.TestCase):
    def invoke(self, *args: str) -> tuple[int, str]:
        output = io.StringIO()
        with (
            patch("sys.argv", ["lab-shutdown", *args]),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            return lab_shutdown.main(), output.getvalue()

    def test_preview_is_offline_and_matches_the_scope(self) -> None:
        with patch.object(lab_shutdown, "run") as run:
            code, full = self.invoke("--plan")
            self.assertEqual(code, 0, full)
            code, rack = self.invoke("--plan", "--rack-only")
            self.assertEqual(code, 0, rack)
        run.assert_not_called()
        self.assertIn("homelab-04 (10.0.30.14)", full)
        self.assertIn("homelab-05 (10.0.30.15)", full)
        self.assertIn("Keep homelab-04 and homelab-05 powered on", rack)
        self.assertNotIn("10.0.30.14", rack)
        self.assertNotIn("10.0.30.15", rack)
        self.assertIn("Halt OPNsense", rack)

    def simulate_execution(
        self,
        *args: str,
        fail_drain: bool = False,
        wrong_cluster: bool = False,
        busy: bool = False,
    ) -> tuple[int, str, list[tuple[str, ...]]]:
        commands: list[tuple[str, ...]] = []

        def run(*command: str, capture: bool = False, timeout: int = 30) -> str:
            commands.append(command)
            if command[:3] == ("kubectl", "config", "view"):
                return (
                    "https://other-cluster"
                    if wrong_cluster
                    else INVENTORY["cluster_api"]
                )
            if command[:3] == ("kubectl", "get", "nodes"):
                return json.dumps(
                    {
                        "items": [
                            {
                                "metadata": {"name": name},
                                "spec": {"unschedulable": name == "homelab-05"},
                                "status": {
                                    "addresses": [
                                        {
                                            "type": "InternalIP",
                                            "address": ADDRESSES.get(
                                                name, "10.0.20.210"
                                            ),
                                        }
                                    ]
                                },
                            }
                            for name in (*lab_shutdown.NODES, "sam-pc")
                        ],
                    }
                )
            if command[:2] == ("kubectl", "drain") and fail_drain:
                raise subprocess.CalledProcessError(1, command)
            if command[0] == "ssh":
                name = next(
                    name
                    for name, address in ADDRESSES.items()
                    if f"rupan@{address}" in command
                )
                if command[-1] == "hostname":
                    return name
                if " show " in command[-1]:
                    state = "active" if busy else "inactive"
                    return "\n\n".join(
                        f"Id={unit}\nActiveState={state}"
                        for unit in lab_shutdown.BACKUP_UNITS[name]
                    )
            return ""

        with (
            patch.object(lab_shutdown.sys.stdin, "isatty", return_value=True),
            patch("builtins.input", return_value="yes"),
            patch.object(lab_shutdown, "run", side_effect=run),
        ):
            code, output = self.invoke("--execute", *args)
        return code, output, commands

    def test_both_modes_drain_all_nodes_before_poweroff(self) -> None:
        for args, compute in (
            ((), lab_shutdown.NODES),
            (("--rack-only",), lab_shutdown.CONTROL_PLANE),
        ):
            with self.subTest(args=args):
                code, output, commands = self.simulate_execution(*args)
                self.assertEqual(code, 0, output)
                mutations = [
                    command
                    for command in commands
                    if command[:2] in (("kubectl", "cordon"), ("kubectl", "drain"))
                    or command[-1].startswith("sudo -n -- ")
                ]
                self.assertEqual(
                    mutations[0], ("kubectl", "cordon", *lab_shutdown.NODES)
                )
                for command, group in zip(
                    mutations[1:3],
                    (lab_shutdown.WORKERS, lab_shutdown.CONTROL_PLANE),
                    strict=True,
                ):
                    self.assertEqual(
                        command[: 2 + len(group)], ("kubectl", "drain", *group)
                    )
                    self.assertIn("--disable-eviction", command)
                    self.assertNotIn("--force", command)
                self.assertEqual(
                    [command[-2] for command in mutations[3:]],
                    [
                        f"rupan@{ADDRESSES[name]}"
                        for name in (*compute, *lab_shutdown.DEPENDENCIES)
                    ],
                )
                recovery = next(
                    line for line in output.splitlines() if "kubectl uncordon" in line
                )
                self.assertNotIn("homelab-05", recovery)

    def test_failed_drain_keeps_every_host_up(self) -> None:
        code, output, commands = self.simulate_execution("--rack-only", fail_drain=True)
        self.assertEqual(code, 1)
        self.assertIn("Shutdown stopped", output)
        self.assertNotIn("Requesting poweroff", output)
        self.assertFalse(
            any(command[-1].startswith("sudo -n -- ") for command in commands)
        )

    def test_wrong_context_and_active_backups_stop_before_cordoning(self) -> None:
        for problem in ("wrong_cluster", "busy"):
            with self.subTest(problem=problem):
                code, output, commands = self.simulate_execution(
                    "--rack-only", **{problem: True}
                )
                self.assertEqual(code, 1, output)
                self.assertFalse(
                    any(command[:2] == ("kubectl", "cordon") for command in commands)
                )


if __name__ == "__main__":
    unittest.main()
