from tests import test_gpu_hub as support


class StatsTests(support.HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.machine = self.lend(self.sam, "sam-pc")
        self.hub.db.execute(
            "insert into benchmarks values('sam-pc', 10000, ?)", (self.now,)
        )

    def report(self, hours: int = 168) -> dict:
        found = self.admin.call("GET", "stats", query={"hours": hours})
        return {**found, "people": {p["name"]: p for p in found["people"]}}

    def run_job(self, api, seconds: int) -> None:
        self.submit(api)
        self.now += 30
        self.poll(self.machine)
        spec = self.start(self.machine)
        self.advance_running(self.machine, spec, seconds)
        self.hub.finish(spec["id"], spec["attempt"], 1)

    def test_hours_speed_and_waits_come_from_recorded_runs(self) -> None:
        self.run_job(self.admin, 1800)
        found = self.report()
        used, lent = found["people"]["rupan"]["used"], found["people"]["sam"]["lent"]
        self.assertEqual(used, {**lent, "people": used["people"]})
        self.assertEqual(
            (used["gpu_hours"], used["vram_gb_hours"], used["pflop"]), (0.5, 6.0, 18.0)
        )
        self.assertEqual((used["jobs"], sum(used["trend"])), (1, 0.5))
        self.assertEqual(found["people"]["rupan"]["wait_seconds"], 30)
        self.assertEqual((found["pool"]["done"], found["pool"]["failed"]), (0, 1))
        week = self.admin.call("GET", "status")["week"]["used"]["rupan"]
        self.assertAlmostEqual(used["credits"], week, places=2)

    def test_a_short_run_on_a_slow_card_still_counts_as_measured(self) -> None:
        self.hub.db.execute("update benchmarks set gflops=1100")
        self.run_job(self.admin, 8)
        self.assertGreater(self.report()["people"]["rupan"]["used"]["pflop"], 0)

    def test_own_card_counts_as_used_but_never_as_lent(self) -> None:
        self.run_job(self.sam, 600)
        sam = self.report()["people"]["sam"]
        self.assertGreater(sam["used"]["gpu_hours"], 0)
        self.assertEqual(sam["lent"]["gpu_hours"], 0)

    def test_running_work_counts_and_old_work_is_cut_to_the_window(self) -> None:
        self.submit(self.admin)
        spec = self.start(self.machine)
        self.advance_running(self.machine, spec, 1800)
        self.assertEqual(self.report()["people"]["rupan"]["used"]["gpu_hours"], 0.5)
        self.hub.finish(spec["id"], spec["attempt"], 0)
        self.now += 24 * 3600 - 900
        self.assertEqual(self.report(24)["pool"]["gpu_hours"], 0.25)
        self.assertEqual(self.report(168)["pool"]["gpu_hours"], 0.5)
        self.now += 3600
        self.assertEqual(self.report(24)["pool"]["gpu_hours"], 0)

    def test_needs_a_key_and_a_known_window(self) -> None:
        self.refused(400, self.admin, "GET", "stats", query={"hours": 5})
        self.refused(401, support.cli.Api(self.url, ""), "GET", "stats")
