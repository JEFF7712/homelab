import contextlib
import io
import os
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from unittest import mock

APP = Path(__file__).resolve().parents[1] / "gitops/gpu-hub/app"
sys.path.insert(0, str(APP))

import cluster  # noqa: E402
import gpu_pool_cli as cli  # noqa: E402
import hub as hub_module  # noqa: E402

IMAGE = "docker.io/library/python:3.13"


class HubCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.now = 1_000_000.0
        self.hub = hub_module.Hub(self.root / "data", clock=lambda: self.now)
        self.addCleanup(self.hub.db.close)
        handler = hub_module.make_handler(self.hub, hub_module.Throttle(limit=5))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.admin = self.join("rupan", admin=True, can_high=True)
        self.alex = self.join("alex")
        self.sam = self.join("sam")

    def join(self, name: str, **settings) -> cli.Api:
        code = self.hub.invite(name, **settings).partition("#join=")[2]
        key = cli.Api(self.url, "").call("POST", "join", {"code": code})["key"]
        return cli.Api(self.url, key)

    def refused(self, status: int, api: cli.Api, *args, **kwargs) -> None:
        with self.assertRaises(cli.HubError) as caught:
            api.call(*args, **kwargs)
        self.assertEqual(caught.exception.status, status, caught.exception)

    def lend(self, api: cli.Api, name: str, gib: int = 12) -> cli.Api:
        body = {"name": name, "gpu": "RTX 4070", "gpu_gib": gib}
        machine = cli.Api(self.url, api.call("POST", "machines", body)["key"])
        self.poll(machine)
        return machine

    def poll(self, machine: cli.Api, jobs=(), **extra) -> dict:
        body = {"memory_gib": 12, "version": cli.VERSION, "jobs": list(jobs), **extra}
        return machine.call("POST", "machine/poll", body, query={"wait": 0})

    def advance_running(self, machine: cli.Api, spec: dict, seconds: int) -> None:
        while seconds:
            step = min(seconds, 60)
            self.now += step
            self.poll(machine, [{"id": spec["id"], "attempt": spec["attempt"]}])
            seconds -= step

    def submit(self, api: cli.Api, **extra) -> str:
        return api.call("POST", "jobs", {"image": IMAGE, **extra})["id"]

    def start(self, machine: cli.Api) -> dict:
        self.hub.schedule()
        spec = self.poll(machine)["start"][0]
        machine.call(
            "POST",
            f"machine/jobs/{spec['id']}/running",
            {},
            query={"attempt": spec["attempt"]},
        )
        return spec

    def state(self, api: cli.Api, job: str) -> str:
        return api.call("GET", f"jobs/{job}")["state"]

    def write(self, api: cli.Api, path: str, data: bytes = b"x") -> None:
        query = {"path": path, "total": len(data)}
        api.call("PUT", "files/content", query=query, data=data)


class AccessTests(HubCase):
    def test_machine_profiles(self) -> None:
        machine = self.lend(self.sam, "portable")
        self.poll(machine, profile="laptop")
        self.assertEqual(self.hub.machines(self.now)[0].profile, "laptop")
        self.assertEqual(
            self.admin.call("GET", "status")["machines"][0]["profile"], "laptop"
        )
        self.refused(
            400,
            machine,
            "POST",
            "machine/poll",
            {"profile": "invalid", "version": cli.VERSION},
        )
        self.poll(machine)
        self.assertEqual(self.hub.machines(self.now)[0].profile, "desktop")

    def test_keys(self) -> None:
        self.refused(401, cli.Api(self.url, ""), "GET", "status")
        self.refused(401, cli.Api(self.url, "gp_wrong"), "GET", "status")
        code = self.hub.invite("alex").partition("#join=")[2]
        self.alex.call("GET", "status")
        cli.Api(self.url, "").call("POST", "join", {"code": code})
        # A new key replaces the old one, and the link works once.
        self.refused(401, self.alex, "GET", "status")
        self.refused(403, cli.Api(self.url, ""), "POST", "join", {"code": code})

    def test_an_agent_key_submits_but_does_not_manage(self) -> None:
        key = self.admin.call("POST", "keys", {"label": "claude"})["key"]
        agent = cli.Api(self.url, key)
        job = self.submit(agent, priority="high")
        self.admin.call("GET", f"jobs/{job}")
        self.assertFalse(agent.call("GET", "status")["me"]["admin"])
        self.refused(403, agent, "POST", "people", {"name": "eve"})
        self.refused(403, agent, "POST", "keys", {"label": "more"})
        listed = self.admin.call("GET", "status")["me"]["keys"]
        (item,) = [item for item in listed if item["agent"]]
        self.refused(403, agent, "DELETE", f"keys/{item['id']}")
        self.refused(404, self.alex, "DELETE", f"keys/{item['id']}")
        self.admin.call("DELETE", f"keys/{item['id']}")
        self.refused(401, agent, "GET", "status")
        self.admin.call("GET", "status")

    def test_guessing_is_throttled(self) -> None:
        for _ in range(5):
            self.refused(401, cli.Api(self.url, "gp_wrong"), "GET", "status")
        self.refused(429, self.alex, "GET", "status")

    def test_only_admins_manage_people(self) -> None:
        self.refused(403, self.alex, "POST", "people", {"name": "eve"})
        self.refused(403, self.alex, "PATCH", "people/alex", {"admin": True})
        self.refused(403, self.alex, "DELETE", "people/sam")
        self.assertIn(
            "#join=", self.admin.call("POST", "people", {"name": "eve"})["link"]
        )

    def test_removing_a_person_revokes_everything(self) -> None:
        machine = self.lend(self.alex, "alex-pc")
        job = self.submit(self.alex)
        self.admin.call("DELETE", "people/alex")
        self.refused(401, self.alex, "GET", "status")
        self.refused(401, machine, "POST", "machine/poll", {})
        self.assertEqual(
            self.hub.one("select state from jobs where id=?", job)["state"], "canceled"
        )

    def test_a_machine_name_cannot_be_taken_over(self) -> None:
        self.lend(self.alex, "alex-pc")
        body = {"name": "alex-pc", "gpu": "x", "gpu_gib": 1}
        self.refused(409, self.sam, "POST", "machines", body)
        self.refused(403, self.sam, "DELETE", "machines/alex-pc")

    def test_people_cannot_see_or_touch_each_others_jobs(self) -> None:
        job = self.submit(self.alex, command=["secret-command"])
        self.refused(404, self.sam, "GET", f"jobs/{job}")
        self.refused(404, self.sam, "GET", f"jobs/{job}/log")
        self.refused(403, self.sam, "DELETE", f"jobs/{job}")
        self.assertNotIn("secret-command", str(self.sam.call("GET", "status")))

    def test_job_limits(self) -> None:
        for image in (
            "registry.rupan.dev/apps/private@sha256:" + "a" * 64,
            "localhost/x",
            "10.0.30.20:443/x",
            "--privileged",
            "docker.io/x y",
        ):
            with self.subTest(image):
                self.refused(400, self.alex, "POST", "jobs", {"image": image})
        self.refused(
            403, self.alex, "POST", "jobs", {"image": IMAGE, "priority": "high"}
        )
        self.refused(400, self.alex, "POST", "jobs", {"image": IMAGE, "max_hours": 99})
        self.refused(400, self.alex, "POST", "jobs", {"image": IMAGE, "memory_gib": -1})


class FileTests(HubCase):
    def test_lender_cache_is_private_bounded_and_verified(self) -> None:
        cache = self.root / "cache"

        def as_owner(owner: str) -> None:
            self.alex.cache = cli.InputCache(cache, self.url, owner, limit=4)

        self.write(self.alex, "input/model", b"data")
        cli.download_tree(self.alex, "input", self.root / "default")
        self.assertFalse(cache.exists())
        with mock.patch.object(cli, "KEEP_FREE", 0):
            as_owner("alex")
            cli.download_tree(self.alex, "input", self.root / "first")
            (self.root / "first/input/model").write_bytes(b"changed")
            as_owner("alex")
            with mock.patch.object(self.alex, "open", wraps=self.alex.open) as request:
                cli.download_tree(self.alex, "input", self.root / "hit")
            self.assertEqual(request.call_count, 1)  # Authenticated listing only
            self.assertEqual((self.root / "hit/input/model").read_bytes(), b"data")
            (entry,) = cache.iterdir()
            entry.write_bytes(b"oops")
            cli.download_tree(self.alex, "input", self.root / "repaired")
            self.assertEqual((self.root / "repaired/input/model").read_bytes(), b"data")
            as_owner("sam")
            with mock.patch.object(self.alex, "open", wraps=self.alex.open) as request:
                cli.download_tree(self.alex, "input", self.root / "separate")
            self.assertEqual(request.call_count, 2)
            (other,) = cache.iterdir()
            self.assertNotEqual(other, entry)
            self.assertEqual(other.read_bytes(), b"data")
            self.assertEqual(cache.stat().st_mode & 0o777, 0o700)

    def test_results_require_a_verified_manifest(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        token = cli.Api(self.url, self.start(machine)["token"])
        self.refused(
            409,
            token,
            "POST",
            "checkpoint",
            {"files": {f"jobs/{job}/lost": "bad"}, "final": True},
        )
        self.hub.finish(job, 1, 0)
        row = self.alex.call("GET", f"jobs/{job}")
        self.assertEqual(row["state"], "failed")
        self.assertIn("incomplete", row["reason"])
        self.assertEqual(row["delivery"], "incomplete")

    def test_final_receipts_survive_a_hub_restart(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        token = cli.Api(self.url, self.start(machine)["token"])
        token.call("POST", "checkpoint", {"begin": True})
        self.assertEqual(self.alex.call("GET", f"jobs/{job}")["delivery"], "uploading")
        for _ in range(2):
            token.call("POST", "checkpoint", {"final": True, "files": {}})
        again = hub_module.Hub(self.root / "data", clock=lambda: self.now)
        self.addCleanup(again.db.close)
        again.finish(job, 1, 0)
        row = self.alex.call("GET", f"jobs/{job}")
        self.assertEqual((row["state"], row["delivery"]), ("done", "verified"))

    def test_concurrent_reservations_cannot_overcommit(self) -> None:
        start = threading.Barrier(2)
        results = []

        def upload(path: str) -> None:
            start.wait()
            try:
                self.alex.call(
                    "PUT", "files/content", query={"path": path, "total": 6}, data=b"a"
                )
                results.append(200)
            except cli.HubError as error:
                results.append(error.status)

        with mock.patch.object(hub_module, "PERSON_QUOTA", 10):
            threads = [
                threading.Thread(target=upload, args=(path,)) for path in ["a", "b"]
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertCountEqual(results, [200, 507])
        self.assertEqual(self.hub.used("alex"), 6)

    def test_bad_checksum_does_not_replace_a_file(self) -> None:
        self.write(self.alex, "model", b"original")
        self.refused(
            409,
            self.alex,
            "PUT",
            "files/content",
            query={"path": "model", "total": 1, "sha256": "bad"},
            data=b"x",
        )
        with self.alex.open("GET", "files/content", {"path": "model"}) as response:
            self.assertEqual(response.read(), b"original")

    def test_checkpoints_are_atomic_and_reversible(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        token = cli.Api(self.url, self.start(machine)["token"])
        folder = self.root / "output"
        folder.mkdir()
        remote = f"jobs/{job}"
        path = folder / "model"
        path.write_bytes(b"old")
        original = path.stat().st_mtime_ns
        cli.upload_tree(token, folder, remote, mirror=True)
        path.write_bytes(b"new")
        os.utime(path, ns=(original, original))
        self.write(token, remote + "/model", b"unfinished")
        query = {"path": remote + "/model"}
        with self.alex.open("GET", "files/content", query) as response:
            self.assertEqual(response.read(), b"old")
        self.assertEqual(
            cli.upload_tree(token, folder, remote, mirror=True, final=True), 1
        )
        self.refused(
            410, token, "PUT", "files/content", query={**query, "total": 1}, data=b"x"
        )
        self.refused(
            409, self.alex, "POST", remote + "/checkpoints", {"generation": "previous"}
        )
        self.hub.finish(job, 1, 0)
        self.assertEqual(self.state(self.alex, job), "done")
        snapshots = self.alex.call("GET", remote + "/checkpoints")
        self.assertEqual([item["final"] for item in snapshots], [True, False])
        self.hub.artifacts.collect()
        with self.alex.open("GET", "files/content", query) as response:
            self.assertEqual(response.read(), b"new")
        self.alex.call("POST", remote + "/checkpoints", {"generation": "previous"})
        with self.alex.open("GET", "files/content", query) as response:
            self.assertEqual(response.read(), b"old")

    def test_input_version_is_checked(self) -> None:
        self.refused(
            400, self.alex, "POST", "jobs", {"image": IMAGE, "inputs": ["missing"]}
        )
        machine = self.lend(self.sam, "sam-pc")
        self.write(self.alex, "code/x", b"1")
        self.submit(self.alex, inputs=["code"])
        token = cli.Api(self.url, self.start(machine)["token"])
        self.write(self.alex, "code/x", b"2")
        self.refused(409, token, "GET", "files", query={"path": "code"})

    def test_quota_reservations_survive_restarts_and_expire(self) -> None:
        with mock.patch.object(hub_module, "TOTAL_QUOTA", 8):
            self.alex.call(
                "PUT", "files/content", query={"path": "a", "total": 8}, data=b"123"
            )
            again = hub_module.Hub(self.root / "data", clock=lambda: self.now)
            self.addCleanup(again.db.close)
            self.assertEqual(again.used("alex"), 8)
            self.refused(
                507,
                self.sam,
                "PUT",
                "files/content",
                query={"path": "b", "total": 1},
                data=b"x",
            )
            self.now += 86401
            self.hub.tidy()
            self.assertEqual(self.hub.used("alex"), 0)
            self.write(self.sam, "b")

    def test_legacy_files_remain_readable_after_restart(self) -> None:
        old = self.root / "legacy"
        folder = old / "files" / "alex"
        folder.mkdir(parents=True)
        (folder / "data").write_bytes(b"contents")
        for _ in range(2):
            server = hub_module.Hub(old)
            self.addCleanup(server.db.close)
            self.assertEqual(server.list_files("alex", "data")[0]["size"], 8)
            self.assertEqual(server.used("alex"), 8)

    def test_failed_final_pod_upload_is_an_error(self) -> None:
        ending = threading.Event()
        ending.set()
        with (
            mock.patch.object(
                cli,
                "job_from_environment",
                return_value=(self.alex, "bcdfghjk", self.root),
            ),
            mock.patch.object(cli.signal, "signal"),
            mock.patch.object(cli.threading, "Event", return_value=ending),
            mock.patch.object(
                cli, "upload_tree", side_effect=cli.HubError(507, "quota")
            ),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.pod_upload(), 1)

    def test_download_tempfile_failure_preserves_original_error(self) -> None:
        self.write(self.alex, "test.txt")
        with (
            mock.patch.object(
                cli.tempfile, "NamedTemporaryFile", side_effect=OSError("disk full")
            ),
            mock.patch.object(cli.time, "sleep"),
            self.assertRaisesRegex(OSError, "disk full"),
        ):
            cli.download_tree(self.alex, "test.txt", self.root, "test.txt")

    def test_folders_are_private_and_contained(self) -> None:
        self.write(self.alex, "a/b.txt", b"alex")
        self.assertEqual(self.sam.call("GET", "files"), [])
        for path in ("../alex/a/b.txt", "/etc/passwd", "a/../../sam/x"):
            with self.subTest(path):
                self.refused(
                    400, self.sam, "GET", "files/content", query={"path": path}
                )
                query = {"path": path, "total": 1}
                self.refused(
                    400, self.sam, "PUT", "files/content", query=query, data=b"x"
                )

    def test_quota(self) -> None:
        with mock.patch.object(hub_module, "PERSON_QUOTA", 10):
            self.write(self.alex, "a", b"12345678")
            query = {"path": "b", "total": 3}
            self.refused(
                507, self.alex, "PUT", "files/content", query=query, data=b"abc"
            )
            self.write(self.alex, "a", b"1234567890")

    def test_a_job_token_reaches_only_that_job(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        self.write(self.alex, "project/train.py")
        self.write(self.alex, "diary.txt")
        spec = None
        self.submit(self.alex, inputs=["project"])
        spec = self.start(machine)
        token = cli.Api(self.url, spec["token"])
        token.call("GET", "files", query={"path": "project"})
        self.write(token, f"jobs/{spec['id']}/out")
        for path in ("diary.txt", "", "jobs"):
            self.refused(403, token, "GET", "files", query={"path": path})
        query = {"path": "project/train.py", "total": 1}
        self.refused(403, token, "PUT", "files/content", query=query, data=b"y")
        self.refused(401, token, "GET", "status")
        # It ends with the attempt.
        machine.call(
            "POST",
            f"machine/jobs/{spec['id']}/finish",
            {"exit_code": 0},
            query={"attempt": 1},
        )
        self.refused(401, token, "GET", "files", query={"path": "project"})

    def test_round_trip_and_mirror(self) -> None:
        source = self.root / "source"
        (source / "sub").mkdir(parents=True)
        (source / "sub/big").write_bytes(os.urandom(3000))
        (source / "run.sh").write_text("#!/bin/sh\n")
        (source / "run.sh").chmod(0o755)
        (source / "half.tmp").write_text("partial")
        (source / "link").symlink_to("/etc/passwd")
        (source / "linked-folder").symlink_to("/etc")
        with mock.patch.object(cli, "CHUNK", 1000):
            self.assertEqual(cli.upload_tree(self.alex, source, "p", mirror=True), 2)
            self.assertEqual(cli.upload_tree(self.alex, source, "p", mirror=True), 0)
        names = [item["path"] for item in self.alex.call("GET", "files")]
        self.assertEqual(names, ["p/run.sh", "p/sub/big"])
        target = self.root / "target"
        cli.download_tree(self.alex, "p", target, "p")
        self.assertEqual(
            (target / "sub/big").read_bytes(), (source / "sub/big").read_bytes()
        )
        self.assertTrue(os.access(target / "run.sh", os.X_OK))
        (source / "run.sh").unlink()
        cli.upload_tree(self.alex, source, "p", mirror=True)
        names = [item["path"] for item in self.alex.call("GET", "files")]
        self.assertEqual(names, ["p/sub/big"])


class LifecycleTests(HubCase):
    def finish(self, machine: cli.Api, spec: dict, **body) -> None:
        if body.get("exit_code") == 0 and self.hub.token_job(spec["token"]):
            cli.Api(self.url, spec["token"]).call(
                "POST", "checkpoint", {"files": {}, "final": True}
            )
        machine.call(
            "POST",
            f"machine/jobs/{spec['id']}/finish",
            body,
            query={"attempt": spec["attempt"]},
        )

    def test_leaderboard_excludes_diagnostics_and_removed_members(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        probe = self.join("probe-1234")
        self.submit(probe)
        spec = self.start(machine)
        self.advance_running(machine, spec, 120)
        for stage in ("running", "finished", "removed"):
            if stage == "finished":
                self.finish(machine, spec, exit_code=0)
            if stage == "removed":
                self.hub.remove_person("probe-1234")
            status = self.alex.call("GET", "status")
            self.assertEqual(status["week"], {"used": {}, "lent": {}})
            self.assertEqual(self.hub.balances()["sam"], 0)
        self.assertEqual(len(self.hub.all("select * from usage")), 1)
        self.hub.remove_person("sam")
        self.hub.db.execute(
            "insert into usage values('sam','alex','old',3,?)", (self.now,)
        )
        self.assertEqual(
            self.alex.call("GET", "status")["week"], {"used": {}, "lent": {}}
        )

    def test_leaderboard_counts_running_and_finished_attempts_once(self) -> None:
        machine = self.lend(self.sam, "sam-pc")

        def totals(name: str) -> tuple[float, float]:
            week = self.alex.call("GET", "status")["week"]
            return week["used"].get(name, 0), week["lent"].get(name, 0)

        self.submit(self.alex)
        spec = self.start(machine)
        self.advance_running(machine, spec, 3600)
        self.assertEqual(totals("sam"), (0, 12))
        self.finish(machine, spec, exit_code=0)
        self.assertEqual(totals("alex"), (12, 0))
        self.poll(machine)
        self.submit(self.sam)
        own = self.start(machine)
        self.advance_running(machine, own, 1800)
        self.finish(machine, own, exit_code=0)
        self.assertEqual(totals("sam"), (6, 12))
        self.now += 7 * 86400
        self.assertEqual(totals("sam"), (0, 0))

    def test_run_to_the_end_and_charge_the_borrower(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        spec = self.start(machine)
        machine.call(
            "POST",
            f"machine/jobs/{job}/log",
            query={"attempt": 1, "offset": 0},
            data=b"hello",
        )
        self.now += 60
        self.poll(machine, [{"id": job, "attempt": 1}])
        self.advance_running(machine, spec, 3540)
        self.finish(machine, spec, exit_code=0)
        part = self.alex.call("GET", f"jobs/{job}/log")
        self.assertEqual((part["text"], part["state"]), ("hello", "done"))
        balance = self.hub.balances()
        self.assertAlmostEqual(balance["alex"], 12)
        self.assertAlmostEqual(balance["sam"], -12)

    def test_interruption_requeues_and_the_old_attempt_is_ignored(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        first = self.start(machine)
        own = self.submit(self.sam)
        self.hub.schedule()
        orders = self.poll(machine, [{"id": job, "attempt": 1}])
        self.assertEqual([item["id"] for item in orders["stop"]], [job])
        # It saved and exited 0, which still does not mean it finished.
        self.finish(machine, first, exit_code=0, interrupted=True)
        self.assertEqual(self.state(self.alex, job), "queued")
        self.assertEqual(self.start(machine)["id"], own)
        with self.assertRaises(cli.HubError) as caught:
            self.finish(machine, first, exit_code=0)
        self.assertEqual(caught.exception.status, 410)
        self.assertEqual(self.state(self.alex, job), "queued")

    def test_a_machine_that_vanishes_or_restarts_loses_its_job(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        self.start(machine)
        self.now += hub_module.LOST_AFTER + 1
        self.hub.schedule()
        self.assertEqual(self.state(self.alex, job), "queued")
        # Back again with the old attempt still running: it must stop.
        orders = self.poll(machine, [{"id": job, "attempt": 1}])
        self.assertEqual([item["id"] for item in orders["stop"]], [job])
        self.start(machine)
        self.poll(machine, [])
        self.assertEqual(self.state(self.alex, job), "queued")

    def test_a_job_that_fits_nowhere_says_so(self) -> None:
        def note(**needs) -> str:
            job = self.submit(self.alex, **needs)
            return self.alex.call("GET", f"jobs/{job}/log")["reason"]

        self.lend(self.sam, "sam-pc")
        self.assertIn("24 GB of GPU memory", note(gpu_gib=24))
        self.assertIn("64 GB of RAM", note(memory_gib=64))
        self.assertEqual(note(), "")
        self.now += hub_module.OFFLINE_AFTER + 1
        self.assertIn("offline", note())

    def test_a_job_given_to_a_pc_that_just_paused_goes_back(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        self.hub.schedule()
        self.assertEqual(self.state(self.alex, job), "starting")
        self.poll(machine, paused="its owner is gaming")
        self.assertEqual(self.state(self.alex, job), "queued")
        self.hub.schedule()
        self.assertEqual(self.state(self.alex, job), "queued")

    def test_a_job_nobody_takes_goes_back(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        self.hub.schedule()
        self.poll(machine)
        self.assertEqual(self.state(self.alex, job), "starting")
        self.now += hub_module.TAKE_SECONDS + 1
        self.poll(machine)
        self.assertEqual(self.state(self.alex, job), "queued")

    def test_cancel(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        job = self.submit(self.alex)
        spec = self.start(machine)
        self.alex.call("DELETE", f"jobs/{job}")
        orders = self.poll(machine, [{"id": job, "attempt": 1}])
        self.assertEqual(len(orders["stop"]), 1)
        self.finish(machine, spec, interrupted=True)
        self.assertEqual(self.state(self.alex, job), "canceled")

    def test_failing_to_start_tries_elsewhere_then_gives_up(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        other = self.lend(self.alex, "alex-pc", gib=24)
        job = self.submit(self.admin)
        self.hub.schedule()
        self.finish(machine, self.poll(machine)["start"][0], start_failed=True)
        self.hub.schedule()
        self.assertEqual(self.poll(machine)["start"], [])
        self.finish(other, self.poll(other)["start"][0], start_failed=True)
        self.now += hub_module.AVOID_SECONDS + 1
        self.poll(machine)
        self.hub.schedule()
        spec = self.poll(machine)["start"][0]
        self.finish(machine, spec, start_failed=True, reason="no such image")
        self.assertEqual(self.state(self.admin, job), "failed")

    def test_state_survives_a_restart(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        self.submit(self.alex)
        token = self.start(machine)["token"]
        again = hub_module.Hub(self.root / "data", clock=lambda: self.now)
        self.addCleanup(again.db.close)
        self.assertIsNotNone(again.token_job(token))


class HelperTests(unittest.TestCase):
    CONFIG: ClassVar = {"memory_gib": 8, "cpus": 4, "gpu_uuid": "GPU-1", "owner": "sam"}

    def command(self, **changes) -> list[str]:
        spec = {
            "id": "bcdfghjk",
            "image": IMAGE,
            "command": ["python", "x"],
            "env": {},
            "memory_gib": 4,
            "cpus": 64,
            **changes,
        }
        return cli.container_command(spec, self.CONFIG, Path("/w"))

    def test_the_lender_decides_the_sandbox(self) -> None:
        command = self.command(env={"JOB_DIR": "/etc"})
        for flag in (
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--read-only",
            "--network=gpu-pool",
            f"--user={cli.JOB_USER}:{cli.JOB_USER}",
            "--cpus=4.0",
        ):
            self.assertIn(flag, command)
        self.assertIn("--env=JOB_DIR=/work/jobs/bcdfghjk", command)
        # What follows the image cannot be read as an option of docker.
        self.assertEqual(command[-2:], [IMAGE, "x"])
        for changes in (
            {"image": "evil.example/x"},
            {"image": "--privileged"},
            {"memory_gib": 9},
        ):
            with self.subTest(changes), self.assertRaises(cli.Failure):
                self.command(**changes)


class FakeKubernetes:
    def __init__(self) -> None:
        self.pods: dict[str, dict] = {}
        self.outside: list[dict] = []

    def call(self, method: str, path: str, body=None) -> dict:
        if path.startswith("/api/v1/nodes/"):
            return {
                "spec": {},
                "status": {
                    "allocatable": {"memory": "12Gi", "nvidia.com/gpu": "1"},
                    "conditions": [{"type": "Ready", "status": "True"}],
                },
            }
        if method == "POST":
            name = body["metadata"]["name"]
            body["metadata"]["namespace"] = cluster.NAMESPACE
            self.pods[name] = {**body, "status": {"phase": "Pending"}}
        elif method == "DELETE":
            self.pods.pop(path.rsplit("/", 1)[1], None)
        return {"items": [*self.pods.values(), *self.outside]}

    def open(self, method: str, path: str, body=None, timeout=0):
        return contextlib.closing(io.BytesIO(b"log line\n"))


class ClusterTests(HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.hub.set_cluster_machines(
            [{"name": "node", "owner": "rupan", "gpu": "T600", "gpu_gib": 4}]
        )
        self.kube = FakeKubernetes()
        self.cluster = cluster.Cluster(self.hub, self.kube)

    def tick(self) -> None:
        self.cluster.report_nodes()
        self.hub.schedule()
        self.cluster.reconcile()

    def set_main(self, phase: str, state: dict, **status) -> None:
        (pod,) = self.kube.pods.values()
        pod["status"] = {
            "phase": phase,
            "containerStatuses": [{"name": "job", "state": state}],
            **status,
        }

    def test_a_pod_runs_a_job(self) -> None:
        job = self.submit(self.alex, command=["echo", "$(HOME)"])
        self.tick()
        (pod,) = self.kube.pods.values()
        self.assertEqual(pod["spec"]["priorityClassName"], "gpu-normal")
        self.assertFalse(pod["spec"]["automountServiceAccountToken"])
        main = pod["spec"]["containers"][0]
        self.assertEqual(main["command"], ["echo", "$$(HOME)"])
        self.assertNotIn("JOB_TOKEN", str(main))
        self.set_main("Running", {"running": {}})
        self.tick()
        self.assertEqual(self.state(self.alex, job), "running")
        self.set_main("Failed", {"terminated": {"exitCode": 3, "reason": "Error"}})
        self.tick()
        row = self.alex.call("GET", f"jobs/{job}")
        self.assertEqual((row["state"], row["exit_code"]), ("failed", 3))
        self.assertEqual(self.alex.call("GET", f"jobs/{job}/log")["text"], "log line\n")
        self.assertEqual(self.kube.pods, {})

    def test_eviction_requeues(self) -> None:
        job = self.submit(self.alex)
        self.tick()
        self.set_main("Running", {"running": {}})
        self.tick()
        self.set_main(
            "Failed",
            {"terminated": {"exitCode": 143}},
            conditions=[{"type": "DisruptionTarget", "status": "True"}],
        )
        self.cluster.reconcile()
        self.assertEqual(self.state(self.alex, job), "queued")
        self.tick()
        self.kube.pods.clear()
        self.hub.running(job, 2)
        self.cluster.reconcile()
        self.assertEqual(self.state(self.alex, job), "queued")

    def test_other_gpu_work_on_a_node(self) -> None:
        def pod(priority: int) -> dict:
            requests = {"nvidia.com/gpu": "1", "memory": "2Gi"}
            return {
                "metadata": {"name": "x", "namespace": "reels", "labels": {}},
                "spec": {
                    "priority": priority,
                    "containers": [{"resources": {"requests": requests}}],
                },
                "status": {"phase": "Running"},
            }

        self.submit(self.alex)
        self.kube.outside = [pod(-50)]
        self.tick()
        self.assertEqual(self.kube.pods, {})
        self.kube.outside = [pod(-100)]
        self.tick()
        self.assertEqual(len(self.kube.pods), 1)


if __name__ == "__main__":
    unittest.main()
