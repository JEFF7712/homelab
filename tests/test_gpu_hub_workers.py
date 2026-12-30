from __future__ import annotations

import argparse
import contextlib
import io
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import test_gpu_hub as hub_tests
from tests.test_gpu_hub import FakeKubernetes, cli, cluster, hub_module


class Leases(hub_tests.HubCase):
    def test_removal_fences_results_and_waits_for_local_shutdown(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        spec = self.start(machine)
        self.lend(self.admin, "lab")
        self.sam.call("DELETE", "machines/sam-pc")
        self.refused(401, machine, "POST", "machine/poll", {})
        self.assertIsNone(self.hub.token_job(spec["token"]))
        self.now += 150
        self.hub.schedule()
        self.assertEqual(self.state(self.alex, job), "running")
        self.now += 151
        self.hub.schedule()
        self.assertEqual(self.state(self.alex, job), "queued")
        self.assertIsNone(self.hub.one("select 1 from machines where name='sam-pc'"))

    def test_expired_worker_cannot_revive_an_attempt_before_scheduler_tick(
        self,
    ) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        spec = self.start(machine)
        self.now += hub_module.LOST_AFTER + 1
        self.assertIsNone(self.hub.token_job(spec["token"]))
        answer = self.poll(machine, [{"id": job, "attempt": 1}])
        self.assertEqual(answer["stop"][0]["id"], job)
        self.assertIsNone(self.hub.token_job(spec["token"]))

    def test_legacy_helpers_and_active_replacement_are_refused(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        self.refused(426, machine, "POST", "machine/poll", {"version": "1"})
        self.submit(self.alex)
        self.start(machine)
        self.refused(
            409, self.sam, "POST", "machines", {"name": "sam-pc", "gpu_gib": 8}
        )

    def test_timeout_forces_failure_even_if_program_handles_term(self) -> None:
        self.hub.set_cluster_machines(
            [{"name": "node", "owner": "rupan", "gpu": "T600", "gpu_gib": 4}]
        )
        job = self.submit(self.alex, max_hours=0.01)
        api = FakeKubernetes()
        controller = cluster.Cluster(self.hub, api)
        controller.report_nodes()
        self.hub.schedule()
        controller.reconcile()
        (pod,) = api.pods.values()
        probe = pod["spec"]["containers"][0]["livenessProbe"]
        self.assertEqual(probe["terminationGracePeriodSeconds"], 30)
        self.hub.running(job, 1)
        worker = cli.Api(self.url, self.hub.job_token(job, 1))
        self.assertEqual(worker.call("POST", "lease")["seconds"], 36)
        self.now += 37
        self.assertEqual(worker.call("POST", "lease")["seconds"], 0)
        controller.finish(
            self.hub.one("select * from jobs where id=?", job), {}, {"exitCode": 0}
        )
        info = self.alex.call("GET", f"jobs/{job}")
        self.assertEqual((info["state"], info["exit_code"]), ("failed", 124))

    def test_node_error_isolated_and_log_cursor_survives_restart(self) -> None:
        self.hub.set_cluster_machines(
            [
                {"name": name, "owner": "rupan", "gpu": "T600", "gpu_gib": 4}
                for name in ("bad-node", "good-node")
            ]
        )
        job = self.submit(self.alex)
        api = FakeKubernetes()
        controller = cluster.Cluster(self.hub, api)
        original_call = api.call

        def call(method: str, path: str, body=None):
            if path.endswith("bad-node"):
                raise OSError("network error")
            return original_call(method, path, body)

        with mock.patch.object(api, "call", side_effect=call):
            controller.report_nodes()
        self.hub.schedule()
        controller.reconcile()
        (name,) = api.pods.keys()
        logs = b"2026-01-01T00:00:00.000000002Z a\n"
        with mock.patch.object(
            api,
            "open",
            side_effect=[
                contextlib.closing(io.BytesIO(logs)),
                contextlib.closing(
                    io.BytesIO(logs + b"2026-01-01T00:00:00.000000003Z b\n")
                ),
            ],
        ):
            controller._follow(job, name)
            cluster.Cluster(self.hub, api)._follow(job, name)
        self.assertEqual(self.hub.log_path(job).read_bytes(), b"a\nb\n")


class Lender(unittest.TestCase):
    def test_watchdog_stops_while_sender_is_blocked(self) -> None:
        attempt = cli.Attempt(
            mock.Mock(config={}), {"id": "abcdefgh", "attempt": 1, "token": "t"}
        )
        with (
            mock.patch.object(attempt.completed, "wait", side_effect=[False, True]),
            mock.patch.object(cli, "docker") as docker,
        ):
            attempt.watchdog()
        self.assertTrue(attempt.stopping.is_set())
        self.assertEqual(docker.call_args.args[:3], ("stop", "-t", "30"))

    def test_overnight_hours(self) -> None:
        hours = cli.lending_hours("22:00-06:00")
        for hour, expected in [
            (21, False),
            (22, True),
            (0, True),
            (5, True),
            (6, False),
        ]:
            now = time.strptime(f"{hour}:00", "%H:%M")
            self.assertEqual(cli.available(hours, now), expected)
        with self.assertRaises(argparse.ArgumentTypeError):
            cli.lending_hours("32:00-06:00")

    def test_upgrade_rolls_back_files_on_service_failure(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            (path / "drain").touch()
            (path / "current").write_text("draining")
            old = {"key": "machine"}
            (path / "config").write_text(json.dumps(old))
            (path / "app").write_text("old")
            (path / "unit").write_text("previous unit")
            with (
                mock.patch.multiple(
                    cli,
                    STATE=path,
                    HELPER_CONFIG=path / "config",
                    INSTALLED=path / "app",
                    UNIT=path / "unit",
                ),
                mock.patch.object(cli.sys, "stdin", io.StringIO("{}")),
                mock.patch.object(
                    subprocess,
                    "run",
                    side_effect=[
                        None,
                        None,
                        subprocess.CalledProcessError(1, "restart"),
                        None,
                        None,
                    ],
                ),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                cli.install(upgrade=True)
            self.assertEqual((path / "app").read_text(), "old")
            self.assertEqual((path / "unit").read_text(), "previous unit")
            self.assertEqual(json.loads((path / "config").read_text()), old)

    def test_remote_removal_failure_reports_recovery_command(self) -> None:
        with mock.patch.object(cli, "saved_api") as api:
            api.return_value.call.side_effect = cli.HubError(0, "offline")
            with self.assertRaisesRegex(cli.Failure, "unlend --name test-pc"):
                cli.main(["unlend", "--name", "test-pc"])
