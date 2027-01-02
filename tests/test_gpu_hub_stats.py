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

    def test_the_schedule_names_own_and_live_jobs_only(self) -> None:
        self.run_job(self.admin, 600)
        self.submit(self.sam)
        spec = self.start(self.machine)
        self.advance_running(self.machine, spec, 300)
        mine = self.admin.call("GET", "schedule")["runs"]
        theirs = self.sam.call("GET", "schedule")["runs"]
        self.assertEqual([r["person"] for r in mine], ["rupan", "sam"])
        self.assertEqual([r["outcome"] for r in mine], ["failed", "running"])
        self.assertTrue(mine[0]["job"])
        self.assertIsNone(theirs[0]["job"])
        self.assertEqual(mine[1]["job"], spec["id"])
        self.assertEqual(round(mine[1]["end"] - mine[1]["start"]), 300)

    def test_a_card_that_left_keeps_its_row(self) -> None:
        self.run_job(self.admin, 600)
        self.sam.call("DELETE", "machines/sam-pc")
        found = self.admin.call("GET", "schedule", query={"hours": 6})
        card = next(m for m in found["machines"] if m["name"] == "sam-pc")
        self.assertFalse(card["present"])
        self.assertEqual(found["runs"][0]["machine"], "sam-pc")
        self.refused(400, self.admin, "GET", "schedule", query={"hours": 7})
        self.refused(401, support.cli.Api(self.url, ""), "GET", "schedule")

    def test_a_machine_page_adds_up_its_own_runs(self) -> None:
        self.run_job(self.admin, 1800)
        self.run_job(self.sam, 30)
        found = self.admin.call("GET", "machines/sam-pc/stats")
        self.assertEqual((found["used"]["jobs"], found["others"]["jobs"]), (2, 1))
        self.assertEqual(found["others"]["gpu_hours"], 0.5)
        self.assertEqual((found["failed"], found["done"]), (2, 0))
        self.assertEqual(found["lengths"], [1, 0, 1, 0, 0])
        self.assertEqual(found["longest_seconds"], 1800)
        self.assertEqual([p["name"] for p in found["people"]], ["rupan", "sam"])
        mine, theirs = found["runs"]
        self.assertTrue(mine["job"])
        self.assertIsNone(theirs["job"])
        self.assertEqual((mine["credits"] > 0, theirs["credits"]), (True, 0))

    def test_a_machine_page_joins_equal_samples_and_keeps_gaps(self) -> None:
        slot = int(self.now // 300)
        self.hub.db.execute("delete from capacity_history")
        for back, online, idle, busy in (
            (9, 1, 1, 0),
            (8, 1, 1, 0),
            (7, 1, 0, 1),
            (4, 1, 0, 0),
            (3, 0, 0, 0),
        ):
            self.hub.db.execute(
                "insert into capacity_history values(?,?,?,?,?,null)",
                (slot - back, "sam-pc", online, idle, busy),
            )
        found = self.admin.call("GET", "machines/sam-pc/stats")["activity"]
        found = [span for span in found if span["end"] <= (slot - 2) * 300]
        self.assertEqual(
            [(s["state"], (s["end"] - s["start"]) / 300) for s in found],
            [("free", 2), ("busy", 1), ("paused", 1), ("offline", 1)],
        )
        self.assertEqual(found[2]["start"] - found[1]["end"], 600)

    def test_a_machine_page_needs_a_key_a_window_and_a_known_name(self) -> None:
        self.refused(404, self.admin, "GET", "machines/nope/stats")
        self.refused(
            400, self.admin, "GET", "machines/sam-pc/stats", query={"hours": 5}
        )
        self.refused(401, support.cli.Api(self.url, ""), "GET", "machines/sam-pc/stats")

    def test_each_key_answers_for_its_own_jobs(self) -> None:
        made = {"label": "bot", "days": 1, "scope": "isolated"}
        bot = support.cli.Api(self.url, self.admin.call("POST", "keys", made)["key"])
        self.run_job(self.admin, 600)
        job = self.submit(bot)
        spec = self.start(self.machine)
        self.advance_running(self.machine, spec, 1800)
        found = {k["id"]: k for k in self.admin.call("GET", "agents")["keys"]}
        mine = next(
            k for k in self.admin.call("GET", "status")["me"]["keys"] if k["agent"]
        )
        self.assertEqual(set(found), {"you", mine["id"]})
        self.assertEqual(
            (found["you"]["submitted"], found["you"]["failed"], found["you"]["active"]),
            (1, 1, 0),
        )
        seen = found[mine["id"]]
        self.assertEqual((seen["submitted"], seen["active"]), (1, 1))
        self.assertEqual(seen["used"]["gpu_hours"], 0.5)
        self.assertEqual(
            [k["id"] for k in bot.call("GET", "agents")["keys"]], [mine["id"]]
        )
        self.assertEqual(
            [k["submitted"] for k in self.sam.call("GET", "agents")["keys"]], [0]
        )
        jobs = {j["id"]: j for j in self.admin.call("GET", "status")["jobs"]}
        sender = {"id": mine["id"], "label": "bot"}
        self.assertEqual(jobs[job]["agent"], sender)
        self.assertEqual(self.admin.call("GET", f"jobs/{job}")["agent"], sender)
        self.assertEqual([j["agent"] for i, j in jobs.items() if i != job], [None])
        others = {j["id"]: j for j in self.sam.call("GET", "status")["jobs"]}
        self.assertNotIn("agent", others[job])
        self.admin.call("DELETE", "keys/" + mine["id"])
        found = {k["id"]: k for k in self.admin.call("GET", "agents")["keys"]}
        self.assertEqual(found["revoked"]["submitted"], 1)
        self.assertEqual(
            self.admin.call("GET", f"jobs/{job}")["agent"]["label"], "an old key"
        )
        self.refused(401, support.cli.Api(self.url, ""), "GET", "agents")
        self.refused(400, self.admin, "GET", "agents", query={"hours": 5})

    def test_settings_refill_a_job_without_showing_agents_its_secrets(self) -> None:
        job = self.submit(self.admin, env={"TOKEN": "s3cret"}, machine="sam-pc")
        found = self.admin.call("GET", f"jobs/{job}/settings")
        self.assertEqual(
            (found["env"], found["machine"]), ({"TOKEN": "s3cret"}, "sam-pc")
        )
        self.assertFalse({"token", "id", "owner", "attempt"} & found.keys())
        again = self.admin.call("POST", "jobs", found)["id"]
        self.assertEqual(self.admin.call("GET", f"jobs/{again}/settings"), found)
        self.refused(404, self.sam, "GET", f"jobs/{job}/settings")
        key = self.admin.call(
            "POST", "keys", {"label": "bot", "days": 1, "scope": "personal"}
        )["key"]
        seen = support.cli.Api(self.url, key).call("GET", f"jobs/{job}/settings")
        self.assertNotIn("env", seen)
        self.assertEqual(seen["hidden_env"], ["TOKEN"])
