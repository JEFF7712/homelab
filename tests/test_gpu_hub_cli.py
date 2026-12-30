"""Exercise the standalone client through its actual argument parser."""

import contextlib
import io
import json
import unittest
from unittest import mock

from tests.test_gpu_hub import IMAGE, cli


class AgentCommands(unittest.TestCase):
    def setUp(self) -> None:
        self.api = mock.Mock(spec=cli.Api)
        patcher = mock.patch.object(cli, "saved_api", return_value=self.api)
        patcher.start()
        self.addCleanup(patcher.stop)

    def invoke(self, *args: str, expected: int = 0) -> str:
        output = io.StringIO()
        with (
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.main(list(args)), expected)
        return output.getvalue()

    def test_plan_is_a_preview_with_the_requested_limits(self) -> None:
        report = {
            "machines": [
                {
                    "name": "pc",
                    "gpu_gib": 12,
                    "memory_gib": 3,
                    "eligible": False,
                    "interrupts": False,
                    "reason": "needs 4 GiB RAM",
                }
            ],
            "queued": 2,
        }
        self.api.call.return_value = report
        args = ["plan", "--gpu-memory", "8", "--memory", "4", "--machine", "pc"]
        self.assertEqual(json.loads(self.invoke(*args, "--json")), report)
        self.api.call.assert_called_once_with(
            "POST",
            "plan",
            {"gpu_gib": 8, "memory_gib": 4, "machine": "pc", "priority": "normal"},
        )
        self.assertIn("needs 4 GiB RAM", self.invoke(*args))

    def test_job_filter_does_not_change_status(self) -> None:
        jobs = [{"id": "a", "mine": True}, {"id": "b", "mine": False}]
        self.api.call.return_value = {"jobs": jobs}
        self.assertEqual(json.loads(self.invoke("jobs", "--mine", "--json")), jobs[:1])
        self.assertEqual(json.loads(self.invoke("status", "--json")), {"jobs": jobs})

    def test_json_wait_emits_one_final_record_without_logs(self) -> None:
        failed = {"state": "failed", "exit_code": 3, "reason": "error"}
        self.api.call.side_effect = [{"state": "running"}, failed]
        with mock.patch.object(cli.time, "sleep"):
            self.assertEqual(
                json.loads(self.invoke("wait", "job", "--json", expected=3)), failed
            )
        self.assertEqual(
            self.api.call.call_args_list, [mock.call("GET", "jobs/job", attempts=8)] * 2
        )

    def test_array_keeps_command_and_uses_a_single_submission(self) -> None:
        self.api.call.return_value = {"ids": ["x", "y"]}
        self.assertEqual(
            self.invoke(
                "run",
                "--after",
                "job",
                "--array",
                "1-2",
                "--prefer-idle",
                "--machine",
                "pc",
                IMAGE,
                "--",
                "python",
                "--after",
                "x",
            ),
            "x\ny\n",
        )
        self.api.call.assert_called_once()
        method, path, body = self.api.call.call_args.args
        self.assertEqual((method, path), ("POST", "arrays"))
        self.assertEqual(body["command"], ["python", "--after", "x"])
        self.assertEqual(
            (
                body["start"],
                body["end"],
                body["machine"],
                body["after"],
                body["prefer_idle"],
            ),
            (1, 2, "pc", "job", True),
        )

    def test_invalid_array_does_not_submit_partial_work(self) -> None:
        for invalid in ("-1", "3-1", "0-100", "0-10000000000", "1-x"):
            with self.subTest(invalid=invalid), self.assertRaises(SystemExit):
                self.invoke("run", "--array", invalid, IMAGE)
        self.api.call.assert_not_called()

    def test_read_commands_do_not_restore_or_resubmit(self) -> None:
        self.api.call.return_value = {"id": "job"}
        for action, suffix in (
            ("inspect", ""),
            ("attempts", "/attempts"),
            ("checkpoints", "/checkpoints"),
        ):
            self.assertEqual(
                json.loads(self.invoke(action, "job", "--json")), {"id": "job"}
            )
            self.api.call.assert_called_with("GET", "jobs/job" + suffix)
        self.invoke("checkpoints", "job", "--restore-previous")
        self.api.call.assert_called_with(
            "POST", "jobs/job/checkpoints", {"generation": "previous"}
        )
        self.assertEqual(self.invoke("rerun", "job"), "job\n")
        self.api.call.assert_called_with("POST", "jobs/job/rerun")
