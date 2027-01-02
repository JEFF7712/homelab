from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

from scripts.agent import ship
from scripts.ci.policy import (
    BACKSTOP,
    BACKSTOP_SCHEDULE,
    VALIDATION,
    VALIDATION_COMMAND,
    SourceMirror,
    backstop_state,
    configuration,
    green_branch_push,
    resolve_configuration,
)
from scripts.ci.scope import determine

ROOT = Path(__file__).resolve().parents[1]
HEAD = "b" * 40
MERGE = "e" * 40
CATALOG = json.loads((ROOT / "config/ci/operations.json").read_text())


def pipeline(**overrides: Any) -> dict[str, Any]:
    item = {
        "number": 12,
        "commit": HEAD,
        "event": "push",
        "branch": "feat/x",
        "status": "success",
        "finished": 1000,
    }
    item.update(overrides)
    return item


def green(number: int) -> dict[str, Any]:
    return {"workflows": [{"name": VALIDATION, "state": "success"}]}


def request(ref: str, commit: str) -> dict[str, Any]:
    return {
        "repo": {"id": 1, "owner": "JEFF7712", "name": "homelab"},
        "pipeline": {
            "id": 7,
            "number": 7,
            "event": "push",
            "ref": ref,
            "commit": commit,
            "author": "homelab-agent",
        },
        "netrc": {"login": "reader", "password": "token"},
    }


def workflows(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        config["name"].removesuffix(".yaml"): yaml.safe_load(config["data"])
        for config in result["configs"]
    }


class ConfigurationTest(unittest.TestCase):
    def test_main_push_without_a_match_validates(self) -> None:
        step = workflows(
            configuration(request("refs/heads/main", MERGE), CATALOG, current=MERGE)
        )[VALIDATION]["steps"][0]
        self.assertIn(VALIDATION_COMMAND, step["commands"])


class MirrorReuseTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.origin = self.root / "origin"
        self.origin.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.commit("README.md", "baseline")
        self.git("checkout", "-q", "-b", "feature")
        self.commit("gitops/site.yaml", "feature")
        self.mirror = SourceMirror(self.root / "mirror.git", remote=str(self.origin))

    def git(self, *args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=self.origin, text=True
        ).strip()

    def commit(self, name: str, message: str) -> None:
        path = self.origin / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(message + "\n")
        self.git("add", name)
        self.git("commit", "-qm", message)

    def merge_into_main(self) -> str:
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "--no-edit", "feature")
        return self.git("rev-parse", "HEAD")

    def resolve(
        self,
        ref: str,
        commit: str,
        pipelines: list[dict[str, Any]],
        backstop: str = "",
        backstop_commit: str = "",
        cron: str = "",
    ) -> Any:
        history = [
            pipeline(
                number=900,
                branch="main",
                event="cron",
                sender=BACKSTOP_SCHEDULE,
                commit=backstop_commit,
            )
        ]
        incoming = request(ref, commit)
        if cron:
            incoming["pipeline"].update(event="cron", cron=cron)

        def fake_api(url: str, token: str) -> Any:
            del token
            if "branches/main" in url:
                return {"commit": {"id": self.git("rev-parse", "main")}}
            if url.endswith("/pipelines?perPage=50"):
                return pipelines
            if "pipelines?branch=main" in url:
                return history
            if url.endswith("/pipelines/900"):
                return {"workflows": [{"name": BACKSTOP, "state": backstop}]}
            return green(0)

        with (
            patch("scripts.ci.policy.api", side_effect=fake_api),
            patch.dict(os.environ, {"POLICY_API_TOKEN": "t"}),
        ):
            return workflows(
                resolve_configuration(incoming, CATALOG, (), (), self.mirror)
            )

    def test_an_up_to_date_branch_is_reused_by_its_merge(self) -> None:
        head = self.git("rev-parse", "feature")
        merge = self.merge_into_main()
        green_branch = pipeline(commit=head, finished=int(time.time()))
        result = self.resolve("refs/heads/main", merge, [green_branch])
        self.assertNotIn(VALIDATION_COMMAND, result[VALIDATION]["steps"][0]["commands"])
        # No backstop in the history: the merge runs the full gate itself.
        self.assertIn(VALIDATION_COMMAND, result[BACKSTOP]["steps"][0]["commands"])

    def test_the_last_backstop_decides_whether_a_merge_reruns_it(self) -> None:
        head = self.git("rev-parse", "feature")
        merge = self.merge_into_main()
        branch = [pipeline(commit=head, finished=int(time.time()))]
        for state, runs in (("success", False), ("failure", True)):
            with self.subTest(state=state):
                result = self.resolve("refs/heads/main", merge, branch, state)
                self.assertIn(VALIDATION, result)
                self.assertEqual(BACKSTOP in result, runs)

    def test_the_schedule_skips_a_commit_the_backstop_passed(self) -> None:
        merge = self.merge_into_main()
        for commit, expected in ((HEAD, BACKSTOP), (merge, "backstop-current")):
            with self.subTest(commit=commit):
                result = self.resolve(
                    "refs/heads/main", merge, [], "success", commit, BACKSTOP_SCHEDULE
                )
                self.assertEqual(list(result), [expected])

    def test_only_a_green_recent_same_repository_branch_push_counts(self) -> None:
        now = 100_000
        good = pipeline(finished=now - 10)
        self.assertEqual(green_branch_push({HEAD}, [good], green, now), good)
        for override in (
            {"commit": "f" * 40},
            {"event": "pull_request"},
            {"branch": "main"},
            {"from_fork": True},
            {"status": "failure"},
            {"finished": now - 86_401},
        ):
            with self.subTest(override=override):
                candidate = {**good, **override}
                self.assertIsNone(green_branch_push({HEAD}, [candidate], green, now))
        failed = {"workflows": [{"name": VALIDATION, "state": "failure"}]}
        self.assertIsNone(green_branch_push({HEAD}, [good], lambda number: failed, now))

    def test_a_branch_behind_main_is_validated_again_after_merge(self) -> None:
        self.git("checkout", "-q", "main")
        self.commit("justfile", "main moves on")
        self.git("checkout", "-q", "feature")
        head = self.git("rev-parse", "feature")
        merge = self.merge_into_main()
        green_branch = pipeline(commit=head, finished=int(time.time()))
        step = self.resolve("refs/heads/main", merge, [green_branch])[VALIDATION][
            "steps"
        ][0]
        self.assertIn(VALIDATION_COMMAND, step["commands"])


class BackstopScopeTest(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run_git("init", "-q", "-b", "main")
        self.run_git("config", "user.email", "test@example.invalid")
        self.run_git("config", "user.name", "Test")
        (self.root / "README.md").write_text("docs\n")
        self.run_git("add", "README.md")
        self.run_git("commit", "-qm", "docs")
        head = self.run_git("rev-parse", "HEAD")
        self.env = {
            "CI_PIPELINE_SOURCE": "push",
            "CI_COMMIT_SHA": head,
            "CI_COMMIT_BRANCH": "feat/x",
            "CI_SCOPE_FILES": json.dumps(["README.md"]),
        }

    def run_git(self, *args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def test_a_branch_runs_its_scope_and_main_runs_everything(self) -> None:
        main = determine(self.root, dict(self.env, CI_COMMIT_BRANCH="main"))
        self.assertEqual((main.mode, main.paths), ("full", ("README.md",)))
        self.assertEqual(determine(self.root, self.env).mode, "documentation")


class IndependentMergeTest(unittest.TestCase):
    def test_independent_merge_reuses_the_head_and_backstops_the_tree(self) -> None:
        result = workflows(
            configuration(
                request("refs/heads/main", MERGE),
                CATALOG,
                current=MERGE,
                changed_files=("docs/a.md",),
                independent_validation=pipeline(),
            )
        )
        validation = result[VALIDATION]["steps"][0]
        self.assertNotIn(VALIDATION_COMMAND, validation["commands"])
        self.assertIn("merged branch head", validation["commands"][0])
        backstop = result[BACKSTOP]
        self.assertEqual(
            backstop["labels"],
            {"tier": "sandbox", "type": "docker", "backstop": "true"},
        )
        self.assertNotIn("backstop", result[VALIDATION]["labels"])
        self.assertIn(VALIDATION_COMMAND, backstop["steps"][0]["commands"])
        self.assertNotIn("depends_on", backstop)
        # Nothing waits for the backstop: plans and deployments gate on
        # validation-v2 only.
        for name, workflow in result.items():
            self.assertNotIn(BACKSTOP, workflow.get("depends_on", []), name)

    def merge(self, backstop: str) -> dict[str, dict[str, Any]]:
        return workflows(
            configuration(
                request("refs/heads/main", MERGE),
                CATALOG,
                current=MERGE,
                changed_files=("docs/a.md",),
                independent_validation=pipeline(),
                backstop=backstop,
            )
        )

    def test_merges_rerun_the_backstop_only_until_it_passes(self) -> None:
        for state, runs in (("success", False), ("failure", True), ("none", True)):
            with self.subTest(state=state):
                result = self.merge(state)
                self.assertIn(VALIDATION, result)
                self.assertEqual(BACKSTOP in result, runs)

    def test_a_merge_without_a_reusable_branch_result_still_validates(self) -> None:
        result = workflows(
            configuration(
                request("refs/heads/main", MERGE),
                CATALOG,
                current=MERGE,
                changed_files=("docs/a.md",),
                backstop="success",
            )
        )
        self.assertIn(VALIDATION_COMMAND, result[VALIDATION]["steps"][0]["commands"])

    def test_the_schedule_runs_the_full_gate_once_per_commit(self) -> None:
        scheduled = request("refs/heads/main", MERGE)
        scheduled["pipeline"].update(event="cron", cron=BACKSTOP_SCHEDULE)
        for state in ("none", "success", "failure"):
            # Main's validation-v2 may only name the branch's result.
            result = workflows(
                configuration(
                    scheduled,
                    CATALOG,
                    current=MERGE,
                    main_validation="validated",
                    backstop=state,
                )
            )
            self.assertEqual(list(result), [BACKSTOP], state)
            step = result[BACKSTOP]["steps"][0]
            self.assertIn(VALIDATION_COMMAND, step["commands"])
            self.assertEqual(step["environment"]["CI_FULL_VALIDATION"], "1")
        result = workflows(
            configuration(scheduled, CATALOG, current=MERGE, backstop="current")
        )
        self.assertEqual(list(result), ["backstop-current"])

    def test_backstop_state_reads_the_newest_finished_run(self) -> None:
        cron = {"event": "cron", "sender": BACKSTOP_SCHEDULE, "branch": "main"}
        runs = [
            pipeline(number=3, commit=MERGE, **cron),
            pipeline(number=5, branch="main"),
            pipeline(number=4, **cron),
            pipeline(number=6, event="cron", sender="promote", branch="main"),
        ]

        def state(**states: str) -> str:
            def details(number: int) -> dict[str, Any]:
                self.assertNotEqual(number, 6, "other schedules never run it")
                found = states.get(f"p{number}")
                flows = [{"name": VALIDATION, "state": "success"}]
                if found:
                    flows.append({"name": BACKSTOP, "state": found})
                return {"workflows": flows}

            return backstop_state(request("refs/heads/main", MERGE), runs, details)

        self.assertEqual(state(), "none")
        self.assertEqual(state(p3="success"), "current")
        self.assertEqual(state(p4="success", p3="failure"), "success")
        self.assertEqual(state(p5="failure", p4="success"), "failure")
        self.assertEqual(state(p5="killed", p4="running", p3="failure"), "failure")

    def deploy(self, parent: dict[str, Any]) -> dict[str, Any]:
        deployment = request("refs/heads/main", MERGE)
        deployment["pipeline"].update(
            event="deployment", deploy_to="opnsense-plan", author="rupan"
        )
        return configuration(
            deployment, CATALOG, parent=parent, current=MERGE, now=10_000
        )

    def parent(self, **overrides: Any) -> dict[str, Any]:
        item = {
            "number": 7,
            "event": "push",
            "ref": "refs/heads/main",
            "commit": MERGE,
            "status": "running",
            "created": 9_000,
            "finished": 0,
            "workflows": [
                {"name": VALIDATION, "state": "success"},
                {"name": BACKSTOP, "state": "running"},
            ],
        }
        item.update(overrides)
        return item

    def test_deployment_starts_while_only_the_backstop_runs(self) -> None:
        self.assertTrue(self.deploy(self.parent())["configs"])

    def test_a_running_parent_still_needs_a_passed_validation(self) -> None:
        for workflows_ in (
            [{"name": VALIDATION, "state": "running"}],
            [{"name": BACKSTOP, "state": "running"}],
        ):
            with self.subTest(workflows=workflows_):
                with self.assertRaises(ValueError):
                    self.deploy(self.parent(workflows=workflows_))

    def test_a_running_parent_expires_from_its_creation(self) -> None:
        with self.assertRaisesRegex(ValueError, "expired"):
            self.deploy(self.parent(created=10_000 - 86_401))


class IndependentHeadMirrorTest(MirrorReuseTest):
    def setUp(self) -> None:
        super().setUp()
        # An app-scoped change: the fixture's top-level gitops/site.yaml
        # affects every check, so nothing would be independent of it.
        self.git("checkout", "-q", "main")
        self.git("branch", "-q", "-D", "feature")
        self.git("checkout", "-q", "-b", "feature")
        self.commit("gitops/site/app.yaml", "feature")

    def merge_from(self, main_path: str) -> str:
        self.git("checkout", "-q", "main")
        self.commit(main_path, "main moves on")
        self.git("merge", "-q", "--no-ff", "--no-edit", "feature")
        merge = self.git("rev-parse", "HEAD")
        # The policy reads the mirror after push_changes has fetched it.
        self.assertIsNotNone(self.mirror.push_changes(merge, {}))
        return merge

    def test_a_merge_with_independent_sides_names_its_head(self) -> None:
        head = self.git("rev-parse", "feature")
        merge = self.merge_from("docs/notes.md")
        self.assertEqual(self.mirror.independent_head(merge), head)

    def test_overlapping_sides_and_plain_commits_name_nothing(self) -> None:
        merge = self.merge_from("gitops/site/other.yaml")
        self.assertIsNone(self.mirror.independent_head(merge))
        self.assertIsNone(self.mirror.independent_head(merge + "^1"))


class ShipBackstopTest(unittest.TestCase):
    def test_deployment_waits_only_for_gating_workflows(self) -> None:
        def flows(**states: str) -> list[dict[str, str]]:
            return [{"name": name, "state": state} for name, state in states.items()]

        backstop = {BACKSTOP: "running"}
        self.assertTrue(
            ship.deployable_before_backstop(
                flows(**{VALIDATION: "success", "opnsense-plan": "success"}, **backstop)
            )
        )
        for case in (
            flows(**{VALIDATION: "success", "opnsense-plan": "running"}, **backstop),
            flows(**{VALIDATION: "running"}, **backstop),
            flows(**{VALIDATION: "success", "opnsense-plan": "success"}),
        ):
            with self.subTest(case=case):
                self.assertFalse(ship.deployable_before_backstop(case))
        self.assertTrue(ship.backstop_failed(flows(**{BACKSTOP: "failure"})))
        self.assertFalse(ship.backstop_failed(flows(**{BACKSTOP: "running"})))

    def main_pipeline(self, status: str, workflows_: list[dict[str, str]]) -> Any:
        class Forge:
            def call(self, method: str, path: str) -> Any:
                return {"commit": {"id": MERGE}}

        class Woodpecker:
            def pipelines_for(self, sha: str) -> list[dict[str, Any]]:
                return [
                    {"number": 7, "event": "push", "branch": "main", "status": status}
                ]

            def pipeline(self, number: int) -> dict[str, Any]:
                return {"number": number, "workflows": workflows_}

            def failure_report(self, details: dict[str, Any]) -> str:
                return ""

        shipper = ship.Shipper.__new__(ship.Shipper)
        shipper.forgejo = Forge()  # type: ignore[assignment]
        shipper.woodpecker = Woodpecker()  # type: ignore[assignment]
        shipper.say = lambda message: None
        shipper.remaining = lambda: 60.0
        return shipper.main_pipeline(MERGE)

    def test_ship_deploys_while_the_backstop_runs_and_stops_when_it_fails(
        self,
    ) -> None:
        self.assertEqual(
            self.main_pipeline(
                "running",
                [
                    {"name": VALIDATION, "state": "success"},
                    {"name": BACKSTOP, "state": "running"},
                ],
            ),
            (MERGE, 7),
        )
        with self.assertRaisesRegex(ship.ShipError, BACKSTOP):
            self.main_pipeline(
                "failure",
                [
                    {"name": VALIDATION, "state": "success"},
                    {"name": BACKSTOP, "state": "failure"},
                ],
            )


if __name__ == "__main__":
    unittest.main()
