from __future__ import annotations

import json
import pathlib
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime
from unittest.mock import patch

from scripts.registry import advance
from scripts.registry.advance import (
    added_sources,
    adoptions,
    merge_lock,
    select,
    workloads,
)

OLD = "sha256:" + "1" * 64
NEW = "sha256:" + "2" * 64
INIT = "sha256:" + "3" * 64
REPOSITORY = "upstream/lscr.io/linuxserver/radarr"
MIRROR = "registry.rupan.dev/" + REPOSITORY

DIFF = f"""diff --git a/gitops/media/registry-sources.yaml b/gitops/media/registry-sources.yaml
--- a/gitops/media/registry-sources.yaml
+++ b/gitops/media/registry-sources.yaml
@@ -28,1 +28,1 @@ items:
-  - image: lscr.io/linuxserver/radarr:6.3.0@{OLD}  # yamllint disable-line
+  - image: lscr.io/linuxserver/radarr:6.4.4@{NEW}  # yamllint disable-line
diff --git a/gitops/media/arr.yaml b/gitops/media/arr.yaml
--- a/gitops/media/arr.yaml
+++ b/gitops/media/arr.yaml
@@ -1,1 +1,1 @@
+          image: docker.io/library/busybox:1@{INIT}
"""


class MirrorStepTest(unittest.TestCase):
    def test_only_lines_added_to_declarations_count(self) -> None:
        self.assertEqual(
            added_sources(DIFF), {f"lscr.io/linuxserver/radarr:6.4.4@{NEW}"}
        )

    def test_selects_only_new_upstream_records_for_added_sources(self) -> None:
        source = f"lscr.io/linuxserver/radarr:6.4.4@{NEW}"
        inventory = {
            "images": [
                {"id": "new", "kind": "upstream", "source": {"reference": source}},
                {"id": "old", "kind": "upstream", "source": {"reference": source}},
                {"id": "unrelated", "kind": "upstream", "source": {"reference": "x"}},
                {"id": "app", "kind": "first-party", "source": {"reference": source}},
            ]
        }
        chosen = select(inventory, {"old"}, {source})
        self.assertEqual([record["id"] for record in chosen], ["new"])

    def test_lock_merge_never_repoints_a_held_tag(self) -> None:
        lock = {
            "images": [
                {
                    "id": "b-old",
                    "destination_repository": REPOSITORY,
                    "destination_tags": ["6.4", "retention-deployed-1"],
                    "digest": OLD,
                }
            ]
        }
        record = {
            "id": "a-new",
            "destination_repository": REPOSITORY,
            "destination_tags": ["6.4", "retention-deployed-2"],
            "digest": NEW,
        }
        self.assertEqual(merge_lock(lock, [record, record]), ["a-new"])
        self.assertEqual([entry["id"] for entry in lock["images"]], ["a-new", "b-old"])
        self.assertEqual(
            lock["images"][0]["destination_tags"], ["retention-deployed-2"]
        )


class UnusedRecordsTest(unittest.TestCase):
    def test_an_update_drops_only_unused_records_of_its_own_image(self) -> None:
        def entry(repository: str, digest: str, kind: str = "upstream") -> dict:
            return {
                "kind": kind,
                "destination_repository": repository,
                "digest": digest,
            }

        lock = {
            "images": [
                entry("upstream/a", "unused"),
                entry("upstream/a", "replaced"),
                entry("upstream/a", "new"),
                entry("upstream/b", "unused"),
                entry("apps/a", "unused", "first-party"),
            ]
        }
        advance.drop_unused(lock, {"upstream/a"}, {"replaced", "new"})
        self.assertEqual(
            [(e["destination_repository"], e["digest"]) for e in lock["images"]],
            [
                ("upstream/a", "replaced"),
                ("upstream/a", "new"),
                ("upstream/b", "unused"),
                ("apps/a", "unused"),
            ],
        )

    def test_the_replaced_version_counts_as_used(self) -> None:
        old, new = "sha256:" + "a" * 64, "sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            def commit(name: str, text: str) -> None:
                path = root / name
                path.parent.mkdir(exist_ok=True)
                path.write_text(text)
                identity = ("-c", "user.name=t", "-c", "user.email=t@t")
                advance.git(root, "add", "-A")
                advance.git(root, *identity, "commit", "-qm", "t")

            advance.git(root, "init", "-q")
            commit("gitops/app.yaml", old)
            commit("registry/images.lock.json", "sha256:" + "c" * 64)
            commit("gitops/app.yaml", new)
            self.assertEqual(advance.referenced(root, "HEAD~1", "HEAD"), {old, new})


class AdoptStepTest(unittest.TestCase):
    def files(self, digest: str) -> list[tuple[str, str]]:
        return [
            ("gitops/media/arr.yaml", f"image: {MIRROR}@{digest}\n"),
            ("gitops/media/registry-sources.yaml", f"image: {MIRROR}@{OLD}\n"),
        ]

    def test_rewrites_a_consumer_to_its_single_locked_declaration(self) -> None:
        rewrites, skipped = adoptions(
            self.files(OLD), {REPOSITORY: {NEW}}, {REPOSITORY: {OLD, NEW}}
        )
        self.assertEqual(
            rewrites,
            {"gitops/media/arr.yaml": {f"{MIRROR}@{OLD}": f"{MIRROR}@{NEW}"}},
        )
        self.assertEqual(skipped, [])

    def test_consumers_already_on_a_declared_digest_are_left_alone(self) -> None:
        rewrites, skipped = adoptions(
            self.files(NEW), {REPOSITORY: {NEW}}, {REPOSITORY: {NEW}}
        )
        self.assertEqual((rewrites, skipped), ({}, []))

    def test_unlocked_or_ambiguous_declarations_are_reported_not_guessed(self) -> None:
        for current, locked in (
            ({NEW}, {OLD}),
            ({NEW, INIT}, {NEW, INIT}),
        ):
            with self.subTest(current=current):
                rewrites, skipped = adoptions(
                    self.files(OLD), {REPOSITORY: current}, {REPOSITORY: locked}
                )
                self.assertEqual(rewrites, {})
                self.assertEqual(len(skipped), 1)

    def test_several_declarations_narrow_to_the_old_digests_tag(self) -> None:
        """python:3.14-alpine beside python:3.12-slim stranded every consumer."""
        tags = {REPOSITORY: {OLD: "3.14-alpine", NEW: "3.14-alpine", INIT: "3.12"}}
        rewrites, skipped = adoptions(
            self.files(OLD),
            {REPOSITORY: {NEW, INIT}},
            {REPOSITORY: {OLD, NEW, INIT}},
            tags,
        )
        self.assertEqual(
            rewrites,
            {"gitops/media/arr.yaml": {f"{MIRROR}@{OLD}": f"{MIRROR}@{NEW}"}},
        )
        self.assertEqual(skipped, [])

    def test_no_or_unknown_tag_match_is_still_reported(self) -> None:
        for old_tag in ("3.13-alpine", None):
            with self.subTest(old_tag=old_tag):
                tags = {REPOSITORY: {OLD: old_tag, NEW: "3.14-alpine", INIT: "3.12"}}
                rewrites, skipped = adoptions(
                    self.files(OLD),
                    {REPOSITORY: {NEW, INIT}},
                    {REPOSITORY: {OLD, NEW, INIT}},
                    tags,
                )
                self.assertEqual(rewrites, {})
                self.assertEqual(len(skipped), 1)

    def test_source_tags_keep_the_declared_tag_over_an_untagged_consumer(
        self,
    ) -> None:
        lock = {
            "images": [
                {
                    "destination_repository": REPOSITORY,
                    "digest": OLD,
                    "source": {"tag": "6.3.0"},
                },
                {"destination_repository": REPOSITORY, "digest": OLD, "source": {}},
            ]
        }
        self.assertEqual(advance.source_tags(lock), {REPOSITORY: {OLD: "6.3.0"}})


class ScheduledRunTest(unittest.TestCase):
    """A CronJob is checked by its next scheduled run, never run off schedule."""

    OLD = "sha256:" + "1" * 64
    NEW = "sha256:" + "2" * 64
    IMAGE = "registry.rupan.dev/upstream/ghcr.io/example/tool"
    SINCE = 1794300000.0

    def job(self, name, digest, created, condition=None, owner="sweep"):
        stamp = datetime.fromtimestamp(created, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "metadata": {
                "name": name,
                "creationTimestamp": stamp,
                "ownerReferences": [{"kind": "CronJob", "name": owner}],
            },
            "spec": {
                "template": {
                    "spec": {"containers": [{"image": f"{self.IMAGE}@{digest}"}]}
                }
            },
            "status": {
                "conditions": [{"type": condition, "status": "True"}]
                if condition
                else []
            },
        }

    def check(self, jobs):
        manifest = (
            "apiVersion: batch/v1\nkind: CronJob\nmetadata:\n  name: sweep\n"
            "  namespace: media\nspec:\n  schedule: '0 * * * *'\n  jobTemplate:\n"
            "    spec:\n      template:\n        spec:\n          containers:\n"
            f"            - name: sweep\n              image: {self.IMAGE}@{self.NEW}\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "cron.yaml").write_text(manifest)
            listing = subprocess.CompletedProcess(
                [], 0, stdout=json.dumps({"items": jobs})
            )
            with patch.object(advance.subprocess, "run", return_value=listing):
                return advance.scheduled_runs(root, ["cron.yaml"], self.SINCE)

    def test_no_run_on_the_new_image_yet_waits(self) -> None:
        after = self.SINCE + 60
        for jobs in (
            [],
            # A run still on the old image (before Flux applied the change).
            [self.job("a", self.OLD, after, "Complete")],
            # A run on the new image from before this adopt merged.
            [self.job("b", self.NEW, self.SINCE - 60, "Complete")],
            # Another CronJob's run.
            [self.job("c", self.NEW, after, "Complete", owner="other")],
        ):
            with self.subTest(jobs=[job["metadata"]["name"] for job in jobs]):
                failures, waiting = self.check(jobs)
                self.assertEqual(failures, [])
                self.assertIn("no scheduled run", waiting[0])

    def test_a_kustomize_namespace_is_where_the_run_is_looked_up(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            app = root / "gitops/app"
            app.mkdir(parents=True)
            (app / "kustomization.yaml").write_text("namespace: automation\n")
            (app / "cron.yaml").write_text(
                "kind: CronJob\nmetadata:\n  name: sweep\nspec:\n"
                f"  image: {self.IMAGE}@{self.NEW}\n"
            )
            listing = subprocess.CompletedProcess([], 0, stdout='{"items": []}')
            with patch.object(advance.subprocess, "run", return_value=listing) as run:
                _, waiting = advance.scheduled_runs(
                    root, ["gitops/app/cron.yaml"], self.SINCE
                )
        self.assertEqual(run.call_args.args[0][1:3], ["-n", "automation"])
        self.assertIn("automation/cronjob/sweep", waiting[0])

    def test_a_running_job_waits(self) -> None:
        failures, waiting = self.check([self.job("a", self.NEW, self.SINCE + 60)])
        self.assertEqual(failures, [])
        self.assertIn("still running", waiting[0])

    def test_a_completed_run_verifies_and_a_failed_one_fails(self) -> None:
        after = self.SINCE + 60
        self.assertEqual(
            self.check([self.job("a", self.NEW, after, "Complete")]), ([], [])
        )
        failures, waiting = self.check([self.job("a", self.NEW, after, "Failed")])
        self.assertIn("media/cronjob/sweep", failures[0])
        self.assertEqual(waiting, [])
        # A later run that completed outweighs an earlier failure.
        self.assertEqual(
            self.check(
                [
                    self.job("a", self.NEW, after, "Failed"),
                    self.job("b", self.NEW, after + 3600, "Complete"),
                ]
            ),
            ([], []),
        )


class VerifyStepTest(unittest.TestCase):
    def test_workloads_carry_every_mirror_digest_including_init_containers(
        self,
    ) -> None:
        manifest = f"""
apiVersion: apps/v1
kind: Deployment
metadata:
  name: radarr
  namespace: media
spec:
  template:
    spec:
      initContainers:
        - image: registry.rupan.dev/upstream/docker.io/library/busybox@{INIT}
      containers:
        - image: {MIRROR}@{NEW}
---
apiVersion: v1
kind: Service
metadata:
  name: radarr
"""
        self.assertEqual(
            workloads(manifest), [("Deployment", "media", "radarr", {NEW, INIT})]
        )

    def test_rollouts_are_checked_in_the_kustomize_namespace(self) -> None:
        # lan-gateway names no namespace; looking in "default" found nothing
        # and reverted a healthy update (#2993).
        root = pathlib.Path(__file__).resolve().parents[1]
        missing = subprocess.CompletedProcess([], 1, stdout="", stderr="NotFound")
        with patch.object(advance.subprocess, "run", return_value=missing) as run:
            advance.verify(root, ["gitops/lan-gateway/deployment.yaml"])
        self.assertEqual(run.call_args.args[0][1:3], ["-n", "cloudflare"])

    def verified(self, replicas: int, image_id: str, pinned: str) -> list[str]:
        """Failures when one running pod pins `pinned` and reports `image_id`."""
        name = "registry.rupan.dev/upstream/docker.io/library/busybox"
        spec = {"replicas": replicas, "selector": {"matchLabels": {"app": "a"}}}
        pod = {
            "spec": {"containers": [{"name": "a", "image": f"{name}@{pinned}"}]},
            "status": {
                "phase": "Running",
                "containerStatuses": [{"name": "a", "imageID": image_id}],
            },
        }

        def run(command, **_):
            if "rollout" in command:
                reply = {}
            elif "pods" in command:
                reply = {"items": [pod] if replicas else []}
            else:
                reply = {"spec": spec}
            return subprocess.CompletedProcess(command, 0, json.dumps(reply), "")

        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            (root / "gitops").mkdir()
            (root / "gitops/a.yaml").write_text(
                "kind: Deployment\nmetadata: {name: a, namespace: media}\n"
                f"spec: {{image: '{name}@{NEW}'}}\n"
            )
            with patch.object(advance.subprocess, "run", side_effect=run):
                return advance.verify(root, ["gitops/a.yaml"])

    def test_a_bare_image_id_falls_back_to_the_pinned_digest(self) -> None:
        # Regression: calibre-web and qbittorrent reported config digests and
        # a healthy busybox update was reverted (#3006).
        config = "sha256:" + "c" * 64
        self.assertEqual(self.verified(1, config, NEW), [])
        self.assertTrue(self.verified(1, config, OLD))
        self.assertTrue(self.verified(1, f"registry.rupan.dev/x@{OLD}", NEW))
        self.assertTrue(self.verified(1, "", NEW))

    def test_a_deployment_scaled_to_zero_has_nothing_to_report(self) -> None:
        self.assertEqual(self.verified(0, "", NEW), [])


if __name__ == "__main__":
    unittest.main()
