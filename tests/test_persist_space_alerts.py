from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

import yaml

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "gitops/observability/kube-prometheus-stack/persist-space-rules.yaml"
RELEASE = ROOT / "gitops/observability/kube-prometheus-stack/release.yaml"
KUSTOMIZATION = ROOT / "gitops/observability/kustomization.yaml"


class PersistSpaceAlertTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rules = yaml.safe_load(RULES.read_text())
        cls.release = yaml.safe_load(RELEASE.read_text())

    def _alerts(self) -> dict:
        alerts = {}
        for group in self.rules["spec"]["groups"]:
            for rule in group["rules"]:
                if "alert" in rule:
                    alerts[rule["alert"]] = rule
        return alerts

    def test_persist_warning_fires_at_eighty_percent(self) -> None:
        rule = self._alerts()["PersistSpaceWarning"]
        self.assertEqual(rule["labels"]["severity"], "warning")
        self.assertIn('mountpoint="/persist"', rule["expr"])
        self.assertIn('job="homelab-04-node"', rule["expr"])
        self.assertIn("0.80", rule["expr"])

    def test_persist_critical_pages(self) -> None:
        alerts = self._alerts()
        critical = alerts["PersistSpaceCritical"]
        self.assertEqual(critical["labels"]["severity"], "critical")
        self.assertIn("0.90", critical["expr"])

    def test_scrape_and_routing_wire_alerts_to_ntfy(self) -> None:
        scrape_configs = self.release["spec"]["values"]["prometheus"]["prometheusSpec"][
            "additionalScrapeConfigs"
        ]
        host_jobs = [
            job for job in scrape_configs if job["job_name"] == "homelab-04-node"
        ]
        self.assertEqual(len(host_jobs), 1)
        targets = host_jobs[0]["static_configs"][0]["targets"]
        self.assertIn("10.0.30.14:9101", targets)

        config = self.release["spec"]["values"]["alertmanager"]["config"]
        receivers = {receiver["name"] for receiver in config["receivers"]}
        self.assertIn("ntfy-default", receivers)
        self.assertIn("ntfy-critical", receivers)
        self.assertIn("critical", receivers)
        inhibits = config["inhibit_rules"]
        self.assertTrue(
            any(
                rule.get("source_matchers") == ['alertname = "PersistSpaceCritical"']
                and rule.get("target_matchers") == ['alertname = "PersistSpaceWarning"']
                for rule in inhibits
            )
        )

    def test_critical_alerts_routed_to_resend_email(self) -> None:
        spec = self.release["spec"]["values"]["alertmanager"]
        self.assertIn("alertmanager-resend-smtp", spec["alertmanagerSpec"]["secrets"])
        config = spec["config"]
        routes = config["route"]["routes"]
        critical_routes = [
            r
            for r in routes
            if any('severity = "critical"' in m for m in r.get("matchers", []))
        ]
        self.assertEqual(len(critical_routes), 1)
        self.assertEqual(critical_routes[0]["receiver"], "critical")

        by_name = {r["name"]: r for r in config["receivers"]}
        self.assertIn("critical", by_name)
        email_configs = by_name["critical"].get("email_configs", [])
        self.assertEqual(len(email_configs), 1)
        email = email_configs[0]
        self.assertEqual(email["to"], "rupanpandyan@gmail.com")
        self.assertEqual(email["from"], "Homelab Alerts <alerts@rupan.dev>")
        self.assertEqual(email["smarthost"], "smtp.resend.com:587")
        self.assertEqual(email["auth_username"], "resend")
        self.assertEqual(
            email["auth_password_file"],
            "/etc/alertmanager/secrets/alertmanager-resend-smtp/password",
        )
        self.assertTrue(email["send_resolved"])
        self.assertTrue(email["require_tls"])

    def test_rules_file_is_reconciled(self) -> None:
        kustomization = yaml.safe_load(KUSTOMIZATION.read_text())
        self.assertIn(
            "kube-prometheus-stack/persist-space-rules.yaml",
            kustomization["resources"],
        )


class PersistSpacePromtoolTests(unittest.TestCase):
    """Behavioral PromQL cases run against the reconciled rules file."""

    POINTS = 30
    SIZE_GIB = 100
    FS_LABELS: ClassVar[dict] = {"job": "homelab-04-node", "mountpoint": "/persist"}

    @classmethod
    def setUpClass(cls) -> None:
        if shutil.which("promtool") is None:
            raise unittest.SkipTest("promtool is required for behavioral PromQL cases")
        cls.groups = yaml.safe_load(RULES.read_text())["spec"]["groups"]

    def _rule(self, alertname: str) -> dict:
        for group in self.groups:
            for rule in group["rules"]:
                if rule.get("alert") == alertname:
                    return rule
        raise KeyError(alertname)

    def _run_case(self, name, avail_gib, expectations) -> None:
        # Expectations are (alertname, labels) with None meaning silence.
        # Promtool compares full labels and annotations, so firing alerts
        # carry the complete series label set plus the rule's annotations.
        tmp = Path(tempfile.mkdtemp(prefix="persist-promtool-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "rules.yaml").write_text(yaml.safe_dump({"groups": self.groups}))
        series = [
            {
                "series": 'node_filesystem_avail_bytes{job="homelab-04-node",mountpoint="/persist"}',
                "values": f"{avail_gib}+0x{self.POINTS - 1}",
            },
            {
                "series": 'node_filesystem_size_bytes{job="homelab-04-node",mountpoint="/persist"}',
                "values": f"{self.SIZE_GIB}+0x{self.POINTS - 1}",
            },
        ]
        alert_tests = []
        for alertname, labels in expectations:
            if labels is None:
                exp_alerts: list = []
            else:
                exp_alerts = [
                    {
                        "exp_labels": labels,
                        "exp_annotations": self._rule(alertname)["annotations"],
                    }
                ]
            alert_tests.append(
                {
                    "eval_time": "20m",
                    "alertname": alertname,
                    "exp_alerts": exp_alerts,
                }
            )
        (tmp / "test.yaml").write_text(
            yaml.safe_dump(
                {
                    "rule_files": ["rules.yaml"],
                    "evaluation_interval": "1m",
                    "tests": [
                        {
                            "interval": "1m",
                            "input_series": series,
                            "alert_rule_test": alert_tests,
                        }
                    ],
                }
            )
        )
        proc = subprocess.run(
            ["promtool", "test", "rules", str(tmp / "test.yaml")],
            capture_output=True,
            text=True,
            cwd=tmp,
            timeout=120,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"{name}:\n{proc.stdout}\n{proc.stderr}")

    def test_healthy_filesystem_fires_nothing(self) -> None:
        self._run_case(
            "healthy",
            50,
            [
                ("PersistSpaceWarning", None),
                ("PersistSpaceCritical", None),
            ],
        )

    def test_warning_fires_at_81_percent_used(self) -> None:
        self._run_case(
            "warning",
            19,
            [
                (
                    "PersistSpaceWarning",
                    {**self.FS_LABELS, "severity": "warning"},
                ),
                ("PersistSpaceCritical", None),
            ],
        )

    def test_critical_fires_at_91_percent_used(self) -> None:
        self._run_case(
            "critical",
            9,
            [
                (
                    "PersistSpaceWarning",
                    {**self.FS_LABELS, "severity": "warning"},
                ),
                (
                    "PersistSpaceCritical",
                    {**self.FS_LABELS, "severity": "critical"},
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
