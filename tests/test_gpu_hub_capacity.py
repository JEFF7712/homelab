from tests import test_gpu_hub as support

# isort: split
import capacity


class ReservationTests(support.HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.machine = self.lend(self.sam, "sam-pc")
        self.request = {
            "machine": "sam-pc",
            "member": "alex",
            "starts": self.now,
            "ends": self.now + 600,
        }

    def test_only_lender_can_book_and_end(self) -> None:
        self.refused(403, self.admin, "POST", "capacity", self.request)
        key = self.sam.call("POST", "keys", {"label": "agent"})["key"]
        self.refused(
            403, support.cli.Api(self.url, key), "POST", "capacity", self.request
        )
        booking = self.sam.call("POST", "capacity", self.request)
        self.refused(409, self.sam, "POST", "capacity", self.request)
        self.refused(404, self.alex, "DELETE", "capacity/" + booking["id"])
        self.assertEqual(
            self.sam.call("GET", "status")["machines"][0]["state"], "reserved"
        )
        self.assertTrue(self.alex.call("POST", "plan", {})["machines"][0]["eligible"])
        self.assertFalse(self.sam.call("POST", "plan", {})["machines"][0]["eligible"])
        self.sam.call("DELETE", "capacity/" + booking["id"])
        self.assertTrue(self.sam.call("POST", "plan", {})["machines"][0]["eligible"])

    def test_booking_releases_other_work_only_at_start(self) -> None:
        job = self.submit(self.admin)
        self.start(self.machine)
        self.sam.call("POST", "capacity", {**self.request, "starts": self.now + 10})
        self.hub.schedule()
        self.assertFalse(
            self.hub.one("select stopping from jobs where id=?", job)["stopping"]
        )
        self.now += 11
        self.hub.schedule()
        self.assertIn(
            "reserved",
            self.hub.one("select stopping from jobs where id=?", job)["stopping"],
        )
        self.admin.call("DELETE", "people/alex")
        self.assertFalse(self.sam.call("GET", "capacity")["reservations"])

    def test_lending_policy_and_samples(self) -> None:
        self.poll(self.machine, accepts=[], telemetry={"power_w": 120})
        self.refused(400, self.sam, "POST", "capacity", self.request)
        for _ in range(2):
            capacity.sample(self.hub, self.now, 90)
        self.now += 300
        capacity.sample(self.hub, self.now, 90)
        report = self.alex.call("GET", "capacity")
        self.assertEqual(report["history"][0]["online_pct"], 50)
        self.assertEqual(report["history"][0]["kwh"], 0.01)
        self.assertEqual(report["series"][-1]["samples"], 2)
