import json
import time
from unittest import mock

from tests import test_gpu_hub as hub_tests
from tests.test_gpu_hub import IMAGE, cli, hub_module

# isort: split
import backup
import monitor


class PlatformTests(hub_tests.HubCase):
    def test_isolated_key_scope_expiry_and_attempts(self) -> None:
        other = self.submit(self.alex)
        key = self.alex.call(
            "POST", "keys", {"label": "runner", "scope": "isolated", "days": 1}
        )["key"]
        agent = cli.Api(self.url, key)
        prefix = agent.call("GET", "status")["me"]["prefix"]
        self.assertTrue(prefix.startswith("agents/"))
        self.write(agent, prefix + "/file")
        self.write(self.alex, "private/data")
        self.refused(403, agent, "GET", "files", query={"path": "private"})
        self.refused(
            403, agent, "POST", "jobs", {"image": IMAGE, "inputs": ["private"]}
        )
        self.refused(403, agent, "POST", "machines", {"name": "pc", "gpu_gib": 4})
        self.refused(403, agent, "DELETE", "machines/pc")
        self.refused(404, agent, "POST", f"jobs/{other}/rerun", {})
        self.refused(404, agent, "GET", f"jobs/{other}/attempts")
        self.refused(403, agent, "DELETE", f"jobs/{other}")
        job = self.submit(agent, inputs=[prefix])
        self.assertEqual(self.state(agent, job), "queued")
        self.assertTrue(
            self.alex.call("GET", "status")["me"]["keys"][-1]["last_used"]
            or any(
                k["last_used"] for k in self.alex.call("GET", "status")["me"]["keys"]
            )
        )
        self.now += 86400
        self.refused(401, agent, "GET", "status")

    def test_cluster_fit_and_stalled_loop(self) -> None:
        self.hub.set_cluster_machines(
            [dict(name="small", owner="sam", gpu="T600", gpu_gib=4)]
        )
        self.hub.db.execute(
            "update machines set last_seen=?,memory_gib=1.64", (self.now,)
        )
        forecast = self.alex.call("POST", "plan", {})["machines"][0]
        self.assertFalse(forecast["eligible"])
        job = self.submit(self.alex)
        self.assertIn(
            forecast["reason"], self.alex.call("GET", f"jobs/{job}/log")["reason"]
        )
        self.hub.last_reconcile = time.monotonic() - 125
        self.assertFalse(monitor.ready(self.hub))
        self.assertIn(
            b'gpu_pool_jobs{state="queued"} 1', monitor.metrics(self.hub, 1234)
        )
        self.assertIn(
            b"gpu_pool_reconcile_age_seconds", monitor.metrics(self.hub, 1234)
        )

    def test_arrays_atomic_dependencies_and_retries(self) -> None:
        parent = self.submit(self.alex)
        payload = {"image": IMAGE, "start": 4, "end": 6, "after": parent}
        with mock.patch.object(hub_module, "MAX_WAITING", 3):
            self.refused(429, self.alex, "POST", "arrays", payload)
        self.assertEqual(len(self.hub.all("select * from jobs")), 1)
        ids = self.alex.call("POST", "arrays", payload)["ids"]
        self.assertEqual(
            [
                json.loads(self.hub.one("select env from jobs where id=?", job)["env"])[
                    "GPU_POOL_INDEX"
                ]
                for job in ids
            ],
            ["4", "5", "6"],
        )
        self.lend(self.sam, "pc")
        self.hub.schedule()
        self.assertEqual(self.state(self.alex, parent), "starting")
        self.assertIn(parent, self.alex.call("GET", f"jobs/{ids[0]}/log")["reason"])
        self.hub.finish(parent, 1, 1, reason="bad input")
        self.hub.schedule()
        self.assertEqual(self.state(self.alex, ids[0]), "failed")
        self.assertEqual(
            self.alex.call("GET", f"jobs/{parent}/attempts")[0]["reason"], "bad input"
        )
        retry = self.alex.call("POST", f"jobs/{parent}/rerun", {})["id"]
        self.assertEqual(self.state(self.alex, retry), "queued")

    def test_backup_restores_data_without_reissuing_keys_or_work(self) -> None:
        self.write(self.alex, "inputs/data", b"restore check")
        job = self.submit(self.alex)
        archive = self.root / "archive"
        source = self.root / "data"
        backup.snapshot(source, archive, 1000000)
        dest = self.root / "restored"
        backup.restore(archive / "1000000.db", dest)
        h = hub_module.Hub(dest)
        self.addCleanup(h.db.close)
        self.assertIsNone(h.person(self.alex.key))
        self.assertEqual(
            h.one("select state from jobs where id=?", job)["state"], "failed"
        )
        self.assertEqual(h.list_files("alex", "inputs")[0]["size"], 13)
        with self.assertRaises(FileExistsError):
            backup.restore(archive / "1000000.db", dest)
        blob = h.one("select blob from entries")["blob"]
        (archive / blob).write_bytes(b"corrupt")
        with self.assertRaises(RuntimeError):
            backup.restore(archive / "1000000.db", self.root / "bad")
        self.assertFalse((self.root / "bad").exists())

    def test_dependent_job_receives_only_committed_output(self) -> None:
        machine = self.lend(self.sam, "pc")
        parent = self.submit(self.alex)
        path = f"jobs/{parent}"
        child = self.submit(self.alex, after=parent, inputs=[path])
        spec = self.start(machine)
        token = cli.Api(self.url, spec["token"])
        source = self.root / "source"
        source.mkdir()
        (source / "result").write_text("verified")
        cli.upload_tree(token, source, path, mirror=True, final=True)
        self.hub.finish(parent, 1, 0)
        run = self.start(machine)
        self.assertEqual(run["id"], child)
        destination = self.root / "download"
        cli.download_tree(cli.Api(self.url, run["token"]), path, destination)
        self.assertEqual((destination / path / "result").read_text(), "verified")

    def test_published_project_access_ends_on_removal(self) -> None:
        self.write(self.alex, "model/v1", b"version")
        self.alex.call("POST", "projects", {"name": "model", "members": ["sam"]})
        self.alex.call(
            "POST", "projects/model/share", {"path": "model", "label": "input"}
        )
        self.assertEqual(len(self.sam.call("GET", "projects")), 1)
        self.admin.call("DELETE", "people/sam")
        self.assertEqual(self.join("sam").call("GET", "projects"), [])

    def test_telemetry_is_optional_and_stale_readings_disappear(self) -> None:
        machine = self.lend(self.alex, "pc")
        self.poll(
            machine, telemetry={"power_w": 55, "temperature_c": 200, "arbitrary": True}
        )
        self.assertEqual(
            self.alex.call("GET", "status")["machines"][0]["telemetry"], {"power_w": 55}
        )
        self.assertIn(
            b'gpu_pool_lender_power_w{machine="pc"} 55', monitor.metrics(self.hub, 100)
        )
        self.now += 1000
        self.assertNotIn(b"gpu_pool_lender_power_w", monitor.metrics(self.hub, 100))

    def test_billing_stops_at_final_transfer(self) -> None:
        machine = self.lend(self.sam, "pc", 12)
        job = self.submit(self.alex)
        spec = self.start(machine)
        self.advance_running(machine, spec, 60)
        token = cli.Api(self.url, spec["token"])
        token.call("POST", "checkpoint", {"begin": True})
        self.advance_running(machine, spec, 120)
        self.assertAlmostEqual(self.hub.balances()["alex"], 0.2)
        token.call("POST", "checkpoint", {"files": {}, "final": True})
        self.hub.finish(job, 1, 0)
        self.assertAlmostEqual(self.hub.balances()["alex"], 0.2)

    def test_lease_probe_exits_on_sigterm(self) -> None:
        import signal

        with (
            mock.patch.object(cli.signal, "signal") as register,
            mock.patch.object(
                cli, "job_from_environment", side_effect=RuntimeError("test")
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "test"):
                cli.pod_lease()
        sig, handler = register.call_args.args
        self.assertEqual(sig, signal.SIGTERM)
        with self.assertRaises(SystemExit) as stopped:
            handler(sig, None)
        self.assertEqual(stopped.exception.code, 0)
