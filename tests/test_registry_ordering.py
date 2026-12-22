from __future__ import annotations

import json
import unittest
from pathlib import Path

from scripts.registry.ordering import (
    BATCH,
    MAX_IMAGES,
    TRAILER,
    arriving,
    gitops_files,
    imported,
    premature,
    references,
)

ROOT = Path(__file__).resolve().parents[1]
OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64


def lock(*entries: tuple[str, str]) -> dict:
    return {
        "images": [
            {"destination_repository": repository, "digest": digest}
            for repository, digest in entries
        ]
    }


def manifest(reference: str) -> tuple[str, str]:
    return (
        "gitops/home-assistant/deployment.yaml",
        f"spec:\n  containers:\n    - image: {reference}  # yamllint disable-line\n",
    )


HA = "registry.rupan.dev/upstream/ghcr.io/home-assistant/home-assistant"


class ImportOrderingTest(unittest.TestCase):
    """A manifest may only reference upstream digests main already imports."""

    def test_reference_to_an_imported_digest_passes(self) -> None:
        base = lock(("upstream/ghcr.io/home-assistant/home-assistant", OLD))
        self.assertEqual(premature(base, [manifest(f"{HA}@{OLD}")]), {})

    def test_digest_added_in_the_same_change_is_refused(self) -> None:
        # Regression (2026-10-27): the lock and the manifest moved together,
        # the import was cancelled and Home Assistant could not pull.
        base = lock(("upstream/ghcr.io/home-assistant/home-assistant", OLD))
        found = premature(base, [manifest(f"{HA}:2026.10.4@{NEW}")])
        self.assertEqual(
            found,
            {
                ("upstream/ghcr.io/home-assistant/home-assistant", NEW): [
                    "gitops/home-assistant/deployment.yaml:3"
                ]
            },
        )

    def test_a_prefetched_digest_may_move_in_the_same_change(self) -> None:
        repository = "upstream/ghcr.io/home-assistant/home-assistant"
        files = [manifest(f"{HA}@{NEW}")]
        said = f"apps: update\n\nBody.\n\n{TRAILER}: {repository}@{NEW}\n"
        self.assertEqual(premature(lock(), files, said), {})
        for other in (
            f"{TRAILER}: {repository}@{OLD}",
            f"{TRAILER}: upstream/docker.io/library/postgres@{NEW}",
            f"see {TRAILER}: {repository}@{NEW}",
        ):
            with self.subTest(other=other):
                self.assertTrue(premature(lock(), files, other))

    def test_same_digest_in_another_repository_does_not_count(self) -> None:
        base = lock(("upstream/docker.io/library/postgres", NEW))
        self.assertTrue(premature(base, [manifest(f"{HA}@{NEW}")]))

    def test_first_party_images_are_not_this_check(self) -> None:
        reference = f"registry.rupan.dev/apps/bus-display:0.0.5@{NEW}"
        self.assertEqual(references([manifest(reference)]), {})
        self.assertEqual(imported(lock(("apps/bus-display", NEW))), set())

    def test_current_tree_references_only_imported_digests(self) -> None:
        current = json.loads((ROOT / "registry/images.lock.json").read_text())
        files = list(gitops_files(ROOT))
        self.assertTrue(references(files), "no upstream references were parsed")
        self.assertEqual(premature(current, files), {})

    def test_new_images_are_counted_against_the_base(self) -> None:
        def app(index: int, kind: str = "Deployment") -> tuple[str, str]:
            image = f"registry.rupan.dev/upstream/docker.io/a/app{index}@{NEW}"
            return (f"gitops/a/{index}.yaml", f"kind: {kind}\nimage: {image}\n")

        files = [app(index) for index in range(MAX_IMAGES + 1)]
        self.assertEqual(len(arriving(set(), files)), MAX_IMAGES + 1)
        # An image main already runs, or a second consumer of one, is not new.
        self.assertEqual(arriving(set(references(files)), files), set())
        self.assertEqual(len(arriving(set(), [files[0], ("b", files[0][1])])), 1)
        # One chart moves all its images together.
        chart = "".join(app(index, "HelmRelease")[1] for index in range(9))
        self.assertEqual(
            arriving(set(), [("gitops/a/c.yaml", chart)]), {"gitops/a/c.yaml"}
        )

    def test_a_batch_needs_a_stated_reason(self) -> None:
        self.assertTrue(BATCH.search("x\n\nImage-Batch: one security release\n"))
        self.assertFalse(BATCH.search("x\n\nImage-Batch: \n"))


if __name__ == "__main__":
    unittest.main()
