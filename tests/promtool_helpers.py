from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


def assert_promtool_passes(
    case: unittest.TestCase,
    groups: list[dict],
    series: list[dict],
    alert_rule_test: list[dict],
) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="promtool-"))
    case.addCleanup(shutil.rmtree, tmp, True)
    (tmp / "rules.yaml").write_text(yaml.safe_dump({"groups": groups}))
    (tmp / "test.yaml").write_text(
        yaml.safe_dump(
            {
                "rule_files": ["rules.yaml"],
                "evaluation_interval": "1m",
                "tests": [
                    {
                        "interval": "1m",
                        "input_series": series,
                        "alert_rule_test": alert_rule_test,
                    }
                ],
            }
        )
    )
    result = subprocess.run(
        ["promtool", "test", "rules", str(tmp / "test.yaml")],
        capture_output=True,
        text=True,
        cwd=tmp,
        timeout=120,
        check=False,
    )
    case.assertEqual(result.returncode, 0, result.stdout + result.stderr)
