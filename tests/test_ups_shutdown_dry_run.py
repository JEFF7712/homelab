import unittest

from flake.modules.ups_shutdown_dry_run import (
    OUTAGE_GRACE_SECONDS,
    SHUTDOWN_PLAN,
    Sample,
    ShutdownDryRun,
)

GRACE = OUTAGE_GRACE_SECONDS

ONLINE = Sample(frozenset({"OL", "CHRG"}), 2800)
BATTERY = Sample(frozenset({"OB", "DISCHRG"}), 2700)


class ShutdownDryRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.observer = ShutdownDryRun()
        self.observer.observe(ONLINE, 0)

    def test_brief_outage_cancels_and_next_outage_gets_a_fresh_timer(self) -> None:
        self.assertIn("Starting", self.observer.observe(BATTERY, 10)[0])
        self.assertEqual(self.observer.observe(BATTERY, GRACE + 9), [])
        self.assertIn("Cancelling", self.observer.observe(ONLINE, GRACE + 9)[0])
        self.observer.observe(BATTERY, GRACE + 10)
        self.assertEqual(self.observer.observe(BATTERY, 2 * GRACE + 9), [])
        events = self.observer.observe(BATTERY, 2 * GRACE + 10)
        self.assertIn("full grace period", events[0])
        self.assertEqual(events[1:], list(SHUTDOWN_PLAN))

    def test_plan_logs_once_until_power_returns(self) -> None:
        self.observer.observe(BATTERY, 5)
        self.observer.observe(BATTERY, GRACE + 5)
        self.assertEqual(self.observer.observe(BATTERY, GRACE + 10), [])
        self.observer.observe(None, GRACE + 15)
        self.assertEqual(len(self.observer.observe(BATTERY, GRACE + 20)), 1)
        self.assertIn(
            "after the dry-run decision",
            self.observer.observe(ONLINE, GRACE + 25)[0],
        )
        self.assertIn("Starting", self.observer.observe(BATTERY, GRACE + 30)[0])

    def test_low_battery_skips_grace_even_with_high_runtime(self) -> None:
        low = Sample(frozenset({"OB", "LB"}), 600)
        events = self.observer.observe(low, 5)
        self.assertIn("reports low battery", events[1])
        self.assertEqual(events[2:], list(SHUTDOWN_PLAN))

    def test_runtime_below_five_minutes_skips_grace(self) -> None:
        self.observer.observe(Sample(frozenset({"OB"}), 300), 5)
        self.assertFalse(self.observer.planned)
        events = self.observer.observe(Sample(frozenset({"OB"}), 299), 10)
        self.assertIn("299 seconds", events[0])
        self.assertEqual(events[1:], list(SHUTDOWN_PLAN))

    def test_missing_telemetry_breaks_the_pending_grace_period(self) -> None:
        self.observer.observe(BATTERY, 5)
        self.assertIn("unavailable", self.observer.observe(None, GRACE)[0])
        self.assertEqual(self.observer.observe(None, GRACE + 5), [])
        self.observer.observe(BATTERY, GRACE + 10)
        self.assertEqual(self.observer.observe(BATTERY, GRACE + 15), [])
        self.assertTrue(self.observer.observe(BATTERY, 2 * GRACE + 10))

    def test_samples_handle_unavailable_or_ambiguous_nut_readings(self) -> None:
        self.assertEqual(
            Sample.parse("battery.runtime: 2700\nups.status: OB DISCHRG\n"), BATTERY
        )
        self.assertIsNone(Sample.parse("battery.runtime: 2700\n"))
        self.assertIsNone(Sample.parse("ups.status: OL OB\n"))
        self.assertEqual(
            Sample.parse("ups.status: OB\nbattery.runtime: -1\n"),
            Sample(frozenset({"OB"}), None),
        )
        self.assertEqual(
            Sample.parse("ups.status: OB\nbattery.runtime: unavailable\n"),
            Sample(frozenset({"OB"}), None),
        )
