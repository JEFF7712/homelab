"""Recurring submissions retain authorization and queue semantics."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

APP = Path(__file__).resolve().parents[1] / "gitops/gpu-hub/app"
sys.path.insert(0, str(APP))

import hub  # noqa: E402
import timed_jobs  # noqa: E402


class TimedJobsTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.now = 1_000_000.0
        self.hub = hub.Hub(Path(directory.name), clock=lambda: self.now)
        self.addCleanup(self.hub.db.close)
        self.hub.db.executescript(timed_jobs.SCHEMA)
        self.user = self.join("alex")
        self.template = self.hub.submit(
            self.user, {"image": "python", "env": {"A": "secret"}}
        )
        self.hub.cancel(self.user, self.template)

    def join(self, name: str) -> Any:
        code = self.hub.invite(name).split("#join=")[1]
        return self.hub.person(self.hub.join(code)["key"])

    def create(self, **kwargs: Any) -> str:
        return timed_jobs.route(
            self.hub,
            self.user,
            "POST",
            [],
            {"template": self.template, "first": self.now, **kwargs},
        )["id"]

    def status(self) -> dict[str, Any]:
        (row,) = timed_jobs.route(self.hub, self.user, "GET", [], {})
        return row

    def test_once_survives_template_pruning_and_never_repeats(self) -> None:
        self.create(first=self.now + 10)
        timed_jobs.tick(self.hub)
        self.assertIsNone(self.status()["last_job"])
        self.hub.db.execute("delete from jobs where id=?", (self.template,))
        self.now += 10
        timed_jobs.tick(self.hub)
        job = self.status()["last_job"]
        self.assertEqual(
            self.hub.spec(self.hub.job(self.user, job))["env"], {"A": "secret"}
        )
        self.assertFalse(self.status()["enabled"])
        self.assertNotIn("secret", str(self.status()))
        self.hub.cancel(self.user, job)
        timed_jobs.tick(self.hub)
        self.assertEqual(self.status()["last_job"], job)

    def test_no_backfill_no_overlap_and_disable(self) -> None:
        schedule = self.create(interval_hours=1)
        self.now += 20 * 3600 + 1
        timed_jobs.tick(self.hub)
        timed_jobs.tick(self.hub)
        job = self.status()["last_job"]
        self.assertEqual(self.status()["next_run"], self.now + 3599)
        self.assertEqual(len(self.hub.all("select id from jobs")), 2)
        self.now += 3600
        timed_jobs.tick(self.hub)
        self.assertEqual(self.status()["last_job"], job)
        self.assertIn("skipped", self.status()["note"])
        self.hub.cancel(self.user, job)
        self.now += 3600
        timed_jobs.tick(self.hub)
        self.assertNotEqual(self.status()["last_job"], job)
        timed_jobs.route(self.hub, self.user, "DELETE", [schedule], {})
        self.assertFalse(self.status()["enabled"])
        self.create()
        timed_jobs.tick(self.hub)
        self.assertEqual(len(self.hub.all("select id from jobs")), 3)

    def test_human_and_owner_only(self) -> None:
        agent = self.hub.person(self.hub.add_agent_key(self.user, "agent"))
        with self.assertRaises(hub.Refused):
            timed_jobs.route(self.hub, agent, "GET", [], {})
        other = self.join("sam")
        with self.assertRaises(hub.Refused):
            timed_jobs.route(
                self.hub,
                other,
                "POST",
                [],
                {"template": self.template, "first": self.now},
            )
        schedule = self.create()
        with self.assertRaises(hub.Refused):
            timed_jobs.route(self.hub, other, "DELETE", [schedule], {})

    def test_invalid_or_duplicated_schedules(self) -> None:
        for details in (
            {"interval_hours": 0},
            {"interval_hours": True},
            {"interval_hours": 8761},
            {"first": float("nan")},
            {"first": self.now - 100},
            {"first": self.now + 400 * 86400},
        ):
            with self.subTest(details=details), self.assertRaises(hub.Refused):
                self.create(**details)
        self.create()
        with self.assertRaises(hub.Refused):
            self.create()

    def test_replaced_key_disables_future_runs(self) -> None:
        self.create(interval_hours=2)
        self.user = self.join("alex")
        timed_jobs.tick(self.hub)
        self.assertFalse(self.status()["enabled"])
        self.assertIsNone(self.status()["last_job"])

    def test_expired_key_cannot_dispatch(self) -> None:
        self.create(interval_hours=2)
        self.hub.db.execute(
            "insert into key_policy values (?,'personal',?,null)",
            (self.user["key_hash"], self.now),
        )
        timed_jobs.tick(self.hub)
        self.assertEqual(len(self.hub.all("select id from jobs")), 1)
        self.assertIsNone(self.hub.one("select next_run from schedules")["next_run"])

    def test_missing_input_disables_and_reports(self) -> None:
        self.hub.write_file("alex", "dataset", {"total": "1"}, b"x")
        job = self.hub.submit(self.user, {"image": "python", "inputs": ["dataset"]})
        self.hub.cancel(self.user, job)
        self.create(template=job, interval_hours=1)
        self.hub.delete_files("alex", "dataset")
        timed_jobs.tick(self.hub)
        self.assertFalse(self.status()["enabled"])
        self.assertIn("missing", self.status()["note"])
