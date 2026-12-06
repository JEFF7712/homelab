import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from flake.modules import ups_shutdown as ups
from flake.modules.ups_shutdown_dry_run import Sample

ONLINE = Sample(frozenset({"OL"}), 2700)
BATTERY = Sample(frozenset({"OB"}), 2600)


class OutageTests(unittest.TestCase):
    def test_grace_requires_continuous_readings_and_online_clears_outage(self) -> None:
        state = ups.Outage()
        self.assertEqual(state.observe(BATTERY, 0), "waiting")
        self.assertEqual(state.observe(BATTERY, 59), "waiting")
        self.assertEqual(state.observe(None, 60), "waiting")
        self.assertEqual(state.observe(BATTERY, 61), "waiting")
        token = state.observe(BATTERY, 121)
        self.assertRegex(token, ups.OUTAGE_ID)
        self.assertEqual(state.observe(None, 122), "waiting")
        self.assertEqual(state.observe(BATTERY, 123), token)
        self.assertEqual(state.observe(ONLINE, 124), "online")
        self.assertEqual(state.observe(BATTERY, 125), "waiting")

    def test_storage_confirmation_allows_early_nas_shutdown_only_on_battery(
        self,
    ) -> None:
        state = ups.Outage(token="a" * 32, dispatched_at=0)
        self.assertFalse(state.nas_reason(BATTERY, 20, ready=False))
        self.assertIn("NFS connections", state.nas_reason(BATTERY, 20, ready=True))
        self.assertFalse(state.nas_reason(ONLINE, 20, ready=True))

    def test_runtime_dispatch_and_emergency_reserve(self) -> None:
        state = ups.Outage()
        self.assertRegex(
            state.observe(Sample(frozenset({"OB"}), 600), 0), ups.OUTAGE_ID
        )
        self.assertFalse(
            state.nas_reason(Sample(frozenset({"OB"}), 301), 20, ready=False)
        )
        self.assertIn(
            "emergency",
            state.nas_reason(Sample(frozenset({"OB"}), 300), 20, ready=False),
        )

    def test_critical_battery_dispatch_window_is_bounded(self) -> None:
        state = ups.Outage()
        critical = Sample(frozenset({"OB", "LB"}), None)
        self.assertRegex(state.observe(critical, 0), ups.OUTAGE_ID)
        self.assertFalse(state.nas_reason(critical, 14, ready=False))
        self.assertIn("emergency", state.nas_reason(critical, 15, ready=False))
        final_minute = Sample(frozenset({"OB"}), 60)
        self.assertIn("emergency", state.nas_reason(final_minute, 0, ready=False))


class CoordinationTests(unittest.TestCase):
    def test_acknowledgements_are_bound_to_the_current_outage_and_host(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            token = "a" * 32
            with (
                patch.object(ups, "STATUS", root / "status"),
                patch.object(ups, "ACKS", root),
            ):
                ups.STATUS.write_text(f"100 {token}")
                self.assertEqual(ups.published_status(121), "waiting")
                self.assertEqual(ups.published_status(101), token)
                for host in ups.CLIENTS:
                    self.assertFalse(ups.acknowledgements(token))
                    with (
                        patch.dict(
                            os.environ, {"SSH_ORIGINAL_COMMAND": f"ack {token}"}
                        ),
                        patch.object(ups.time, "monotonic", return_value=101),
                    ):
                        ups.reply(host)
                self.assertTrue(ups.acknowledgements(token))
                self.assertFalse(ups.acknowledgements("b" * 32))
                with (
                    patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": f"ack {token}"}),
                    patch.object(ups.time, "monotonic", return_value=121),
                    self.assertRaises(SystemExit),
                ):
                    ups.reply(ups.COMPUTE[0])

    def test_all_established_nfs_connections_block_early_nas_shutdown(self) -> None:
        with patch.object(
            ups, "run", return_value="0 0 10.0.30.20:2049 10.0.30.14:704"
        ):
            self.assertFalse(ups.nfs_idle("ss"))
        with patch.object(ups, "run", return_value=""):
            self.assertTrue(ups.nfs_idle("ss"))

    def test_compute_ack_requires_stopped_k3s_no_running_shims_and_no_mounts(
        self,
    ) -> None:
        token = "a" * 32
        with (
            patch.object(ups, "read", return_value=token),
            patch.object(ups, "containers_stopped", return_value=True),
            patch.object(ups, "storage_unmounted", side_effect=[False, True]),
            patch.object(ups.time, "sleep"),
            patch.object(ups, "run", side_effect=["inactive", "ok"]) as run,
        ):
            ups.client_ack("ssh", "systemctl")
            self.assertEqual(
                run.call_args_list,
                [
                    call(
                        "systemctl",
                        "show",
                        "-p",
                        "ActiveState",
                        "--value",
                        "k3s.service",
                    ),
                    call("ssh", "ack", token),
                ],
            )

    def test_backup_timers_resume_selectively_after_power_restored(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            timer_file = Path(folder) / "timers"
            active = ups.TIMER_UNITS[0]
            inactive = ups.TIMER_UNITS[1]
            states = f"Id={active}\nActiveState=active\n\nId={inactive}\nActiveState=inactive"
            with (
                patch.object(ups, "TIMERS", timer_file),
                patch.object(ups, "run", side_effect=[states, "", ""]) as run,
            ):
                ups.stop_backups("systemctl")
                ups.resume_timers("systemctl")
                self.assertEqual(
                    run.call_args_list[1],
                    call(
                        "systemctl",
                        "stop",
                        *ups.TIMER_UNITS,
                        *ups.BACKUP_UNITS,
                        timeout=180,
                    ),
                )
                self.assertEqual(
                    run.call_args_list[2],
                    call("systemctl", "start", active, timeout=30),
                )
                self.assertFalse(timer_file.exists())
