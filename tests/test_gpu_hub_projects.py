"""Sharing is explicit and charged per importer while bytes stay immutable."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

APP = Path(__file__).resolve().parents[1] / "gitops/gpu-hub/app"
sys.path.insert(0, str(APP))

import hub  # noqa: E402
import projects  # noqa: E402


class ProjectTests(unittest.TestCase):
    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.hub = hub.Hub(Path(root.name))
        self.addCleanup(self.hub.db.close)
        self.hub.db.executescript(projects.SCHEMA)
        for name in ("alex", "sam", "kate"):
            self.hub.invite(name)
        self.call("alex", "POST", name="render", members=["sam"])
        self.hub.write_file("alex", "model/v1", {"total": "4"}, b"data")
        self.call("alex", "POST", "render/share", label="demo", path="model")

    def call(
        self,
        who: str,
        method: str,
        endpoint: str = "",
        *,
        quota: int = 10,
        agent: bool = False,
        **body: Any,
    ) -> Any:
        return projects.route(
            self.hub,
            {"name": who, "agent": agent},
            method,
            endpoint.split("/") if endpoint else [],
            body,
            quota,
            100,
        )

    def test_explicit_import_is_an_independent_copy(self) -> None:
        self.assertEqual(self.hub.list_files("sam", ""), [])
        (project,) = self.call("sam", "GET")
        self.assertEqual(project["members"], ["alex", "sam"])
        self.assertNotIn("source", project["shares"][0])
        self.call("sam", "POST", "render/import", label="demo", destination="scene")
        self.assertEqual(self.hub.used("sam"), 4)
        self.assertEqual(self.hub.artifacts.usage()[0], 4)
        self.call("alex", "DELETE", "render/shares/demo")
        self.hub.delete_files("alex", "model")
        self.hub.artifacts.collect()
        blob = self.hub.one(
            "select blob from entries where person='sam' and path='scene/v1'"
        )["blob"]
        self.assertEqual((self.hub.data / blob).read_bytes(), b"data")

    def test_agents_and_non_members_cannot_share_or_import(self) -> None:
        self.assertEqual(self.call("kate", "GET"), [])
        for key, agent in (("sam", True), ("kate", False)):
            with self.assertRaises(hub.Refused):
                self.call(
                    key,
                    "POST",
                    "render/import",
                    agent=agent,
                    label="demo",
                    destination="scene",
                )
        with self.assertRaises(hub.Refused):
            self.call("sam", "PATCH", "render", members=["kate"])
        with self.assertRaises(hub.Refused):
            self.call("sam", "DELETE", "render/shares/demo")
        self.call("alex", "PATCH", "render", members=[])
        self.assertEqual(self.call("sam", "GET"), [])

    def test_import_rejects_reserved_destinations_overwrites_and_changed_sources(
        self,
    ) -> None:
        self.hub.write_file("sam", "scene/keep", {"total": "1"}, b"x")
        for dest in (
            "../scene",
            "jobs/output",
            "agents/test",
            "scene",
            "scene/keep/child",
        ):
            with self.assertRaises(hub.Refused):
                self.call(
                    "sam", "POST", "render/import", label="demo", destination=dest
                )
        self.hub.write_file("alex", "model/private", {"total": "1"}, b"x")
        with self.assertRaisesRegex(hub.Refused, "source changed"):
            self.call("sam", "POST", "render/import", label="demo", destination="new")
        self.assertEqual(self.hub.used("sam"), 1)

    def test_import_honors_reservations_and_rejects_aliases(self) -> None:
        self.hub.write_file("sam", "upload", {"total": "7"}, b"x")
        with self.assertRaisesRegex(hub.Refused, "quota"):
            self.call("sam", "POST", "render/import", label="demo", destination="dest")
        self.assertEqual(self.hub.list_files("sam", ""), [])
        self.call(
            "sam", "POST", "render/import", label="demo", destination="dest", quota=11
        )
        with self.assertRaises(hub.Refused):
            self.call(
                "sam",
                "POST",
                "render/import",
                label="demo",
                destination="alias",
                quota=100,
            )

    def test_removal_clears_project_and_shares(self) -> None:
        with self.hub.change() as db:
            projects.remove_person(db, "alex")
        self.assertEqual(self.call("sam", "GET"), [])
        self.assertEqual(self.hub.all("select * from project_shares"), [])
