import base64
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flake.modules.woodpecker_latency import collect, sample, summarize


class LatencyTests(unittest.TestCase):
    def test_nested_scope_and_untrusted_module_names(self) -> None:
        row = sample(
            {"created": 10, "finished": 82},
            {"started": 14, "agent_id": 5},
            [
                "CI repository: scoped (changes)",
                "CI repository: full (test)",
                "CI module test_example 3.000s",
                "CI module test_bad/other 2.000s",
                "  40.0s exit=0 artifacts/ci/local/check-python",
                "  41.0s exit=0 artifacts/ci/local/gate cgroup_anon_peak=432MiB cgroup_cpu_throttled=3.2s",
                "[PIPELINE AGE] First timed command started 7.2s after creation",
            ],
        )
        self.assertEqual(row["scope"], "scoped")
        self.assertEqual(row["fields"]["queue"], 4)
        self.assertEqual(row["fields"]["execution"], 68)
        self.assertEqual(row["fields"]["bootstrap"], 3.2)
        self.assertEqual(row["fields"]["lane_python"], 40)
        self.assertEqual(row["fields"]["anon_peak"], 432)
        metrics, modules = summarize([row])
        self.assertEqual(modules, {"test_example": 3})
        self.assertIn(
            'homelab_ci_over_budget{scope="scoped",runner="all",phase="total",stat="p95"} 1',
            metrics,
        )

    def test_cache_reuses_only_finished_samples_and_drops_logs(self) -> None:
        calls = []

        def fetch(request, timeout):
            calls.append(request.full_url)
            if request.full_url.endswith("page=1"):
                data = [
                    dict(
                        number=2,
                        event="push",
                        branch="feature",
                        status="success",
                        created=1,
                        finished=10,
                    ),
                    dict(number=3, event="push", branch="feature", status="killed"),
                ]
            elif "?" in request.full_url:
                data = []
            elif "logs/" in request.full_url:
                data = [
                    {
                        "data": base64.b64encode(
                            b"CI repository: scoped (private text)"
                        ).decode()
                    }
                ]
            else:
                data = {
                    "workflows": [
                        dict(
                            name="validation-v2",
                            started=2,
                            agent_id=1,
                            children=[dict(name="validation-v2", id=4)],
                        )
                    ]
                }
            return io.BytesIO(json.dumps(data).encode())

        with (
            tempfile.TemporaryDirectory() as root,
            patch("urllib.request.urlopen", fetch),
        ):
            for _ in range(2):
                collect("http://localhost", "secret", Path(root))
            self.assertEqual(sum("/logs/" in url for url in calls), 1)
            for path in Path(root).iterdir():
                self.assertNotIn("private text", path.read_text())
                self.assertNotIn("secret", path.read_text())
