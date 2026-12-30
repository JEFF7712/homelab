import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_gpu_hub import cli


class TelemetryTests(unittest.TestCase):
    def test_cdi_device_checks_identity(self) -> None:
        with mock.patch.object(cli, "find_gpu", return_value=("GPU-A", "RTX", 4)):
            self.assertEqual(
                cli.gpu_device({"gpu_uuid": "GPU-A", "cdi_index": 0}),
                "--device=nvidia.com/gpu=0",
            )
            with self.assertRaises(cli.Failure):
                cli.gpu_device({"gpu_uuid": "GPU-B", "cdi_index": 0})

    def test_automatic_laptop_lending(self) -> None:
        self.assertEqual(
            [cli.laptop_delay(h) for h in (21, 22, 6, 7)], [180, 60, 60, 180]
        )
        with (
            tempfile.TemporaryDirectory() as root,
            mock.patch.object(subprocess, "check_output") as login,
        ):
            supplies = Path(root)
            for name, kind, field, value in [
                ("AC", "Mains", "online", "1"),
                ("BAT", "Battery", "status", "Not charging"),
            ]:
                path = supplies / name
                path.mkdir()
                (path / "type").write_text(kind)
                (path / field).write_text(value)
            login.side_effect = ["3", "yes", "3", "no", OSError()]
            self.assertEqual(cli.laptop_ready(supplies), "")
            self.assertIn("idle", cli.laptop_ready(supplies))
            self.assertIn("unavailable", cli.laptop_ready(supplies))
            (supplies / "AC/online").write_text("0")
            self.assertIn("AC", cli.laptop_ready(supplies))

    def test_device_selection_and_missing_readings(self) -> None:
        with mock.patch.object(
            subprocess,
            "run",
            return_value=mock.Mock(
                returncode=0, stdout="72.36, 139.80, 80, [N/A], 580.55.01, 8.6\n"
            ),
        ) as run:
            sample = cli.gpu_readings("GPU-1")
        self.assertIn("--id=GPU-1", run.call_args.args[0])
        self.assertEqual(
            sample,
            {
                "temperature_c": 72.36,
                "power_w": 139.8,
                "utilization_pct": 80,
                "driver": "580.55.01",
                "compute_capability": "8.6",
            },
        )

    def test_sensor_timeout_fails_closed_only_for_configured_limit(self) -> None:
        with mock.patch.object(
            subprocess, "run", side_effect=subprocess.TimeoutExpired("nvidia-smi", 2)
        ):
            sample = cli.gpu_readings("GPU-1")
        self.assertEqual(sample, {})
        self.assertIn("unavailable", cli.guard_reason({"max_power": 125}, sample))
        self.assertEqual(cli.guard_reason({"telemetry": True}, sample), "")
        self.assertIn("power", cli.guard_reason({"max_power": 125}, {"power_w": 125}))

    def test_battery_guard_requires_linux_status(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            supplies = Path(root)
            self.assertFalse(cli.battery_ready(supplies))
            battery = supplies / "BAT0"
            battery.mkdir()
            (battery / "type").write_text("Battery")
            (battery / "status").write_text("Discharging")
            self.assertFalse(cli.battery_ready(supplies))
            (battery / "status").write_text("Charging")
            self.assertTrue(cli.battery_ready(supplies))
            (battery / "scope").write_text("Device")
            self.assertFalse(cli.battery_ready(supplies))

    def test_monitor_and_report_are_independent(self) -> None:
        for options, reads, shares, stops in [
            ({}, False, False, False),
            ({"max_temp": 72}, True, False, True),
            ({"telemetry": True}, True, True, False),
        ]:
            with self.subTest(options=options), tempfile.TemporaryDirectory() as root:
                config = Path(root) / "config"
                config.write_text(
                    json.dumps(
                        {
                            "url": "http://localhost",
                            "key": "k",
                            "memory_gib": 4,
                            "gpu_uuid": "GPU-1",
                            **options,
                        }
                    )
                )
                with (
                    mock.patch.multiple(cli, HELPER_CONFIG=config, STATE=Path(root)),
                    mock.patch.object(cli, "game_running", return_value=False),
                    mock.patch.object(
                        cli, "gpu_readings", return_value={"temperature_c": 80}
                    ) as readings,
                ):
                    helper = cli.Helper()
                    attempt = mock.Mock(
                        id="j",
                        number=1,
                        lease_until=0,
                    )
                    attempt.spec = {"owner": "user", "image": "im"}
                    helper.attempt = attempt
                    with mock.patch.object(
                        helper.ending, "wait", side_effect=lambda _: helper.ending.set()
                    ):
                        helper.watch_owner()
                    self.assertEqual(readings.called, reads)
                    self.assertEqual(attempt.stop.called, stops)
                    helper.ending.clear()
                    with (
                        mock.patch.object(helper.api, "call", return_value={}) as poll,
                        mock.patch.object(
                            helper, "obey", side_effect=lambda *_: helper.ending.set()
                        ),
                    ):
                        helper.poll_forever()
                    body = poll.call_args.args[2]
                    self.assertEqual("telemetry" in body, shares)
                    if shares:
                        self.assertEqual(body["telemetry"], {"temperature_c": 80})
