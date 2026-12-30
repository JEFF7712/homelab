import json

from tests import test_gpu_hub as support

# isort: split
import performance


class Performance(support.HubCase):
    def test_measurements_affect_placement_and_price_only_at_assignment(self) -> None:
        self.lend(self.sam, "slow", 4)
        fast = self.lend(self.sam, "fast", 12)
        report = {"kind": "sgemm-2048-v1", "measured_at": self.now, "gflops": 8000}
        self.poll(fast, benchmark=report)
        plan = self.alex.call("POST", "plan", {"fastest": True})
        self.assertEqual(plan["estimated_wait_seconds"], 0)
        self.assertEqual(
            next(m for m in plan["machines"] if m["name"] == "fast")[
                "credits_per_hour"
            ],
            16,
        )
        job = self.submit(self.alex, fastest=True)
        spec = self.start(fast)
        self.assertEqual(spec["id"], job)
        self.advance_running(fast, spec, 3600)
        self.poll(
            fast,
            [{"id": job, "attempt": 1}],
            benchmark={**report, "measured_at": self.now, "gflops": 99999},
        )
        self.assertEqual(self.hub.balances()["alex"], 16)
        self.hub.finish(job, 1, 1)
        self.assertEqual(self.hub.balances()["alex"], 16)
        self.assertEqual(self.hub.one("select rate from pricing")["rate"], 16)
        self.assertEqual(performance.rate(12, 99999), 24)
        self.assertFalse(
            performance.score(self.hub.db, "fast", {**report, "gflops": True}, self.now)
        )

    def test_check_only_runs_idle_server_and_observes_delivery(self) -> None:
        helper = self.lend(self.sam, "mobile", 12)
        self.poll(helper, profile="server")
        performance.tick(self.hub)
        self.assertFalse(self.hub.all("select * from jobs"))
        self.hub.set_cluster_machines(
            [{"name": "server", "gpu": "T600", "gpu_gib": 4, "owner": "sam"}]
        )
        self.hub.db.execute(
            "update machines set last_seen=?,memory_gib=2 where name='server'",
            (self.now,),
        )
        performance.tick(self.hub)
        performance.tick(self.hub)
        (job,) = self.hub.all("select * from jobs")
        compile(json.loads(job["command"])[-1], "benchmark", "exec")
        self.hub.schedule()
        self.assertEqual(self.hub.one("select machine from jobs")["machine"], "server")
        self.hub.finish(job["id"], 1, 0)
        performance.tick(self.hub)
        self.assertEqual(
            self.hub.one("select state from health_checks")["state"], "failed"
        )
        self.assertEqual(len(self.hub.all("select * from jobs")), 1)

    def test_wait_estimate_unknown_until_real_history(self) -> None:
        self.lend(self.sam, "host", 4)
        job = self.submit(self.alex)
        self.assertIsNone(self.alex.call("POST", "plan", {})["estimated_wait_seconds"])
        self.hub.db.execute(
            "insert into attempts values(?,1,'host',0,?,?,'done',0,'')",
            (job, self.now - 120, self.now),
        )
        self.assertEqual(
            self.alex.call("POST", "plan", {})["estimated_wait_seconds"], 120
        )
