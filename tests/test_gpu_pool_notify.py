import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.gpu_node import notify

CONFIG = {
    "owner": "sam",
    "topic": "gpu-pool-example1",
    "ntfy_token": "tk_example",
}


class Notifications(unittest.TestCase):
    def test_require_private_config_and_reject_path(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "notify.json"
            path.write_text(json.dumps(CONFIG))
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                notify.settings(path)
            path.chmod(0o600)
            self.assertEqual(notify.settings(path), CONFIG)
            path.write_text(json.dumps(dict(CONFIG, topic="gpu-pool-test/other")))
            with self.assertRaises(ValueError):
                notify.settings(path)

    @patch.object(
        notify.cli,
        "saved_api",
        return_value=notify.cli.Api("https://gpu.rupan.dev", "gp_example"),
    )
    def test_only_owned_transitions_and_no_job_data(self, _saved_api) -> None:
        job = dict(
            owner="sam", mine=True, id="secret", state="running", command="private"
        )
        status = dict(me={"name": "sam"}, jobs=[job])
        with patch.object(
            notify, "request", return_value=json.dumps(status)
        ) as request:
            previous = notify.poll(CONFIG, None)
            notify.poll(CONFIG, previous)
            self.assertEqual(request.call_count, 2)
            job.update(state="done")
            status["jobs"] += [
                dict(job, mine=False, id="private"),
                dict(job, owner="other", id="other"),
            ]
            request.return_value = json.dumps(status)
            notify.poll(CONFIG, previous)
            request.assert_called_with(
                "ntfy.rupan.dev", "/gpu-pool-example1", "tk_example", b"1 done"
            )
            with self.assertRaises(ValueError):
                notify.poll(dict(CONFIG, owner="alice"), previous)
            self.assertEqual(request.call_count, 5)

    def test_redirect_is_failure(self) -> None:
        with patch.object(notify.http.client, "HTTPSConnection") as https:
            conn = https.return_value
            conn.getresponse.return_value.status = 307
            with self.assertRaises(ValueError):
                notify.request("ntfy.rupan.dev", "/topic", "token", b"1 done")
            conn.request.assert_called_once()
            conn.close.assert_called_once()
