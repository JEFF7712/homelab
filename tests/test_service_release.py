from __future__ import annotations

import base64
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from scripts.ci.service_release import (
    FAILURE_TAIL,
    REGISTRY,
    RELEASES,
    check_request,
    execute,
    pinned_base,
    preflight,
    promotion_patch,
    publisher_auth,
    require_new_tag,
    unpack_source,
    verify_publication,
    worker,
)
from scripts.registry.core import RESERVED_FIRST_PARTY, validate_lock

ROOT = Path(__file__).resolve().parents[1]
MATRIX = RELEASES["spotify-matrix"]
IDENTITY = MATRIX.identity
REPOSITORY = MATRIX.repository


def auth(user: str = IDENTITY) -> dict:
    return {
        "auths": {
            REGISTRY: {
                "auth": base64.b64encode(
                    f"{user}:synthetic-test-password".encode()
                ).decode()
            }
        }
    }


class MatrixReleaseTests(unittest.TestCase):
    def test_existing_tags_and_auth_failures_are_not_overwritten(self) -> None:
        with patch("scripts.ci.service_release.urllib.request.urlopen"):
            with self.assertRaisesRegex(ValueError, "already exists"):
                require_new_tag(MATRIX, "synthetic", "ci-1-" + "a" * 12)
        for status in (401, 403, 500):
            with patch(
                "scripts.ci.service_release.urllib.request.urlopen",
                side_effect=urllib.error.HTTPError(
                    "https://registry.rupan.dev", status, "fixture", {}, None
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, str(status)):
                    require_new_tag(MATRIX, "synthetic", "ci-1-" + "a" * 12)
        with patch(
            "scripts.ci.service_release.urllib.request.urlopen",
            side_effect=urllib.error.HTTPError(
                "https://registry.rupan.dev", 404, "fixture", {}, None
            ),
        ):
            require_new_tag(MATRIX, "synthetic", "ci-1-" + "a" * 12)

    def test_wrong_project_and_missing_credentials_fail_before_network_or_build(
        self,
    ) -> None:
        for value in (
            {},
            auth("publisher-bus-display"),
            {"auths": {REGISTRY: {"auth": "invalid"}}},
        ):
            with (
                self.subTest(value=value),
                patch("scripts.ci.service_release.registry_get") as get,
            ):
                with self.assertRaisesRegex(ValueError, "publisher-spotify-matrix"):
                    preflight(MATRIX, value)
                get.assert_not_called()
        with patch("scripts.ci.service_release.subprocess.run") as run:
            with self.assertRaises(ValueError):
                worker(
                    {
                        "release": "spotify-matrix",
                        "sha": "a" * 40,
                        "number": 1,
                        "parent": 1,
                        "publisher_auth": auth("publisher-bus-display"),
                    }
                )
            run.assert_not_called()

    def test_a_request_never_carries_a_publisher_credential(self) -> None:
        for release in RELEASES.values():
            request = {
                "release": release.name,
                "sha": "a" * 40,
                "number": 1,
                "parent": 1,
                "registry_read_password": "reader",
            }
            with self.subTest(release=release.name):
                check_request(request)
                with self.assertRaisesRegex(ValueError, "builder-held"):
                    check_request({**request, "publisher_auth": auth(release.identity)})

    def test_a_failed_command_carries_its_log_tail_to_the_ci_log(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "release.log"
            log.write_text("".join(f"earlier {n}\n" for n in range(200)))
            script = (
                "print('pushing layer'); print('error: blob upload unknown'); exit(1)"
            )
            with self.assertRaises(RuntimeError) as raised:
                execute(["python3", "-c", script], log)
        lines = str(raised.exception).splitlines()
        self.assertEqual(lines[-2:], ["pushing layer", "error: blob upload unknown"])
        self.assertEqual(len(lines), FAILURE_TAIL + 1)

    def test_preflight_only_reads_registry(self) -> None:
        with patch(
            "scripts.ci.service_release.registry_get", return_value=b"{}"
        ) as get:
            self.assertEqual(preflight(MATRIX, auth()), publisher_auth(MATRIX, auth()))
        get.assert_called_once_with(publisher_auth(MATRIX, auth()), "")

    def test_source_archive_rejects_links_escape_and_other_services(self) -> None:
        for name, kind in (
            ("../escape", tarfile.REGTYPE),
            ("services/bus-display/code.py", tarfile.REGTYPE),
            ("services/led-matrix/link", tarfile.SYMTYPE),
        ):
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode="w") as archive:
                item = tarfile.TarInfo(name)
                item.type = kind
                item.linkname = "/etc/passwd"
                archive.addfile(item, io.BytesIO())
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                with self.assertRaises(ValueError):
                    unpack_source(
                        MATRIX,
                        base64.b64encode(data.getvalue()).decode(),
                        Path(directory),
                    )
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_verified_manifest_must_match_tested_image_and_source(self) -> None:
        import hashlib

        sha = "a" * 40
        config = {
            "architecture": "amd64",
            "os": "linux",
            "config": {
                "Labels": {"org.opencontainers.image.revision": sha},
                "User": "1000:1000",
                "Entrypoint": ["python", "/app/ha_matrix_streamer.py"],
            },
        }
        raw_config = json.dumps(config).encode()
        image_id = "sha256:" + hashlib.sha256(raw_config).hexdigest()
        manifest = json.dumps(
            {
                "config": {"digest": image_id},
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
            }
        ).encode()
        with patch(
            "scripts.ci.service_release.registry_get",
            side_effect=[manifest, raw_config, manifest],
        ):
            receipt = verify_publication(
                MATRIX, "synthetic", "ci-1-" + sha[:12], image_id, sha
            )
        self.assertEqual(
            receipt["digest"], "sha256:" + hashlib.sha256(manifest).hexdigest()
        )
        with patch(
            "scripts.ci.service_release.registry_get",
            side_effect=[manifest, raw_config, manifest],
        ):
            # The containerd image store reports the manifest digest as Id.
            verify_publication(
                MATRIX, "synthetic", "ci-1-" + sha[:12], receipt["digest"], sha
            )
        with patch("scripts.ci.service_release.registry_get", return_value=manifest):
            with self.assertRaisesRegex(ValueError, "tested local image"):
                verify_publication(
                    MATRIX, "synthetic", "ci-1-" + sha[:12], "sha256:" + "b" * 64, sha
                )
        with patch(
            "scripts.ci.service_release.registry_get",
            side_effect=[manifest, raw_config],
        ):
            with self.assertRaisesRegex(ValueError, "runtime contract"):
                verify_publication(
                    MATRIX, "synthetic", "ci-1-" + sha[:12], image_id, "c" * 40
                )
        with patch(
            "scripts.ci.service_release.registry_get",
            side_effect=[manifest, b"corrupt"],
        ):
            with self.assertRaisesRegex(ValueError, "checksum"):
                verify_publication(
                    MATRIX, "synthetic", "ci-1-" + sha[:12], image_id, sha
                )

    def test_promotion_is_reviewable_applicable_and_does_not_write_source(self) -> None:
        receipt = {
            "digest": "sha256:" + "a" * 64,
            "repository": REPOSITORY,
            "tag": "ci-12-" + "b" * 12,
            "media_type": "application/vnd.oci.image.manifest.v1+json",
            "retention_tag": "retention-candidate-" + "a" * 16,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            names = (
                "gitops/led-matrix/deployment.yaml",
                "registry/images.lock.json",
            )
            originals = {}
            for name in names:
                originals[name] = (ROOT / name).read_bytes()
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(originals[name])
            proposal = promotion_patch(MATRIX, root, receipt)
            for name in names:
                self.assertEqual((root / name).read_bytes(), originals[name])
            subprocess.run(
                ["git", "apply", "--check", "-"],
                input=proposal,
                text=True,
                cwd=root,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "apply", "-"],
                input=proposal,
                text=True,
                cwd=root,
                check=True,
                capture_output=True,
            )
            self.assertIn(receipt["digest"], (root / names[0]).read_text())
            for name in names[1:]:
                original = json.loads(originals[name])
                updated = json.loads((root / name).read_text())
                for before, after in zip(
                    original["images"], updated["images"], strict=True
                ):
                    if before["id"] == "first-party-apps-spotify-matrix":
                        self.assertEqual(after["digest"], receipt["digest"])
                        self.assertEqual(after["source"]["digest"], receipt["digest"])
                    else:
                        self.assertEqual(before, after)
            self.assertEqual(
                validate_lock(json.loads((root / names[1]).read_text())), []
            )

    def test_protected_operation_is_manual_and_uses_only_scoped_writer(self) -> None:
        operation = json.loads((ROOT / "config/ci/operations.json").read_text())[
            "matrix-publish"
        ]
        self.assertFalse(operation["automatic"])
        self.assertTrue(operation["mutation"])
        self.assertFalse([n for n in operation["environment"] if "PUBLISHER" in n])
        self.assertNotIn("REGISTRY_MAINTENANCE_AUTH_FILE", operation["environment"])
        self.assertIn(
            "python -m scripts.ci.service_release coordinate spotify-matrix",
            operation["commands"],
        )

    def test_every_release_has_a_scoped_operation_and_pinned_consumers(self) -> None:
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        lock = json.loads((ROOT / "registry/images.lock.json").read_text())
        records = {item["id"]: item for item in lock["images"]}
        for release in RELEASES.values():
            with self.subTest(release=release.name):
                operation = catalog[release.name.removeprefix("spotify-") + "-publish"]
                self.assertTrue(operation["mutation"])
                # The builder holds the publisher; no secret reaches the job.
                self.assertFalse(
                    [n for n in operation["environment"] if "PUBLISHER" in n]
                )
                self.assertIn(
                    f"python -m scripts.ci.service_release coordinate {release.name}",
                    operation["commands"],
                )
                if release.wheel_fetch is not None:
                    self.assertEqual(
                        operation["environment"]["FORGEJO_PACKAGE_TOKEN"],
                        {"from_secret": "supply_read_password"},
                    )
                if release.record not in records:
                    # Not published yet: the first publish renders its consumer.
                    self.assertIsNotNone(release.bootstrap)
                    self.assertFalse((ROOT / release.consumers[0]).exists())
                    self.assertIn(release.repository, RESERVED_FIRST_PARTY)
                    continue
                self.assertEqual(
                    records[release.record]["destination_repository"],
                    release.repository,
                )
                for consumer in release.consumers:
                    text = (ROOT / consumer).read_text()
                    self.assertEqual(
                        text.count(f"{REGISTRY}/{release.repository}@sha256:"), 1
                    )
                dockerfile = (ROOT / release.service / "Dockerfile").read_text()
                self.assertTrue(
                    release.build_network or pinned_base(dockerfile) is not None
                )

    def test_promotion_patch_for_every_release_applies(self) -> None:
        receipt_for = lambda release: {  # noqa: E731
            "digest": "sha256:" + "d" * 64,
            "repository": release.repository,
            "tag": "ci-7-" + "e" * 12,
            "media_type": "application/vnd.oci.image.manifest.v1+json",
            "retention_tag": "retention-candidate-" + "d" * 16,
        }
        for release in RELEASES.values():
            with self.subTest(release=release.name), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                for name in (
                    *(c for c in release.consumers if (ROOT / c).exists()),
                    *(
                        (
                            release.bootstrap,
                            str(
                                Path(release.consumers[0]).parent / "kustomization.yaml"
                            ),
                        )
                        if release.bootstrap
                        else ()
                    ),
                    "registry/images.lock.json",
                ):
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).write_bytes((ROOT / name).read_bytes())
                subprocess.run(
                    ["git", "apply", "-"],
                    input=promotion_patch(release, root, receipt_for(release)),
                    text=True,
                    cwd=root,
                    check=True,
                    capture_output=True,
                )
                self.assertEqual(
                    validate_lock(
                        json.loads((root / "registry/images.lock.json").read_text())
                    ),
                    [],
                )


class FirstPublishTests(unittest.TestCase):
    """A release with a bootstrap template gets its consumer, kustomization
    entry and lock record from its first publish."""

    RELEASE = RELEASES["song-timeline"]

    def _root(self, directory: str) -> Path:
        """The repository as it was before the first publish: no record,
        no rendered consumer and no kustomization entry for it."""
        root = Path(directory)
        consumer = Path(self.RELEASE.consumers[0])
        assert self.RELEASE.bootstrap is not None
        kustomization = consumer.parent / "kustomization.yaml"
        for name in (
            self.RELEASE.bootstrap,
            str(kustomization),
            "registry/images.lock.json",
            # Further consumers (the MusicIR lab) exist before the first publish.
            *self.RELEASE.consumers[1:],
        ):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes((ROOT / name).read_bytes())
        lock = json.loads((root / "registry/images.lock.json").read_text())
        lock["images"] = [r for r in lock["images"] if r["id"] != self.RELEASE.record]
        (root / "registry/images.lock.json").write_text(
            json.dumps(lock, indent=2) + "\n"
        )
        listed = f"  - {consumer.name}\n"
        text = (root / kustomization).read_text()
        (root / kustomization).write_text(text.replace(listed, ""))
        return root

    def _receipt(self, digest: str = "c" * 64) -> dict:
        return {
            "digest": "sha256:" + digest,
            "repository": self.RELEASE.repository,
            "tag": "ci-9-" + "f" * 12,
            "media_type": "application/vnd.oci.image.manifest.v1+json",
            "retention_tag": "retention-candidate-" + digest[:16],
        }

    def _apply(self, root: Path, patch_text: str) -> None:
        subprocess.run(
            ["git", "apply", "-"],
            input=patch_text,
            text=True,
            cwd=root,
            check=True,
            capture_output=True,
        )

    def test_first_publish_renders_lists_and_records_the_consumer(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            receipt = self._receipt()
            self._apply(root, promotion_patch(self.RELEASE, root, receipt))
            consumer = self.RELEASE.consumers[0]
            rendered = (root / consumer).read_text()
            image = f"{REGISTRY}/{self.RELEASE.repository}@{receipt['digest']}"
            self.assertEqual(rendered.count(image), 1)
            self.assertNotIn("__IMAGE__", rendered)
            kustomization_path = root / Path(consumer).parent / "kustomization.yaml"
            kustomization = kustomization_path.read_text()
            self.assertIn(f"  - {Path(consumer).name}\n", kustomization)
            lock = json.loads((root / "registry/images.lock.json").read_text())
            self.assertEqual(validate_lock(lock), [])
            record = next(r for r in lock["images"] if r["id"] == self.RELEASE.record)
            path, _, line = record["consumers"][0].partition(":")
            self.assertEqual(path, consumer)
            self.assertIn(image, rendered.splitlines()[int(line) - 1])

            # The next publish only moves the digest.
            second = self._receipt("e" * 64)
            self._apply(root, promotion_patch(self.RELEASE, root, second))
            moved = (root / consumer).read_text()
            self.assertIn(second["digest"], moved)
            self.assertNotIn(receipt["digest"], moved)
            for other in self.RELEASE.consumers[1:]:
                self.assertIn(second["digest"], (root / other).read_text())
            self.assertEqual(kustomization_path.read_text(), kustomization)

    def test_a_consumer_without_its_record_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            (root / self.RELEASE.consumers[0]).write_text("stray\n")
            with self.assertRaises(ValueError):
                promotion_patch(self.RELEASE, root, self._receipt())


class ReelRendererFirstPublishTests(FirstPublishTests):
    RELEASE = RELEASES["reel-renderer"]
