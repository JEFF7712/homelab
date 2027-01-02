from tests import test_gpu_hub as support


def sensors(load: float, free: int = 2048) -> dict:
    return {
        "utilization_pct": load,
        "temperature_c": 60,
        "power_w": 150,
        "free_vram_mib": free,
        "gpu_total_mib": 12288,
    }


class SensorHistoryTests(support.HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.machine = self.lend(self.sam, "sam-pc")

    def history(self, **query) -> dict:
        return self.admin.call("GET", "machines/sam-pc/sensors", query=query)

    def test_readings_are_averaged_and_survive_gaps(self) -> None:
        self.now = self.now // 30 * 30
        self.poll(self.machine, telemetry=sensors(20))
        self.poll(self.machine, telemetry=sensors(40))
        self.now += 120
        self.poll(self.machine, telemetry=sensors(90))
        self.poll(self.machine)
        points = self.history(start=self.now - 300)["points"]
        self.assertEqual([p["utilization_pct"] for p in points], [30, 90])
        self.assertEqual(points[0]["used_vram_mib"], 10240)
        self.assertEqual(points[1]["time"] - points[0]["time"], 120)

    def test_a_missing_sensor_does_not_drag_the_others(self) -> None:
        self.poll(self.machine, telemetry={"utilization_pct": 50})
        self.poll(self.machine, telemetry={"utilization_pct": 50, "power_w": 100})
        point = self.history()["points"][-1]
        self.assertEqual((point["utilization_pct"], point["power_w"]), (50, 100))
        self.assertIsNone(point["temperature_c"])

    def test_long_ranges_are_thinned_and_old_readings_dropped(self) -> None:
        for _ in range(300):
            self.now += 60
            self.hub.db.execute(
                "insert into sensor_history values('sam-pc',?,1,10,1,1,1)",
                (int(self.now // 30),),
            )
        found = self.history(start=self.now - 18000)
        self.assertLessEqual(len(found["points"]), 241)
        self.assertEqual(found["step"] % 30, 0)
        self.now += 7 * 86400 + 60
        support.hub_module.capacity.sample(self.hub, self.now, 90)
        left = self.hub.one("select count(*) n from sensor_history")["n"]
        self.assertEqual(left, 0)

    def test_removal_forgets_and_bad_requests_are_refused(self) -> None:
        self.poll(self.machine, telemetry=sensors(20))
        path = "machines/sam-pc/sensors"
        self.refused(400, self.admin, "GET", path, query={"start": "soon"})
        self.refused(400, self.admin, "GET", path, query={"end": 5})
        self.refused(401, support.cli.Api(self.url, ""), "GET", path)
        self.sam.call("DELETE", "machines/sam-pc")
        self.refused(404, self.admin, "GET", path)
        self.assertFalse(self.hub.one("select 1 from sensor_history"))


class PersonTests(support.HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.machine = self.lend(self.sam, "sam-pc")

    def test_hours_are_divided_by_machine_and_by_person(self) -> None:
        job = self.submit(self.admin)
        spec = self.start(self.machine)
        self.advance_running(self.machine, spec, 1800)
        self.hub.finish(spec["id"], spec["attempt"], 1)
        user = self.admin.call("GET", "people/rupan/stats")
        self.assertEqual(user["used"]["gpu_hours"], 0.5)
        self.assertEqual((user["done"], user["failed"], user["lent_to"]), (0, 1, []))
        (card,) = user["used_machines"]
        self.assertEqual(
            (card["name"], card["owner"], card["gpu_hours"]), ("sam-pc", "sam", 0.5)
        )
        lender = self.admin.call("GET", "people/sam/stats")
        self.assertEqual([p["name"] for p in lender["lent_to"]], ["rupan"])
        (attempt,) = self.admin.call("GET", f"jobs/{job}/attempts")
        self.assertEqual((attempt["credits"], attempt["lender"]), (6.0, "sam"))

    def test_unknown_people_and_strangers_are_refused(self) -> None:
        self.refused(404, self.admin, "GET", "people/nobody/stats")
        self.refused(401, support.cli.Api(self.url, ""), "GET", "people/sam/stats")


class ForecastTests(support.HubCase):
    def queue(self) -> dict:
        return {item["job"]: item for item in self.sam.call("GET", "queue")}

    def test_waits_follow_recent_runtimes_and_say_what_blocks(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        self.submit(self.admin)
        spec = self.start(machine)
        self.advance_running(machine, spec, 600)
        self.hub.finish(spec["id"], spec["attempt"], 0)
        self.hub.db.execute("update attempts set outcome='done'")
        self.submit(self.admin)
        spec = self.start(machine)
        self.advance_running(machine, spec, 120)
        first = self.submit(self.admin)
        second = self.submit(self.admin, priority="low")
        large = self.submit(self.admin, gpu_gib=80)
        after = self.submit(self.admin, after=first)
        found = self.queue()
        self.assertEqual(found[first]["waits_for"], "card")
        self.assertEqual(found[first]["starts_in"], 480)
        self.assertEqual(found[second]["starts_in"], 1080)
        self.assertEqual(
            (found[large]["waits_for"], found[large]["starts_in"]), ("machine", None)
        )
        self.assertEqual(found[after]["waits_for"], "job")

    def test_only_one_job_is_next_for_a_free_card(self) -> None:
        self.lend(self.sam, "sam-pc")
        first, second = self.submit(self.admin), self.submit(self.admin)
        found = self.queue()
        self.assertEqual(
            (found[first]["waits_for"], found[first]["starts_in"]), ("turn", 0)
        )
        self.assertEqual(
            (found[second]["waits_for"], found[second]["starts_in"]), ("card", None)
        )

    def test_no_past_runs_means_no_guess(self) -> None:
        machine = self.lend(self.sam, "sam-pc")
        self.submit(self.admin)
        self.start(machine)
        job = self.submit(self.admin)
        self.assertIsNone(self.queue()[job]["starts_in"])
        self.refused(401, support.cli.Api(self.url, ""), "GET", "queue")
