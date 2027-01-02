from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from typing import ClassVar

import yaml

from tests.promtool_helpers import assert_promtool_passes

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "gitops/observability/kube-prometheus-stack/cluster-rules.yaml"


def cluster_alert_group(name: str, alerts: set[str]) -> dict:
    if shutil.which("promtool") is None:
        raise unittest.SkipTest("promtool is required for behavioral PromQL cases")
    groups = yaml.safe_load(RULES.read_text())["spec"]["groups"]
    cluster_group = next(g for g in groups if g["name"] == "cluster.rules")
    rules = [r for r in cluster_group["rules"] if r.get("alert") in alerts]
    for rule in rules:
        rule.pop("annotations", None)
    return {"name": name, "rules": rules}


class BackupAlertTests(unittest.TestCase):
    """Behavior of external backup alerts under promtool."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.group = cluster_alert_group(
            "backup.rules",
            {"ExternalBackupFailed", "ExternalBackupStale", "ExternalBackupMissing"},
        )

    def run_case(
        self,
        series: list[dict],
        eval_time: str,
        expected: dict[str, list[dict[str, str]]],
    ) -> None:
        tests = [
            {
                "eval_time": eval_time,
                "alertname": alertname,
                "exp_alerts": [{"exp_labels": labels} for labels in alert_instances],
            }
            for alertname, alert_instances in expected.items()
        ]
        assert_promtool_passes(self, [self.group], series, tests)

    def test_recent_successful_backup_is_quiet(self) -> None:
        # Eval time is at 2h (7200s). Last success was at 3600s (1 hour ago, fresh). Status = 1.
        series = [
            {
                "series": 'immich_backup_last_status{job="adguard-netbird-01-node"}',
                "values": "1+0x180",
            },
            {
                "series": 'immich_backup_last_success_timestamp_seconds{job="adguard-netbird-01-node"}',
                "values": "3600+0x180",
            },
        ]
        self.run_case(
            series,
            "2h",
            {
                "ExternalBackupFailed": [],
                "ExternalBackupStale": [],
                "ExternalBackupMissing": [],
            },
        )

    def test_failed_backup_fires_alert(self) -> None:
        series = [
            {
                "series": 'immich_backup_last_status{job="adguard-netbird-01-node"}',
                "values": "0+0x180",
            },
            {
                "series": 'immich_backup_last_success_timestamp_seconds{job="adguard-netbird-01-node"}',
                "values": "3600+0x180",
            },
        ]
        self.run_case(
            series,
            "16m",
            {
                "ExternalBackupFailed": [
                    {"job": "adguard-netbird-01-node", "severity": "critical"}
                ],
                "ExternalBackupStale": [],
                "ExternalBackupMissing": [],
            },
        )

    def test_stale_backup_fires_alert(self) -> None:
        # 129600s = 36 hours. If last success was at 0s, at 37h (133200s) it's stale (> 36h).
        # eval_time is 37h.
        series = [
            {
                "series": 'immich_backup_last_status{job="adguard-netbird-01-node"}',
                "values": "1+0x3000",
            },
            {
                "series": 'immich_backup_last_success_timestamp_seconds{job="adguard-netbird-01-node"}',
                "values": "0+0x3000",
            },
        ]
        self.run_case(
            series,
            "37h",
            {
                "ExternalBackupFailed": [],
                "ExternalBackupStale": [
                    {"job": "adguard-netbird-01-node", "severity": "critical"}
                ],
                "ExternalBackupMissing": [],
            },
        )

    def test_missing_metric_fires_alert(self) -> None:
        # No immich_backup_last_success_timestamp_seconds series at all
        series = [
            {
                "series": 'immich_backup_last_status{job="adguard-netbird-01-node"}',
                "values": "1+0x180",
            },
        ]
        self.run_case(
            series,
            "16m",
            {
                "ExternalBackupFailed": [],
                "ExternalBackupStale": [],
                "ExternalBackupMissing": [
                    {"job": "adguard-netbird-01-node", "severity": "critical"}
                ],
            },
        )


class OffsiteBackupAlertTests(unittest.TestCase):
    """The weekly offsite copy tolerates a missed week and a desktop left off."""

    run_case = BackupAlertTests.run_case
    JOB: ClassVar[dict[str, str]] = {
        "job": "adguard-netbird-01-node",
        "severity": "warning",
    }
    SUCCESS = (
        'offsite_backup_last_success_timestamp_seconds{job="adguard-netbird-01-node"}'
    )

    @classmethod
    def setUpClass(cls) -> None:
        cls.group = cluster_alert_group(
            "offsite.rules", {"OffsiteBackupStale", "OffsiteBackupMissing"}
        )

    def test_one_missed_week_is_quiet(self) -> None:
        series = [{"series": self.SUCCESS, "values": "0+0x16000"}]
        self.run_case(
            series, "8d", {"OffsiteBackupStale": [], "OffsiteBackupMissing": []}
        )

    def test_nine_days_without_a_copy_warns(self) -> None:
        series = [{"series": self.SUCCESS, "values": "0+0x16000"}]
        self.run_case(
            series,
            "218h",
            {"OffsiteBackupStale": [self.JOB], "OffsiteBackupMissing": []},
        )

    def test_first_copy_has_ten_days_before_warning(self) -> None:
        series = [
            {
                "series": 'offsite_backup_last_status{job="adguard-netbird-01-node"}',
                "values": "0+0x16000",
            }
        ]
        self.run_case(
            series, "9d", {"OffsiteBackupStale": [], "OffsiteBackupMissing": []}
        )
        self.run_case(
            series,
            "241h",
            {
                "OffsiteBackupStale": [],
                "OffsiteBackupMissing": [self.JOB],
            },
        )


class AgentWorkspaceBackupAlertTests(unittest.TestCase):
    run_case = BackupAlertTests.run_case
    SUCCESS = (
        'agent_workspace_backup_last_success_timestamp_seconds{job="homelab-04-node"}'
    )
    JOB: ClassVar[dict[str, str]] = {"severity": "warning", "job": "homelab-04-node"}

    @classmethod
    def setUpClass(cls) -> None:
        cls.group = cluster_alert_group(
            "agent-workspace-backup.rules", {"AgentWorkspaceBackupStale"}
        )

    def test_warns_after_two_days_or_without_a_metric(self) -> None:
        other = self.SUCCESS.replace("homelab-04", "homelab-05")
        other_job = {**self.JOB, "job": "homelab-05-node"}
        series = [
            {"series": self.SUCCESS, "values": "0+0x6000"},
            {"series": other, "values": "0+0x6000"},
        ]
        both = {"AgentWorkspaceBackupStale": [self.JOB, other_job]}
        self.run_case(series, "47h", {"AgentWorkspaceBackupStale": []})
        self.run_case(series, "50h", both)
        self.run_case([], "2h", both)
        self.run_case(series[:1], "2h", {"AgentWorkspaceBackupStale": [other_job]})


if __name__ == "__main__":
    unittest.main()
