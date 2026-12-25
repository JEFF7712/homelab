from __future__ import annotations

import json
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "gitops/observability/kube-prometheus-stack/cluster-rules.yaml"


class SmartAlertTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        data = yaml.safe_load(RULES.read_text())
        cls.alerts = {}
        for group in data.get("spec", {}).get("groups", []):
            for rule in group.get("rules", []):
                if "alert" in rule:
                    cls.alerts[rule["alert"]] = rule

    def test_ssd_wear_warns_before_the_rated_life_ends(self) -> None:
        wear = self.alerts["SmartNvmeWearHigh"]
        self.assertIn("smartctl_device_percentage_used > 80", wear["expr"])

    def test_every_lan_host_is_scraped_for_drive_health(self) -> None:
        release = yaml.safe_load((RULES.parent / "release.yaml").read_text())["spec"][
            "values"
        ]["prometheus"]["prometheusSpec"]
        scraped = {
            entry["labels"]["host"]
            for job in release["additionalScrapeConfigs"]
            if job["job_name"].endswith("smartctl")
            for entry in job["static_configs"]
        }
        fleet = json.loads((ROOT / "inventory/fleet.json").read_text())["hosts"]
        self.assertEqual(scraped, set(fleet))

    def test_temperature_alerts_filter_by_current_temperature(self) -> None:
        high = self.alerts["SmartDeviceTemperatureHigh"]
        self.assertEqual(high["labels"]["severity"], "warning")
        self.assertIn(
            'smartctl_device_temperature{temperature_type="current"} > 60', high["expr"]
        )

        critical = self.alerts["SmartDeviceTemperatureCritical"]
        self.assertEqual(critical["labels"]["severity"], "critical")
        self.assertIn(
            'smartctl_device_temperature{temperature_type="current"} > 70',
            critical["expr"],
        )
