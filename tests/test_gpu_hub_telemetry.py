import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_gpu_hub import cli


class TelemetryTests(unittest.TestCase):
    def test_device_selection_and_missing_readings(self) -> None:
        with mock.patch.object(
            subprocess,
            "run",
            return_value=mock.Mock(
                returncode=0, stdout="72, 139.80, 80, [N/A], 580.55.01, 8.6\n"
            ),
        ) as run:
            sample = cli.gpu_readings("GPU-1")
        self.assertIn("--id=GPU-1", run.call_args.args[0])
        self.assertEqual(
            sample,
            {
                "temperature_c": 72,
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
