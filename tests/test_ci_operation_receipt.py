"""An operation's receipt makes a replay of the same validation a no-op."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from scripts.ci import operation

CATALOG = {
    "fixture": {
        "file_secrets": [],
        "environment": {},
        "needs": [],
        "prerequisite": "",
    }
}


class ReceiptTest(unittest.TestCase):
    def run_operation(self, event: str) -> MagicMock:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        authority = Path(directory.name) / "ca.pem"
        authority.write_text("fixture\n")
        environment = {
            "CI_PIPELINE_EVENT": event,
            "STATE_CA_FILE": str(authority),
            "TF_HTTP_USERNAME": "user",
            "TF_HTTP_PASSWORD": "password",
        }
        response = MagicMock()
        response.__enter__.return_value = response
        with (
            patch.dict(os.environ, environment),
            patch.object(operation, "current_source"),
            patch.object(operation.ssl, "create_default_context"),
            patch.object(operation.urllib.request, "urlopen", return_value=response),
            # The receipt exists: this validation already ran the operation.
            patch.object(operation, "transfer", return_value=b"receipt"),
            patch.object(operation.subprocess, "run") as run,
        ):
            operation.run_operation("fixture", CATALOG)
        return run

    def test_a_scheduled_replay_skips_without_failing_or_running(self) -> None:
        self.assertFalse(self.run_operation("cron").called)

    def test_a_deployment_replay_still_fails(self) -> None:
        for event in ("deployment", "manual"):
            with (
                self.subTest(event=event),
                self.assertRaisesRegex(ValueError, "already completed"),
            ):
                self.run_operation(event)


if __name__ == "__main__":
    unittest.main()
