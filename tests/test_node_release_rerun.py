from __future__ import annotations

import json
import unittest
from typing import Any


class NodeReleaseRerunTest(unittest.TestCase):
    """A restarted release renders the original pipeline number again."""

    COMMIT = "a" * 40
    BASE = (
        "registry.rupan.dev/upstream/docker.io/library/nginx@sha256:"
        + "5616878291a2eed594aee8db4dade5878cf7edcb475e59193904b198d9b830de"
    )

    def registry(self, labels: dict[str, str] | None) -> tuple[Any, str]:
        from scripts.ci import node_release

        config = json.dumps({"config": {"Labels": labels or {}}}).encode()
        prior = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": node_release.MANIFEST,
                "config": node_release.descriptor(config, node_release.CONFIG),
                "layers": [],
            }
        ).encode()

        class Registry:
            def request(self, method, path, body=None, media=None):
                if method == "GET" and path.endswith("/manifests/0.0.1000105"):
                    return 200, {}, prior
                return 404, {}, b""

            def get(self, repository, kind, reference):
                if reference != node_release.digest(config):
                    raise ValueError("Missing retained input")
                return config

        return Registry(), node_release.digest(prior)

    def earlier(self, registry: Any, manifest: bytes = b"new") -> str | None:
        from scripts.ci.node_release import earlier_release

        return earlier_release(
            registry,
            "apps/nix-agent-site",
            "0.0.1000105",
            manifest,
            self.COMMIT,
            self.BASE,
        )

    def test_rerun_of_the_same_source_keeps_the_first_image(self) -> None:
        registry, prior = self.registry(
            {
                "org.opencontainers.image.revision": self.COMMIT,
                "org.opencontainers.image.base.name": self.BASE,
            }
        )
        self.assertEqual(self.earlier(registry), prior)

    def test_tag_from_another_source_is_refused(self) -> None:
        registry, _ = self.registry(
            {
                "org.opencontainers.image.revision": "b" * 40,
                "org.opencontainers.image.base.name": self.BASE,
            }
        )
        with self.assertRaisesRegex(ValueError, "Immutable release tag"):
            self.earlier(registry)

    def test_tag_on_another_base_is_refused(self) -> None:
        registry, _ = self.registry(
            {
                "org.opencontainers.image.revision": self.COMMIT,
                "org.opencontainers.image.base.name": "registry.rupan.dev/x@sha256:"
                + "0" * 64,
            }
        )
        with self.assertRaisesRegex(ValueError, "Immutable release tag"):
            self.earlier(registry)

    def test_free_tag_publishes(self) -> None:
        registry, _ = self.registry({})
        from scripts.ci.node_release import earlier_release

        self.assertIsNone(
            earlier_release(
                registry, "apps/nix-agent-site", "0.0.1000106", b"new", "a" * 40, ""
            )
        )
