from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from typing import Any
from unittest import mock

from scripts.agent import ci

LOG = "\n".join(f"line {number}" for number in range(100))


def pipeline(number: int, state: str) -> dict[str, Any]:
    return {
        "number": number,
        "event": "push",
        "status": state,
        "commit": "a" * 40,
        "started": 100,
        "finished": 165,
        "workflows": [
            {
                "name": "validate",
                "children": [
                    {"id": 1, "name": "clone", "state": "success"},
                    {"id": 2, "name": "checks", "state": state},
                ],
            }
        ],
    }


class AgentCiTest(unittest.TestCase):
    def run_ci(self, runs: list[dict[str, Any]], *arguments: str):
        client = mock.Mock()
        client.pipelines_for.return_value = runs
        client.pipeline.side_effect = lambda number: next(
            run for run in runs if run["number"] == number
        )
        client.step_log.return_value = LOG
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(ci, "Woodpecker", return_value=client),
            mock.patch.object(ci, "resolve", return_value="a" * 40),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = ci.main(list(arguments))
        return code, out.getvalue(), err.getvalue()

    def test_a_failure_prints_the_end_of_the_failing_step_and_exits_nonzero(self):
        code, out, _ = self.run_ci([pipeline(7, "failure")], "--tail", "2")
        self.assertEqual(code, 1)
        self.assertIn("#7 push failure 1m05s", out)
        self.assertIn("--- validate/checks (failure)\nline 98\nline 99\n", out)
        self.assertNotIn("line 97", out)
        self.assertNotIn("clone", out)

    def test_success_is_quiet_and_a_named_step_prints_whole(self):
        code, out, _ = self.run_ci([pipeline(7, "success")])
        self.assertEqual((code, len(out.splitlines())), (0, 1))
        code, out, _ = self.run_ci([pipeline(7, "success")], "7", "--step", "checks")
        self.assertEqual(code, 0)
        self.assertIn("line 0\n", out)

    def test_an_absent_run_or_step_is_an_error_that_says_what_exists(self):
        code, _, err = self.run_ci([])
        self.assertEqual(code, 2)
        self.assertIn("was it pushed?", err)
        code, _, err = self.run_ci([pipeline(7, "success")], "--step", "nope")
        self.assertEqual(code, 2)
        self.assertIn("steps: checks, clone", err)


if __name__ == "__main__":
    unittest.main()
