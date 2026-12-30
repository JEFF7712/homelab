import json
import unittest
from unittest.mock import patch

from flake.modules import mcp_host_reader as reader


class ReaderTest(unittest.TestCase):
    def test_rejected_before_dispatch(self) -> None:
        with (
            patch.object(reader, "command") as command,
            patch.object(reader, "ZFS", ""),
        ):
            for raw in (
                "",
                "id",
                "[]",
                "{}",
                '{"op":"shell"}',
                '{"op":"zfs_status"}',
                '{"op":"host_overview","path":"/tmp"}',
                '{"op":"journal","unit":"ssh.service","since":-1}',
            ):
                with self.assertRaises((ValueError, KeyError, TypeError)):
                    reader.dispatch(raw)
            for unit in (
                "--help",
                "ssh.service;id",
                "*.service",
                "../a.service",
                "x.service\n",
                "x" * 97 + ".service",
            ):
                with self.assertRaises(ValueError):
                    reader.dispatch(json.dumps({"op": "unit_status", "unit": unit}))
            command.assert_not_called()

    def test_status_argv(self) -> None:
        with patch.object(reader, "command", return_value="ok") as command:
            reader.dispatch('{"op":"unit_status","unit":"restic-backup.service"}')
            self.assertEqual(
                command.call_args_list[0].args[-2:], ("--", "restic-backup.service")
            )
            self.assertIn("--unit=restic-backup.service", command.call_args.args)

    def test_nas_pool(self) -> None:
        with (
            patch.object(reader, "command", return_value="ok") as command,
            patch.object(reader, "ZFS", "/store/bin"),
        ):
            with self.assertRaises(ValueError):
                reader.dispatch('{"op":"zfs_status","pool":"-a"}')
            command.assert_not_called()
            reader.dispatch('{"op":"zfs_status","pool":"tank"}')
            command.assert_any_call("/store/bin/zpool", "status", "-x", "tank")
