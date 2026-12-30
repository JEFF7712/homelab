"""Offline checks for the signed updater and optional lender features."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_gpu_hub import cli

SIGNER = Path(__file__).resolve().parents[1] / "scripts/gpu_node/sign-release.py"


class LenderTools(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "requires OpenSSH")
    def test_signed_release_accepts_only_matching_newer_bytes(self) -> None:
        key = self.root / "release"
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-f", str(key), "-N", ""], check=True
        )
        public = cli.release_key(key.with_suffix(".pub"))
        source = self.root / "gpu_pool_cli.py"
        source.write_bytes(b"print('new')\n")
        subprocess.run(
            [
                sys.executable,
                str(SIGNER),
                "--serial",
                "3",
                "--key",
                str(key),
                "--app",
                str(self.root),
            ],
            check=True,
        )

        def download(url, suffix, limit):
            return (
                (self.root / ("gpu-pool" + suffix)).read_bytes()
                if suffix
                else source.read_bytes()
            )

        with mock.patch.object(cli, "release_bytes", side_effect=download):
            self.assertEqual(
                cli.signed_release("https://local", public, 2), (3, source.read_bytes())
            )
            self.assertEqual(cli.signed_release("https://local", public, 3), (3, b""))
            with self.assertRaisesRegex(cli.Failure, "older"):
                cli.signed_release("https://local", public, 4)
            source.write_bytes(b"changed")
            with self.assertRaisesRegex(cli.Failure, "match"):
                cli.signed_release("https://local", public, 2)
            (self.root / "gpu-pool.release.json").write_bytes(b"{}")
            with self.assertRaisesRegex(cli.Failure, "signature"):
                cli.signed_release("https://local", public, 2)

    def test_idle_handshake_and_rollback(self) -> None:
        installed = self.root / "client"
        config = self.root / "helper.json"
        initial = {"release_key": "test", "release_serial": 3, "url": "https://local"}
        ready = self.root / "update-ready"
        for mode in ("busy", "ok", "stale"):
            installed.write_bytes(b"old")
            config.write_text(json.dumps(initial))

            def tick(delay):
                if mode != "busy":
                    serial = (
                        3
                        if mode == "stale"
                        else json.loads(config.read_text())["release_serial"]
                    )
                    ready.write_text(
                        (self.root / "updating").read_text() + ":" + str(serial)
                    )

            with (
                self.subTest(mode=mode),
                mock.patch.multiple(
                    cli, STATE=self.root, INSTALLED=installed, HELPER_CONFIG=config
                ),
                mock.patch.object(cli, "signed_release", return_value=(4, b"new")),
                mock.patch.object(cli.time, "sleep", side_effect=tick),
                mock.patch.object(cli.subprocess, "run") as systemctl,
            ):
                if mode == "stale":
                    with self.assertRaisesRegex(cli.Failure, "did not start"):
                        cli.apply_update()
                else:
                    cli.apply_update()
                self.assertEqual(
                    installed.read_bytes(), b"new" if mode == "ok" else b"old"
                )
                self.assertEqual(
                    json.loads(config.read_text())["release_serial"],
                    4 if mode == "ok" else 3,
                )
                self.assertFalse(cli.update_requested())
                self.assertEqual(
                    systemctl.call_count, {"busy": 0, "ok": 1, "stale": 2}[mode]
                )

    def test_wake_only_uses_configured_unicast_address(self) -> None:
        (self.root / "wake.json").write_text(
            json.dumps({"lab": "02:03:04:05:06:07", "bad": "ff:ff:ff:ff:ff:ff"})
        )
        with (
            mock.patch.object(cli, "config_folder", return_value=self.root),
            mock.patch.object(cli.socket, "socket") as socket,
        ):
            for name in ("unknown", "bad", "02:03:04:05:06:07"):
                with self.assertRaises(cli.Failure):
                    cli.wake(name)
            socket.assert_not_called()
            cli.main(["wake", "lab"])
            sent = socket.return_value.__enter__.return_value.sendto
            sent.assert_called_once_with(
                bytes([255]) * 6 + bytes([2, 3, 4, 5, 6, 7]) * 16,
                ("255.255.255.255", 9),
            )

    def test_laptop_on_battery_never_starts_a_gpu_probe(self) -> None:
        config = self.root / "config"
        config.write_text(
            json.dumps(
                {
                    "profile": "laptop",
                    "url": "local",
                    "key": "k",
                    "gpu_uuid": "GPU-A",
                    "gpu_busy": 30,
                    "telemetry": True,
                }
            )
        )
        with (
            mock.patch.multiple(cli, STATE=self.root, HELPER_CONFIG=config),
            mock.patch.object(cli, "laptop_ready", return_value="waiting for AC power"),
            mock.patch.object(cli, "game_running", return_value=False),
            mock.patch.object(cli, "gpu_busy") as busy,
            mock.patch.object(cli, "gpu_readings") as readings,
        ):
            helper = cli.Helper()
            with mock.patch.object(
                helper.ending, "wait", side_effect=lambda _: helper.ending.set()
            ):
                helper.watch_owner()
            self.assertIn("AC power", helper.paused)
            busy.assert_not_called()
            readings.assert_not_called()

    def test_activity_excludes_the_job_and_local_process_guard_uses_only_names(
        self,
    ) -> None:
        with (
            mock.patch.object(
                cli.subprocess,
                "run",
                side_effect=[
                    mock.Mock(stdout="1\n"),
                    mock.Mock(stdout="1 1 C 70 10\n"),
                    mock.Mock(stdout="1\n"),
                    mock.Mock(stdout="1 1 C 70 10\n"),
                    mock.Mock(stdout="1\n"),
                    mock.Mock(stdout="1 1 C - -\n"),
                ],
            ),
            mock.patch.object(
                Path,
                "stat",
                side_effect=[mock.Mock(st_uid=cli.JOB_USER), mock.Mock(st_uid=1000)],
            ),
        ):
            self.assertFalse(cli.gpu_busy("GPU-A", 30))
            self.assertTrue(cli.gpu_busy("GPU-A", 30))
            self.assertIsNone(cli.gpu_busy("GPU-A", 30))
        process = self.root / "42"
        process.mkdir()
        (process / "cmdline").write_bytes(b"/bin/game\0argument\0")
        self.assertTrue(cli.game_running(self.root, ("game",)))
        self.assertFalse(cli.game_running(self.root, ("argument",)))

    def test_benchmark_is_bounded_and_isolated(self) -> None:
        compile(cli.BENCHMARK_CODE, "benchmark", "exec")
        measurement = {"kind": "sgemm-2048-v1", "gflops": 5000.0, "measured_at": 42}
        with mock.patch.object(
            cli, "docker", side_effect=[json.dumps(measurement), ""]
        ) as docker:
            self.assertEqual(cli.benchmark({"gpu_uuid": "GPU-A"}), measurement)
            call = docker.call_args_list[0]
            self.assertEqual(call.kwargs["timeout"], 600)
            for arg in (
                "--network=none",
                "--cap-drop=ALL",
                "--read-only",
                "--gpus=device=GPU-A",
                cli.BENCHMARK_IMAGE,
            ):
                self.assertIn(arg, call.args)
            self.assertEqual(docker.call_args.args[0], "rm")
