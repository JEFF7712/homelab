from __future__ import annotations

import base64
import binascii
import dataclasses
import datetime as dt
import fnmatch
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from scripts.ci.applications import load_catalog

SCHEMA_VERSION = 1
DEFAULT_REGISTRY = "registry.rupan.dev"
# First-party repositories granted to their scoped publisher before their
# first lock record exists (scripts/ci/orchestrator_release.py publishes the
# orchestrator images; scripts/ci/service_release.py song-timeline).
RESERVED_FIRST_PARTY = (
    "apps/orchestrator",
    "apps/orchestrator-worker",
    "apps/song-timeline",
)
# projectctl-pull reads the clone plugin plus every image a projectctl contract runs.
PROJECTCTL_PULL_REPOSITORIES = frozenset(
    {"upstream/docker.io/woodpeckerci/plugin-git"}
    | {
        contract["image"].split("/", 1)[1].split("@", 1)[0]
        for contract in json.loads(
            (
                pathlib.Path(__file__).resolve().parents[2]
                / "config/ci/projectctl-contracts.json"
            ).read_text(encoding="utf-8")
        )["contracts"].values()
    }
)
_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}\Z")
_REPOSITORY_RE = re.compile(
    r"[a-z0-9]+(?:[._]|__|[-]*[a-z0-9]+)*(?:/[a-z0-9]+(?:[._]|__|[-]*[a-z0-9]+)*)*\Z"
)
_TAG_RE = re.compile(r"[\w][\w.-]{0,127}\Z", re.ASCII)
_IMAGE_FIELD_RE = re.compile(
    r"^\s*(?:-\s*)?(?:image|imageName):\s*[\"']?([^\s\"'#{}]+)", re.MULTILINE
)
_KIND_RE = re.compile(r"^kind:\s*HelmRelease\s*$", re.MULTILINE)
_INDEX_MEDIA_TYPES = frozenset(
    {
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    }
)
_HASH_RE = re.compile(r"\$(?:2[abxy]\$\d{2}\$|argon2(?:id|i)?\$)\S{8,}\Z")
_CHART_RE = re.compile(r"^\s+chart:\s*[\"']?([^\s\"'#{}]+)", re.MULTILINE)


class RegistryError(RuntimeError):
    pass


class TransientRegistryError(RegistryError):
    """A failure that says nothing about the registry's actual contents.

    Cloudflare Access intermittently answers the runner instead of zot, which
    makes an authenticated read look like a bare 401 and a tag lookup look like
    a missing tag. Reporting that as drift pages on a phantom, so the probe
    distinguishes it and the record is marked inconclusive.
    """


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


@dataclasses.dataclass(frozen=True)
class ImageReference:
    registry: str
    repository: str
    tag: str | None = None
    digest: str | None = None

    @classmethod
    def parse(cls, value: str) -> ImageReference:
        raw = value.strip()
        if not raw or any(char.isspace() for char in raw):
            raise RegistryError(f"invalid image reference: {value!r}")
        if "://" in raw:
            raise RegistryError("image references must not contain a URL scheme")

        name, separator, digest = raw.partition("@")
        if separator and (not _DIGEST_RE.fullmatch(digest) or "@" in digest):
            raise RegistryError(f"invalid sha256 digest in image reference: {raw}")

        slash = name.rfind("/")
        colon = name.rfind(":")
        tag: str | None = None
        if colon > slash:
            tag = name[colon + 1 :]
            name = name[:colon]
            if not _TAG_RE.fullmatch(tag):
                raise RegistryError(f"invalid image tag in reference: {raw}")

        if name != name.lower():
            raise RegistryError(f"repository names must be lowercase: {raw}")

        parts = name.split("/")
        if not all(parts):
            raise RegistryError(f"invalid repository in image reference: {raw}")
        first = parts[0].lower()
        if "." in first or ":" in first or first == "localhost":
            registry = first
            repository = "/".join(parts[1:])
        else:
            registry = "docker.io"
            repository = "/".join(parts)
        if registry == "docker.io" and "/" not in repository:
            repository = f"library/{repository}"
        if not repository or not _REPOSITORY_RE.fullmatch(repository):
            raise RegistryError(f"invalid repository in image reference: {raw}")
        _validate_registry(registry)
        return cls(registry, repository, tag, digest or None)

    @property
    def canonical(self) -> str:
        suffix = f":{self.tag}" if self.tag else ""
        if self.digest:
            suffix += f"@{self.digest}"
        return f"{self.registry}/{self.repository}{suffix}"

    @property
    def immutable(self) -> str:
        if not self.digest:
            raise RegistryError(f"reference is not digest-pinned: {self.canonical}")
        return f"{self.registry}/{self.repository}@{self.digest}"


def _validate_registry(registry: str) -> None:
    if registry != registry.lower() or "/" in registry or not registry:
        raise RegistryError(f"invalid registry hostname: {registry}")
    host, separator, port = registry.rpartition(":")
    hostname = host if separator else registry
    if separator and (not port.isdigit() or not 1 <= int(port) <= 65535):
        raise RegistryError(f"invalid registry port: {registry}")
    if not re.fullmatch(r"(?:localhost|[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)", hostname):
        raise RegistryError(f"invalid registry hostname: {registry}")


def image_kind(reference: ImageReference) -> str:
    if reference.registry == DEFAULT_REGISTRY and reference.repository.startswith(
        "apps/"
    ):
        return "first-party"
    if reference.registry in {
        "docker.io",
        "ghcr.io",
    } and reference.repository.startswith("jeff7712/"):
        return "first-party"
    return "upstream"


def destination_repository(reference: ImageReference, kind: str | None = None) -> str:
    selected_kind = kind or image_kind(reference)
    if selected_kind == "first-party":
        if reference.registry == DEFAULT_REGISTRY and reference.repository.startswith(
            "apps/"
        ):
            return reference.repository
        if not reference.repository.startswith("jeff7712/"):
            raise RegistryError(
                f"first-party repository lacks the expected owner: {reference.repository}"
            )
        destination = f"apps/{reference.repository.removeprefix('jeff7712/')}"
    elif selected_kind == "upstream":
        if ":" in reference.registry:
            host, port = reference.registry.rsplit(":", 1)
            destination = f"upstream/{host}/port-{port}/{reference.repository}"
        else:
            destination = f"upstream/{reference.registry}/{reference.repository}"
    else:
        raise RegistryError(f"unknown image kind: {selected_kind}")
    if not _REPOSITORY_RE.fullmatch(destination):
        raise RegistryError(f"derived invalid destination repository: {destination}")
    return destination


def _stable_id(reference: ImageReference, kind: str) -> str:
    identity = reference.canonical.encode()
    slug = re.sub(r"[^a-z0-9]+", "-", reference.repository).strip("-")[:48]
    return f"{kind}-{slug}-{hashlib.sha256(identity).hexdigest()[:12]}"


def _decode_local_upstream_mirror(
    reference: ImageReference, destination_registry: str
) -> ImageReference | None:
    prefix = "upstream/"
    if (
        reference.registry != destination_registry
        or not reference.repository.startswith(prefix)
    ):
        return None
    try:
        return ImageReference.parse(
            reference.repository.removeprefix(prefix)
            + (f":{reference.tag}" if reference.tag else "")
            + (f"@{reference.digest}" if reference.digest else "")
        )
    except RegistryError:
        return None


def _source_revision(root: pathlib.Path) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unavailable"


def _timestamp() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


def build_live_snapshot(
    payload: Mapping[str, Any], *, observed_at: str | None = None
) -> dict[str, Any]:
    if payload.get("kind") != "List" or not isinstance(payload.get("items"), list):
        raise RegistryError("kubectl workload response must be a Kubernetes List")

    images: dict[str, set[str]] = {}
    for item in payload["items"]:
        if not isinstance(item, dict):
            raise RegistryError("kubectl workload response contains an invalid item")
        kind = item.get("kind")
        metadata = item.get("metadata")
        if not isinstance(metadata, dict):
            continue
        namespace = metadata.get("namespace", "default")
        name = metadata.get("name")
        if not isinstance(name, str):
            continue

        if kind == "Pod":
            pod_status = item.get("status")
            if isinstance(pod_status, dict) and pod_status.get("phase") in {
                "Succeeded",
                "Failed",
            }:
                continue
            spec = item.get("spec") or {}
            status_fields = (
                "initContainerStatuses",
                "containerStatuses",
                "ephemeralContainerStatuses",
            )
            consumer_prefix = f"{namespace}/{name}"
        elif kind == "Job":
            job_status = item.get("status") or {}
            conditions = job_status.get("conditions", [])
            if job_status.get("completionTime") or any(
                isinstance(condition, dict)
                and condition.get("status") == "True"
                and condition.get("type") in {"Complete", "Failed"}
                for condition in conditions
            ):
                continue
            spec = (item.get("spec") or {}).get("template", {}).get("spec", {})
            status_fields = ()
            consumer_prefix = f"{namespace}/job-{name}"
        elif kind == "CronJob":
            spec = (
                (item.get("spec") or {})
                .get("jobTemplate", {})
                .get("spec", {})
                .get("template", {})
                .get("spec", {})
            )
            status_fields = ()
            consumer_prefix = f"{namespace}/cronjob-{name}"
        else:
            continue

        if not isinstance(spec, dict):
            continue
        statuses: dict[str, str] = {}
        status = item.get("status", {})
        if isinstance(status, dict):
            for field in status_fields:
                entries = status.get(field, [])
                if isinstance(entries, list):
                    statuses.update(
                        {
                            entry["name"]: entry["imageID"]
                            for entry in entries
                            if isinstance(entry, dict)
                            and isinstance(entry.get("name"), str)
                            and isinstance(entry.get("imageID"), str)
                        }
                    )

        containers = []
        for field in ("initContainers", "containers", "ephemeralContainers"):
            values = spec.get(field, [])
            if isinstance(values, list):
                containers.extend(values)
        for container in containers:
            if not isinstance(container, dict):
                continue
            container_name = container.get("name")
            spec_image = container.get("image")
            if not isinstance(container_name, str) or not isinstance(spec_image, str):
                continue
            reference = ImageReference.parse(spec_image)
            image_id = statuses.get(container_name, "").removeprefix(
                "docker-pullable://"
            )
            if reference.digest is None and "@sha256:" in image_id:
                observed = ImageReference.parse(image_id)
                if (
                    observed.registry == reference.registry
                    and observed.repository == reference.repository
                    and observed.digest is not None
                ):
                    reference = dataclasses.replace(reference, digest=observed.digest)
            consumer = f"{consumer_prefix}/{container_name}"
            images.setdefault(reference.canonical, set()).add(consumer)

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "registry-observed-images",
        "observed_at": observed_at or _timestamp(),
        "evidence": "sanitized read-only Kubernetes Pod, Job, and CronJob image snapshot",
        "coverage": ["helm-generated", "k3s-bootstrap", "live-workloads"],
        "images": [
            {"reference": reference, "consumers": sorted(consumers)}
            for reference, consumers in sorted(images.items())
        ],
    }


def refresh_live_snapshot(root: pathlib.Path) -> dict[str, Any]:
    try:
        result = subprocess.run(
            ["kubectl", "get", "pods,jobs,cronjobs", "-A", "-o", "json"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RegistryError("cannot read live Kubernetes image inventory") from error
    if result.returncode != 0:
        raise RegistryError("kubectl could not read live Kubernetes image inventory")
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RegistryError(
            "kubectl returned invalid JSON for live image inventory"
        ) from error
    snapshot = build_live_snapshot(payload)
    atomic_write_json(root / "registry/observed-images.json", snapshot)
    return snapshot


def discover_inventory(root: pathlib.Path) -> dict[str, Any]:
    root = root.resolve()
    candidates = [root / "gitops", root / "flake"]
    files: list[pathlib.Path] = []
    for candidate in candidates:
        if candidate.exists():
            files.extend(
                path
                for path in candidate.rglob("*")
                if path.is_file() and path.suffix in {".yaml", ".yml", ".nix", ".json"}
            )

    found: dict[str, dict[str, Any]] = {}
    gaps: list[dict[str, Any]] = []
    for path in sorted(files):
        text = path.read_text(encoding="utf-8")
        relative = path.relative_to(root).as_posix()
        for match in _IMAGE_FIELD_RE.finditer(text):
            raw = match.group(1).rstrip(",")
            try:
                reference = ImageReference.parse(raw)
            except RegistryError:
                continue
            line = text.count("\n", 0, match.start()) + 1
            consumer = f"{relative}:{line}"
            key = reference.canonical
            entry = found.setdefault(
                key,
                _inventory_entry(reference),
            )
            entry["consumers"].append(consumer)
        if _KIND_RE.search(text):
            chart_match = _CHART_RE.search(text)
            gaps.append(
                {
                    "id": f"helm-generated:{relative}",
                    "class": "helm-generated",
                    "consumer": relative,
                    "input": chart_match.group(1) if chart_match else "unknown-chart",
                    "reason": "chart-generated workload images require a pinned render or live reconciliation",
                }
            )

    observed_coverage: set[str] = set()
    observed_path = root / "registry/observed-images.json"
    if observed_path.exists():
        observed = read_json(observed_path)
        if (
            observed.get("schema_version") != SCHEMA_VERSION
            or observed.get("kind") != "registry-observed-images"
        ):
            raise RegistryError("unsupported or invalid observed image schema")
        coverage = observed.get("coverage", [])
        if not isinstance(coverage, list) or not all(
            isinstance(item, str) for item in coverage
        ):
            raise RegistryError("observed-images coverage must be an array of strings")
        observed_coverage.update(coverage)
        for index, item in enumerate(observed.get("images", [])):
            if not isinstance(item, dict) or not isinstance(item.get("reference"), str):
                raise RegistryError(f"observed-images images[{index}] is invalid")
            reference = ImageReference.parse(item["reference"])
            consumers = item.get("consumers")
            if (
                not isinstance(consumers, list)
                or not consumers
                or not all(
                    isinstance(consumer, str) and consumer for consumer in consumers
                )
            ):
                raise RegistryError(
                    f"observed-images images[{index}].consumers is invalid"
                )
            matching_key = next(
                (
                    key
                    for key, candidate in found.items()
                    if candidate["source"]["registry"] == reference.registry
                    and candidate["source"]["repository"] == reference.repository
                    and (
                        candidate["source"]["digest"] == reference.digest
                        if reference.digest is not None
                        else candidate["source"]["tag"] == reference.tag
                    )
                ),
                None,
            )
            if matching_key is not None:
                entry = found.pop(matching_key)
                candidate_tag = entry["source"]["tag"]
                merged_reference = ImageReference(
                    reference.registry,
                    reference.repository,
                    reference.tag if reference.tag is not None else candidate_tag,
                    reference.digest,
                )
                entry["source"] = {
                    "registry": merged_reference.registry,
                    "repository": merged_reference.repository,
                    "tag": merged_reference.tag,
                    "digest": merged_reference.digest,
                    "reference": merged_reference.canonical,
                }
                entry["id"] = _stable_id(merged_reference, entry["kind"])
                found[merged_reference.canonical] = entry
            else:
                entry = found.setdefault(
                    reference.canonical, _inventory_entry(reference)
                )
            manifest = item.get("manifest")
            if manifest is not None:
                if (
                    not isinstance(manifest, dict)
                    or not isinstance(manifest.get("media_type"), str)
                    or not isinstance(manifest.get("platforms"), list)
                    or not all(
                        isinstance(platform, str) for platform in manifest["platforms"]
                    )
                ):
                    raise RegistryError(
                        f"observed-images images[{index}].manifest is invalid"
                    )
                entry["observed_manifest"] = manifest
            entry["consumers"].extend(f"observed:{consumer}" for consumer in consumers)

    gaps = [gap for gap in gaps if gap["class"] not in observed_coverage]

    if (
        root / "flake/modules/k3s-server.nix"
    ).exists() and "k3s-bootstrap" not in observed_coverage:
        gaps.append(
            {
                "id": "k3s-bootstrap:flake/modules/k3s-server.nix",
                "class": "k3s-bootstrap",
                "consumer": "flake/modules/k3s-server.nix",
                "input": "k3s runtime defaults",
                "reason": "sandbox and packaged bootstrap image references are not rendered in source",
            }
        )
    if "live-workloads" not in observed_coverage:
        gaps.append(
            {
                "id": "live-workloads:cluster",
                "class": "live-workloads",
                "consumer": "cluster",
                "input": "Pods, init containers, ephemeral containers, Jobs, and CronJobs",
                "reason": "offline discovery does not contact the cluster; reconcile a fresh sanitized live snapshot",
            }
        )
    catalog = root / "config/ci/applications.json"
    applications = (
        {app.artifact_repository: app for app in load_catalog(catalog)}
        if catalog.exists()
        else {}
    )
    for entry in found.values():
        if entry["kind"] == "first-party":
            application = applications.get(entry["destination_repository"])
            if application is not None:
                entry["producer"] = {
                    "owner": application.repository.split("/")[0].lower(),
                    "location": f"forgejo:{application.repository}",
                    "pipeline_status": "configured-local",
                    "local_publisher": f"forgejo-{application.id}",
                }
            gaps.append(
                {
                    "id": f"producer:{entry['id']}",
                    "class": "producer-pipeline",
                    "consumer": ",".join(entry["consumers"]),
                    "input": entry["source"]["reference"],
                    "reason": "producer pipeline location and local-registry publication are not proven by this repository",
                    "blocking": False,
                }
            )

    entries = sorted(found.values(), key=lambda item: item["id"])
    for entry in entries:
        entry["consumers"] = sorted(set(entry["consumers"]))
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "registry-inventory",
        "generated_at": _timestamp(),
        "source_revision": _source_revision(root),
        "scope": {
            "root": ".",
            "sources": [
                "gitops",
                "flake",
                "registry/observed-images.json",
            ],
            "exhaustive": False,
        },
        "images": entries,
        "unresolved_inputs": sorted(gaps, key=lambda item: item["id"]),
    }


def _inventory_entry(reference: ImageReference) -> dict[str, Any]:
    kind = image_kind(reference)
    return {
        "id": _stable_id(reference, kind),
        "kind": kind,
        "source": {
            "registry": reference.registry,
            "repository": reference.repository,
            "tag": reference.tag,
            "digest": reference.digest,
            "reference": reference.canonical,
        },
        "destination_repository": destination_repository(reference, kind),
        "consumers": [],
        "producer": (
            {
                "owner": "jeff7712",
                "location": f"external-image-repository:{reference.registry}/{reference.repository}",
                "pipeline_status": "unverified",
            }
            if kind == "first-party"
            else None
        ),
        "retention_class": "deployed",
    }


def atomic_write_json(path: pathlib.Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(value, indent=2, sort_keys=True) + "\n"
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def atomic_write_private(path: pathlib.Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
        _fsync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def atomic_write_bytes(path: pathlib.Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _fsync_directory(path: pathlib.Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def read_json(path: pathlib.Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RegistryError(f"cannot read valid JSON from {path}: {error}") from error
    if not isinstance(value, dict):
        raise RegistryError(f"expected a JSON object in {path}")
    return value


def load_inventory(path: pathlib.Path) -> dict[str, Any]:
    value = read_json(path)
    if (
        value.get("schema_version") != SCHEMA_VERSION
        or value.get("kind") != "registry-inventory"
    ):
        raise RegistryError("unsupported or invalid registry inventory schema")
    images = value.get("images")
    if not isinstance(images, list):
        raise RegistryError("inventory images must be an array")
    return value


def load_lock(path: pathlib.Path, *, allow_incomplete: bool = False) -> dict[str, Any]:
    value = read_json(path)
    errors = validate_lock(value, allow_incomplete=allow_incomplete)
    if errors:
        raise RegistryError("invalid image lock: " + "; ".join(errors))
    return value


def validate_lock(
    value: Mapping[str, Any], *, allow_incomplete: bool = False
) -> list[str]:
    errors: list[str] = []
    if value.get("schema_version") != SCHEMA_VERSION:
        errors.append("unknown schema_version")
    if value.get("kind") != "registry-image-lock":
        errors.append("kind must be registry-image-lock")
    destination_registry = value.get("destination_registry")
    try:
        _validate_registry(str(destination_registry))
    except RegistryError as error:
        errors.append(str(error))
    records = value.get("images")
    if not isinstance(records, list):
        return errors + ["images must be an array"]
    seen_ids: set[str] = set()
    tag_owners: dict[tuple[str, str], tuple[str, str]] = {}
    repository_sources: dict[str, tuple[str, str]] = {}
    for index, record in enumerate(records):
        prefix = f"images[{index}]"
        if not isinstance(record, dict):
            errors.append(f"{prefix} must be an object")
            continue
        identifier = record.get("id")
        if not isinstance(identifier, str) or not re.fullmatch(
            r"[a-z0-9][a-z0-9.-]{0,127}", identifier
        ):
            errors.append(f"{prefix}.id is invalid")
        elif identifier in seen_ids:
            errors.append(f"duplicate id {identifier}")
        else:
            seen_ids.add(identifier)
        kind = record.get("kind")
        if kind not in {"first-party", "upstream"}:
            errors.append(f"{prefix}.kind is invalid")
        source = record.get("source")
        source_identity: tuple[str, str] | None = None
        if not isinstance(source, dict):
            errors.append(f"{prefix}.source must be an object")
        else:
            try:
                parsed = ImageReference.parse(str(source.get("reference", "")))
                if parsed.registry != source.get(
                    "registry"
                ) or parsed.repository != source.get("repository"):
                    errors.append(f"{prefix}.source fields disagree with reference")
                if parsed.digest != source.get("digest"):
                    errors.append(f"{prefix}.source digest disagrees with reference")
                source_identity = (parsed.registry, parsed.repository)
            except RegistryError as error:
                errors.append(f"{prefix}.source: {error}")
        digest = record.get("digest")
        if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
            errors.append(f"{prefix}.digest must be a sha256 digest")
        media_type = record.get("media_type")
        if not isinstance(media_type, str) or "/" not in media_type:
            errors.append(f"{prefix}.media_type is invalid")
        platforms = record.get("platforms")
        if not isinstance(platforms, list):
            errors.append(f"{prefix}.platforms must be an array")
        else:
            for platform in platforms:
                if not isinstance(platform, str) or not re.fullmatch(
                    r"[a-z0-9_-]+/[a-z0-9_.-]+(?:/[a-z0-9_.-]+)?", platform
                ):
                    errors.append(f"{prefix}.platforms contains an invalid platform")
        consumers = record.get("consumers")
        if (
            not isinstance(consumers, list)
            or not consumers
            or not all(isinstance(item, str) and item for item in consumers)
        ):
            errors.append(f"{prefix}.consumers must classify at least one consumer")
        if kind == "first-party":
            producer = record.get("producer")
            if (
                not isinstance(producer, dict)
                or not producer.get("owner")
                or not producer.get("location")
            ):
                errors.append(f"{prefix}.producer is required for first-party images")
            if isinstance(producer, dict) and "local_publisher" in producer:
                expected = "forgejo-" + str(
                    record.get("destination_repository", "")
                ).removeprefix("apps/")
                if producer["local_publisher"] != expected:
                    errors.append(
                        f"{prefix}.producer.local_publisher must match its application"
                    )
        if record.get("retention_class") not in {"deployed", "rollback", "candidate"}:
            errors.append(f"{prefix}.retention_class is invalid")
        destination = record.get("destination_repository")
        if not isinstance(destination, str) or not _REPOSITORY_RE.fullmatch(
            destination
        ):
            errors.append(f"{prefix}.destination_repository is invalid")
        elif source_identity:
            previous = repository_sources.setdefault(destination, source_identity)
            if previous != source_identity:
                errors.append(
                    f"destination {destination} maps conflicting source identities"
                )
        tags = record.get("destination_tags")
        if not isinstance(tags, list) or not tags:
            errors.append(f"{prefix}.destination_tags must be a nonempty array")
        elif isinstance(destination, str) and isinstance(digest, str):
            for tag in tags:
                if not isinstance(tag, str) or not _TAG_RE.fullmatch(tag):
                    errors.append(f"{prefix}.destination_tags contains an invalid tag")
                    continue
                key = (destination, tag)
                owner = (str(identifier), digest)
                previous = tag_owners.setdefault(key, owner)
                if previous[1] != digest:
                    errors.append(
                        f"destination tag {destination}:{tag} has conflicting digests"
                    )
                # A retention tag encodes the digest it is meant to pin. If the
                # two disagree the tag resolves to a manifest this record does
                # not describe, so the digest it is supposed to protect becomes
                # unreferenced and collectable. A roll that updates the digest
                # without renaming the tag produces exactly that, and the
                # mismatch is invisible to every other check here because both
                # fields are individually well formed.
                retention_class = record.get("retention_class")
                if (
                    tag.startswith("retention-")
                    and isinstance(retention_class, str)
                    and isinstance(digest, str)
                ):
                    expected = (
                        f"retention-{retention_class}-"
                        f"{digest.removeprefix('sha256:')[:16]}"
                    )
                    if tag != expected:
                        errors.append(
                            f"{prefix}.destination_tags entry {tag} does not match "
                            f"this record's digest; expected {expected}"
                        )
        referrers = record.get("referrers")
        if not isinstance(referrers, dict) or not isinstance(
            referrers.get("required"), list
        ):
            errors.append(f"{prefix}.referrers.required must be an array")
        authenticity = record.get("authenticity")
        if not isinstance(authenticity, dict) or authenticity.get("status") not in {
            "verified",
            "copied-unverified",
            "absent",
            "unsupported",
            "not-required",
        }:
            errors.append(f"{prefix}.authenticity.status is invalid")
    unresolved = value.get("unresolved_inputs", [])
    if not isinstance(unresolved, list):
        errors.append("unresolved_inputs must be an array")
    elif not allow_incomplete:
        blocking = [
            item
            for item in unresolved
            if not isinstance(item, dict) or item.get("blocking", True)
        ]
        if blocking:
            errors.append(f"{len(blocking)} blocking unresolved inputs remain")
    return errors


def _platforms(manifest: Mapping[str, Any]) -> list[str]:
    values: set[str] = set()
    descriptors = manifest.get("manifests", [])
    if not isinstance(descriptors, list):
        return []
    for descriptor in descriptors:
        if not isinstance(descriptor, dict):
            continue
        platform = descriptor.get("platform")
        if not isinstance(platform, dict):
            continue
        os_name = platform.get("os")
        architecture = platform.get("architecture")
        variant = platform.get("variant")
        if isinstance(os_name, str) and isinstance(architecture, str):
            value = f"{os_name}/{architecture}"
            if isinstance(variant, str) and variant:
                value += f"/{variant}"
            values.add(value)
    return sorted(values)


def _dest_auth_header() -> str | None:
    """The `Authorization` value the destination auth file supplies, if any."""
    variable = os.environ.get("REGISTRY_DEST_AUTH_FILE")
    if not variable:
        return None
    try:
        payload = json.loads(pathlib.Path(variable).read_text(encoding="utf-8"))
        config = payload["auths"][DEFAULT_REGISTRY]
    except (OSError, KeyError, TypeError, ValueError):
        return None
    auth = config.get("auth") if isinstance(config, dict) else None
    return f"Basic {auth}" if isinstance(auth, str) else None


def _registry_from_args(args: Sequence[str]) -> str | None:
    """The registry an skopeo invocation targets, from its `docker://` argument."""
    for argument in args:
        if argument.startswith("docker://"):
            remainder = argument.removeprefix("docker://")
            return remainder.split("/", 1)[0] or None
    return None


def _interstitial_reason(registry: str) -> str | None:
    """Describe why the registry cannot be trusted right now, or None if it can.

    A 401 from the registry's own auth challenge is healthy, so it is not
    reported. What must be caught is Cloudflare Access answering in zot's
    place, which surfaces as a redirect into its login flow or as a challenge
    header, and plain unreachability.
    """
    request = urllib.request.Request(f"https://{registry}/v2/", method="GET")
    header = _dest_auth_header()
    if header:
        request.add_header("Authorization", header)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=10) as response:
            del response
            return None
    except urllib.error.HTTPError as error:
        intercepted = _interception(error.code, _header_map(error.headers))
        if intercepted is not None:
            return intercepted
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return f"registry unreachable: {error}"


def _reference_from_args(args: Sequence[str]) -> tuple[str, str, str] | None:
    """Split a skopeo `docker://` argument into registry, repository, reference."""
    targets = [a for a in args if a.startswith("docker://")]
    if not targets:
        return None
    remainder = targets[-1].removeprefix("docker://")
    registry, _, path = remainder.partition("/")
    if not registry or not path:
        return None
    for separator in ("@", ":"):
        repository, found, reference = path.rpartition(separator)
        if found and repository and reference:
            return registry, repository, reference
    return registry, path, ""


def _header_map(headers: Any) -> dict[str, str]:
    """HTTPError carries an email.message.Message, which is not a Mapping."""
    if not headers:
        return {}
    return {str(key): str(value) for key, value in headers.items()}


def _interception(status: int, headers: Mapping[str, str] | None) -> str | None:
    """Describe a Cloudflare Access interception, or None if this is the registry.

    Cloudflare answering in zot's place is not a registry verdict, so it must
    never be read as one. Redirects are not followed, so an Access redirect
    arrives here as a 3xx rather than as the login page.
    """
    location = (headers or {}).get("Location") or (headers or {}).get("location") or ""
    if status in {301, 302, 303, 307, 308} and (
        "/cdn-cgi/access" in location or "access/login" in location
    ):
        return f"Cloudflare Access intercepted the request (redirected to {location[:120]})"
    if status == 403 and (headers or {}).get("cf-mitigated"):
        return "Cloudflare Access returned a challenge instead of registry data"
    return None


def _spurious_failure(args: Sequence[str]) -> str | None:
    """Why a failed operation does not reflect the registry, or None if it does.

    Probing only `/v2/` is not enough: an edge answering for the registry, and
    zot rejecting the credential, both answer individual requests while the rest
    of the run succeeds. Asking for the exact repository and reference the
    operation failed on, with the same credential, separates the three cases
    that matter:

    - the registry serves it, so the tool's failure was spurious;
    - the path is intercepted or the registry is unreachable, so nothing is
      known;
    - zot answers 404, or denies access with 403, which is a verdict about the
      content and is reported as drift.

    A 401 is deliberately inconclusive. zot returns it when it rejects the
    credential, and its journal shows those arriving in a contiguous run
    partway through a check, which is how a credential problem was mistaken for
    missing content three times.
    """
    parsed = _reference_from_args(args)
    if parsed is None:
        return None
    registry, repository, reference = parsed
    if not reference:
        return None
    request = urllib.request.Request(
        f"https://{registry}/v2/{repository}/manifests/{reference}", method="GET"
    )
    header = _dest_auth_header()
    anonymous = header is None
    if header:
        request.add_header("Authorization", header)
    for media_type in _INDEX_MEDIA_TYPES:
        request.add_header("Accept", media_type)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=15) as response:
            if response.status == 200:
                return (
                    f"{repository}:{reference} is served by {registry} when read "
                    "directly, so the tool's failure was not the registry's answer"
                )
            return None
    except urllib.error.HTTPError as error:
        intercepted = _interception(error.code, _header_map(error.headers))
        if intercepted is not None:
            return f"{intercepted} while reading {repository}:{reference}"
        if error.code == 401:
            # zot answers 401 when it rejects the credential and 404 when the
            # content is absent, so a 401 is never a statement about what the
            # registry holds. The journal shows these arriving in a contiguous
            # run partway through a check, which is why they looked like drift.
            #
            # Say so plainly when the probe went out unauthenticated. That is a
            # configuration fault and was otherwise invisible: the probe looked
            # like it had consulted the registry and been refused, when in fact
            # it had never identified itself.
            cause = (
                "the probe carried no credential, so it asked as an anonymous "
                "reader and a 401 is the expected answer"
                if anonymous
                else "zot rejected the credential"
            )
            return (
                f"cannot tell whether {repository}:{reference} is present: "
                f"{cause} (401)"
            )
        # A 404, and a 403 from the access policy, are the registry's own
        # verdicts about content or about who may read it. An anonymous 404 is
        # still a real answer about absence.
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        return f"registry unreachable while reading {repository}:{reference}: {error}"
    return None


def _manifest_url(reference: str) -> tuple[str, str]:
    """The registry, and the `/v2/...` path, for a manifest read."""
    bare = reference.removeprefix("docker://")
    registry, _, remainder = bare.partition("/")
    if not registry or not remainder:
        raise RegistryError(f"cannot parse an image reference from {reference!r}")
    repository, separator, tail = remainder.rpartition("@")
    if not separator or "/" in tail or not _DIGEST_RE.fullmatch(tail):
        repository, separator, tail = remainder.rpartition(":")
        if not separator or "/" in tail or not _TAG_RE.fullmatch(tail):
            raise RegistryError(f"cannot parse an image reference from {reference!r}")
    if not repository:
        raise RegistryError(f"cannot parse an image reference from {reference!r}")
    if registry == "docker.io":
        registry = "registry-1.docker.io"
    return registry, f"{repository}/manifests/{tail}"


def _next_page(headers: Mapping[str, str] | None) -> str:
    """The path of the next page from a `Link: <...>; rel="next"` header."""
    raw = (headers or {}).get("link") or (headers or {}).get("Link") or ""
    for value in raw.split(","):
        match = re.match(r'\s*<([^>]+)>\s*;\s*rel="?next"?', value)
        if match:
            url = match.group(1)
            _, _, tail = url.partition("/v2/")
            return tail if tail else ""
    return ""


def _bearer_challenge(headers: Mapping[str, str] | None) -> dict[str, str] | None:
    """Parse a `WWW-Authenticate: Bearer` challenge into its parameters."""
    raw = (headers or {}).get("www-authenticate") or (headers or {}).get(
        "WWW-Authenticate"
    )
    if not raw or not raw.lower().startswith("bearer"):
        return None
    challenge = {"realm": "", "service": "", "scope": ""}
    for key, value in re.findall(r'(\w+)="([^"]*)"', raw):
        name = key.lower()
        if name in challenge:
            challenge[name] = value
    return challenge if challenge["realm"] else None


class OciClient:
    def __init__(
        self,
        *,
        timeout: int = 60,
        retries: int = 2,
        cache_dir: pathlib.Path | None | bool = None,
    ) -> None:
        if timeout < 1 or retries < 0 or retries > 5:
            raise RegistryError("timeout and retry bounds are invalid")
        self.timeout = timeout
        self.retries = retries
        if cache_dir is False:
            self.cache_dir: pathlib.Path | None = None
        elif isinstance(cache_dir, pathlib.Path):
            self.cache_dir = cache_dir
        elif cache_dir is None or cache_dir is True:
            env_dir = os.environ.get("REGISTRY_MANIFEST_CACHE_DIR")
            if env_dir:
                self.cache_dir = pathlib.Path(env_dir)
            elif env_dir == "":
                self.cache_dir = None
            else:
                self.cache_dir = pathlib.Path.cwd() / ".agent-cache" / "manifests"
        else:
            raise RegistryError(f"invalid cache_dir: {cache_dir!r}")
        self.inspect_tool = (
            "skopeo"
            if shutil.which("skopeo")
            else "crane"
            if shutil.which("crane")
            else None
        )
        self.copy_tool = "skopeo" if shutil.which("skopeo") else None

    @staticmethod
    def _extract_digest(reference: str) -> str | None:
        stripped = reference.removeprefix("docker://")
        if "@" in stripped:
            _, _, digest_val = stripped.partition("@")
            if _DIGEST_RE.fullmatch(digest_val):
                return digest_val
        return None

    def raw_manifest(
        self,
        reference: str,
        *,
        destination: bool = False,
        timeout: float | None = None,
    ) -> bytes:
        expected_digest = self._extract_digest(reference)
        if not destination and expected_digest and self.cache_dir is not None:
            cache_file = (
                self.cache_dir / f"{expected_digest.removeprefix('sha256:')}.json"
            )
            if cache_file.is_file():
                try:
                    content = cache_file.read_bytes()
                    if (
                        "sha256:" + hashlib.sha256(content).hexdigest()
                        == expected_digest
                    ):
                        return content
                    cache_file.unlink(missing_ok=True)
                except OSError:
                    pass

        accept = ", ".join(
            sorted(
                _INDEX_MEDIA_TYPES
                | {
                    "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.v2+json",
                }
            )
        )
        _, _, raw = self._get(
            *_manifest_url(reference),
            destination=destination,
            accept=accept,
            timeout=self.timeout if timeout is None else timeout,
            operation="manifest inspection",
        )
        if not destination and self.cache_dir is not None:
            fetched_digest = "sha256:" + hashlib.sha256(raw).hexdigest()
            if expected_digest is None or fetched_digest == expected_digest:
                cache_file = (
                    self.cache_dir / f"{fetched_digest.removeprefix('sha256:')}.json"
                )
                try:
                    atomic_write_bytes(cache_file, raw)
                except OSError:
                    pass
        return raw

    def _auth_header(self, destination: bool, registry: str) -> str | None:
        """The `Authorization` value for the configured auth file, if any."""
        variable = (
            "REGISTRY_DEST_AUTH_FILE" if destination else "REGISTRY_SOURCE_AUTH_FILE"
        )
        path = os.environ.get(variable)
        if not path:
            return None
        try:
            payload = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
            auths = payload["auths"]
        except (OSError, KeyError, TypeError, ValueError):
            return None
        if not isinstance(auths, dict):
            return None
        aliases = {registry}
        if registry in {"docker.io", "registry-1.docker.io"}:
            aliases.update({"docker.io", "registry-1.docker.io", "index.docker.io"})
        for server, config in auths.items():
            host = urllib.parse.urlparse(
                server if "://" in server else f"https://{server}"
            ).netloc
            if host not in aliases:
                continue
            if not isinstance(config, dict):
                continue
            auth = config.get("auth")
            if isinstance(auth, str) and auth:
                return f"Basic {auth}"
        return None

    def _fetch_bearer_token(
        self, challenge: Mapping[str, str], destination: bool, registry: str
    ) -> str | None:
        """Exchange the credential for a bearer token at the challenge's realm."""
        query = {
            key: value
            for key, value in (
                ("service", challenge.get("service")),
                ("scope", challenge.get("scope")),
            )
            if value
        }
        url = challenge["realm"] + "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(url, method="GET")
        header = self._auth_header(destination, registry)
        if header:
            request.add_header("Authorization", header)
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=self.timeout) as response:
                payload = json.loads(response.read())
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
            return None
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict):
            return None
        token = payload.get("token") or payload.get("access_token")
        return token if isinstance(token, str) and token else None

    def _get(
        self,
        registry: str,
        path: str,
        *,
        destination: bool,
        accept: str,
        timeout: float,
        operation: str,
    ) -> tuple[int, dict[str, str], bytes]:
        """One authenticated GET, with the status code handed back to the caller.

        Reading in-process rather than shelling out is what removes the
        failure mode this whole exercise was about: `skopeo` issues an
        unauthenticated `/v2/` challenge before every read, and zot counts those
        against `failDelay`, so a busy run of checks tripped zot's brute-force
        protection and it began answering 401 to credentials that had just
        worked. One request, already authenticated, and the status is visible
        here instead of only in the tool's exit code, so absence, refusal and
        interception are told apart without a second confirming request.
        """
        request = urllib.request.Request(
            f"https://{registry}/v2/{path.lstrip('/')}", method="GET"
        )
        request.add_header("Accept", accept)
        header = self._auth_header(destination, registry)
        anonymous = header is None
        if header:
            request.add_header("Authorization", header)
        attempts = self.retries
        retried_with_token = False
        last: tuple[int, dict[str, str], bytes] | None = None
        for attempt in range(attempts + 1):
            opener = urllib.request.build_opener(_NoRedirect)
            try:
                with opener.open(request, timeout=timeout) as response:
                    last = (
                        response.status,
                        _header_map(response.headers),
                        response.read(),
                    )
                    break
            except urllib.error.HTTPError as error:
                headers = _header_map(error.headers)
                body = error.read()
                intercepted = _interception(error.code, headers)
                if intercepted is not None:
                    raise TransientRegistryError(f"{operation}: {intercepted}")
                challenge = _bearer_challenge(headers)
                if challenge is not None and not retried_with_token:
                    retried_with_token = True
                    token = self._fetch_bearer_token(challenge, destination, registry)
                    if token is not None:
                        # Public upstreams such as ghcr.io and Docker Hub answer
                        # 401 with a bearer challenge even for public images, so
                        # a client that only speaks Basic cannot read them at
                        # all. Retry once with the token the registry asked for.
                        retried = urllib.request.Request(
                            f"https://{registry}/v2/{path.lstrip('/')}", method="GET"
                        )
                        retried.add_header("Accept", accept)
                        retried.add_header("Authorization", f"Bearer {token}")
                        retry_opener = urllib.request.build_opener(_NoRedirect)
                        try:
                            with retry_opener.open(retried, timeout=timeout) as ok:
                                return (
                                    ok.status,
                                    _header_map(ok.headers),
                                    ok.read(),
                                )
                        except urllib.error.HTTPError as retry_error:
                            if retry_error.code not in {401, 403}:
                                raise RegistryError(
                                    f"{operation} failed with HTTP "
                                    f"{retry_error.code} for {registry}/{path}"
                                ) from retry_error
                            error = retry_error
                            headers = _header_map(retry_error.headers)
                        except (
                            urllib.error.URLError,
                            TimeoutError,
                            OSError,
                        ) as retry_error:
                            raise TransientRegistryError(
                                f"{operation}: registry unreachable at {registry}: "
                                f"{retry_error}"
                            ) from retry_error
                if error.code in {401, 403}:
                    # 401 is zot rejecting the credential and 403 is the access
                    # policy denying the read. Neither says whether the content
                    # is present, so neither is a verdict about contents. A 404
                    # below is, and is reported as a real absence.
                    #
                    # Say whether a credential was sent, because a 401 without
                    # one is our own misconfiguration rather than the registry
                    # refusing, and the two look identical from the status alone.
                    sent = (
                        "no credential was sent, so this is our misconfiguration"
                        if anonymous
                        else "the credential was sent and refused"
                    )
                    raise TransientRegistryError(
                        f"{operation}: registry refused with {error.code} for "
                        f"{registry}/{path} and {sent}, so it says nothing about "
                        "whether the content is present"
                    )
                # 404 and 405 are the registry's own answer, so return it rather
                # than raising, and let the caller decide what it means.
                last = (error.code, headers, body)
                break
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                if attempt == attempts:
                    raise TransientRegistryError(
                        f"{operation}: registry unreachable at {registry}: {error}"
                    )
                time.sleep(min(2**attempt, 8))
        assert last is not None
        status, headers, body = last
        if status == 200:
            return status, headers, body
        if status in {401, 403} and anonymous:
            raise TransientRegistryError(
                f"{operation}: registry refused with {status} for {registry}/{path}, and the "
                "request carried no credential, so it is not a statement about "
                "the content"
            )
        raise RegistryError(
            f"{operation} failed with HTTP {status} for {registry}/{path}"
        )

    def blob(
        self, repository: str, digest_value: str, *, destination: bool = False
    ) -> bytes:
        if not _DIGEST_RE.fullmatch(digest_value):
            raise RegistryError(f"invalid blob digest {digest_value!r}")
        registry, path = _manifest_url(f"{repository}@{digest_value}")
        _, _, raw = self._get(
            registry,
            path.replace("/manifests/", "/blobs/", 1),
            destination=destination,
            accept="application/octet-stream",
            timeout=max(self.timeout, 300),
            operation="blob read",
        )
        if "sha256:" + hashlib.sha256(raw).hexdigest() != digest_value:
            raise RegistryError(f"blob {digest_value} failed digest verification")
        return raw

    def list_tags(self, repository: str, *, destination: bool = False) -> list[str]:
        """Every tag in a repository, following the registry's pagination.

        A tag list is paged: ghcr.io returns 100 tags and a `Link` header
        pointing at the rest, so reading only the first page silently hides
        every tag past it. `skopeo list-tags` followed that for us.
        """
        registry, _, name = repository.partition("/")
        if not registry or not name:
            raise RegistryError(f"cannot parse a repository from {repository!r}")
        path = f"{name.rstrip('/')}/tags/list"
        collected: set[str] = set()
        seen_paths: set[str] = set()
        while path and path not in seen_paths:
            seen_paths.add(path)
            _, headers, raw = self._get(
                registry,
                path,
                destination=destination,
                accept="application/json",
                timeout=float(self.timeout),
                operation="tag listing",
            )
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError as error:
                raise RegistryError(
                    f"registry returned invalid tag list JSON for {repository}"
                ) from error
            tags = payload.get("tags") if isinstance(payload, dict) else None
            if tags is None and isinstance(payload, dict):
                tags = payload.get("Tags")
            if not isinstance(tags, list) or not all(
                isinstance(tag, str) for tag in tags
            ):
                raise RegistryError(f"registry returned invalid tags for {repository}")
            collected.update(tags)
            path = _next_page(headers)
        return sorted(collected)

    def copy(
        self, source: str, destination: str, *, timeout: float | None = None
    ) -> None:
        if self.copy_tool != "skopeo":
            raise RegistryError("digest-preserving copy requires skopeo")
        args = [
            "skopeo",
            "--registries-conf",
            "/dev/null",
            "copy",
            "--all",
            "--insecure-policy",
            "--preserve-digests",
        ]
        source_auth = os.environ.get("REGISTRY_SOURCE_AUTH_FILE")
        destination_auth = os.environ.get("REGISTRY_DEST_AUTH_FILE")
        if source_auth:
            args.extend(["--src-authfile", source_auth])
        if destination_auth:
            args.extend(["--dest-authfile", destination_auth])
        args.extend([f"docker://{source}", f"docker://{destination}"])
        self._run(args, operation="digest-preserving copy", retries=0, timeout=timeout)

    def _run(
        self,
        args: Sequence[str],
        *,
        operation: str,
        retries: int | None = None,
        timeout: float | None = None,
    ) -> bytes:
        attempts = self.retries if retries is None else retries
        operation_timeout = self.timeout if timeout is None else timeout
        if operation_timeout <= 0:
            raise RegistryError(f"{operation} timed out")
        for attempt in range(attempts + 1):
            try:
                result = subprocess.run(
                    list(args),
                    capture_output=True,
                    timeout=operation_timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as error:
                if attempt == attempts:
                    raise RegistryError(
                        f"{operation} timed out after {operation_timeout:g} seconds"
                    ) from error
            else:
                if result.returncode == 0:
                    return result.stdout
                if attempt == attempts:
                    detail = result.stderr.decode(errors="replace").strip()
                    suffix = f": {detail}" if detail else ""
                    spurious = _spurious_failure(args)
                    if spurious is not None:
                        raise TransientRegistryError(
                            f"{operation} could not be trusted: {spurious}"
                        )
                    registry = _registry_from_args(args)
                    if registry is not None:
                        reason = _interstitial_reason(registry)
                        if reason is not None:
                            raise TransientRegistryError(
                                f"{operation} could not reach {registry}: {reason}"
                            )
                    raise RegistryError(
                        f"{operation} failed with exit code {result.returncode}{suffix}"
                    )
            time.sleep(min(2**attempt, 8))
        raise AssertionError("unreachable")


def manifest_details(
    client: OciClient, reference: str, *, destination: bool = False
) -> tuple[str, str, list[str]]:
    raw = client.raw_manifest(reference, destination=destination)
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    try:
        manifest = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RegistryError(
            f"registry returned invalid manifest JSON for {reference}"
        ) from error
    if not isinstance(manifest, dict):
        raise RegistryError(
            f"registry returned invalid manifest document for {reference}"
        )
    media_type = manifest.get("mediaType")
    if not isinstance(media_type, str):
        raise RegistryError(f"manifest lacks mediaType for {reference}")
    return digest, media_type, _platforms(manifest)


def resolve_inventory(
    inventory: Mapping[str, Any],
    client: OciClient,
    *,
    destination_registry: str = DEFAULT_REGISTRY,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    unresolved: list[dict[str, str]] = [
        dict(item) for item in inventory.get("unresolved_inputs", [])
    ]
    records: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for image in inventory["images"]:
        source = image["source"]
        reference = ImageReference.parse(source["reference"])
        local_reference = reference
        original_reference = _decode_local_upstream_mirror(
            reference, destination_registry
        )
        if original_reference is not None:
            reference = original_reference
            source = {
                **source,
                "registry": reference.registry,
                "repository": reference.repository,
                "tag": reference.tag,
                "digest": reference.digest,
                "reference": reference.canonical,
            }
        try:
            try:
                inspected = local_reference if original_reference else reference
                observed_digest, media_type, platforms = manifest_details(
                    client,
                    inspected.immutable if inspected.digest else inspected.canonical,
                    destination=inspected.registry == destination_registry,
                )
                resolution = {
                    "status": "local-registry-verified"
                    if original_reference
                    else "source-registry-verified"
                }
            except RegistryError:
                if original_reference is None:
                    raise
                observed_digest, media_type, platforms = manifest_details(
                    client,
                    reference.immutable if reference.digest else reference.canonical,
                )
                resolution = {"status": "source-registry-verified"}
            if reference.digest and observed_digest != reference.digest:
                raise RegistryError(
                    f"source manifest digest mismatch for {reference.canonical}: expected {reference.digest}, observed {observed_digest}"
                )
        except RegistryError as error:
            observed = image.get("observed_manifest")
            if reference.digest and isinstance(observed, dict):
                observed_digest = reference.digest
                media_type = observed["media_type"]
                platforms = observed["platforms"]
                resolution = {
                    "status": "runtime-cache-verified",
                    "reason": str(error),
                }
            else:
                unresolved.append(
                    {
                        "id": f"resolve:{image['id']}",
                        "class": "source-resolution",
                        "consumer": ",".join(image["consumers"]),
                        "input": reference.canonical,
                        "reason": str(error),
                    }
                )
                continue
        digest = reference.digest or observed_digest
        immutable = ImageReference(
            reference.registry, reference.repository, reference.tag, digest
        )
        tags = []
        if reference.tag:
            tags.append(reference.tag)
        tags.append(
            f"retention-{image['retention_class']}-{digest.removeprefix('sha256:')[:16]}"
        )
        record = dict(image)
        if original_reference is not None:
            record["id"] = _stable_id(reference, str(image["kind"]))
            record["destination_repository"] = destination_repository(
                reference, str(image["kind"])
            )
        record.pop("observed_manifest", None)
        existing = by_id.get(record["id"])
        if existing is not None and existing["digest"] == digest:
            # A manifest that names the local mirror path decodes to the
            # same upstream image as its declared source; one record
            # serves both consumers.
            existing["consumers"] = sorted(
                set(existing["consumers"]) | set(record["consumers"])
            )
            continue
        entry = {
            **record,
            "source": {
                **source,
                "digest": digest,
                "reference": immutable.canonical,
            },
            "digest": digest,
            "media_type": media_type,
            "platforms": platforms,
            "resolution": resolution,
            "destination_tags": sorted(set(tags)),
            "referrers": {"required": [], "source_status": "not-enumerated"},
            "authenticity": {
                "status": "unsupported",
                "reason": "no source verification policy is declared for this inventory record",
            },
        }
        records.append(entry)
        by_id[entry["id"]] = entry
    lock = {
        "schema_version": SCHEMA_VERSION,
        "kind": "registry-image-lock",
        "generated_at": _timestamp(),
        "source_revision": inventory.get("source_revision", "unavailable"),
        "destination_registry": destination_registry,
        "images": sorted(records, key=lambda item: item["id"]),
        "mirror_exceptions": [],
        "unresolved_inputs": sorted(unresolved, key=lambda item: item["id"]),
    }
    validation_errors = validate_lock(lock, allow_incomplete=True)
    if validation_errors:
        raise RegistryError(
            "resolved lock candidate is invalid: " + "; ".join(validation_errors)
        )
    return lock, unresolved


_PROMOTION_TAG_RE = re.compile(r"0\.0\.(\d+)\Z")
_TRACKED_MUTABLE_TAGS = frozenset({"latest"})


def promotion_version(tag: str | None) -> int | None:
    match = _PROMOTION_TAG_RE.fullmatch(tag or "")
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def select_promotion_candidate(
    tags: Sequence[str], current_tag: str | None
) -> str | None:
    if current_tag in _TRACKED_MUTABLE_TAGS:
        return current_tag
    best: str | None = None
    best_version = -1
    current_version = promotion_version(current_tag)
    woodpecker = current_version is not None and 1_000_000 < current_version < 2_000_000
    for tag in tags:
        version = promotion_version(tag)
        if woodpecker and not (version is not None and 1_000_000 < version < 2_000_000):
            continue
        if version is not None and version > best_version:
            best_version = version
            best = tag
    return best


_SMOKE_LAYER_TYPES = frozenset(
    {
        "application/vnd.oci.image.layer.v1.tar",
        "application/vnd.oci.image.layer.v1.tar+gzip",
        "application/vnd.docker.image.rootfs.diff.tar.gzip",
    }
)
_SMOKE_MAX_IMAGE_BYTES = 2 * 1024**3
_SMOKE_DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
_SMOKE_MAX_LINKS = 40


class SmokeUnverifiable(RegistryError):
    """The image cannot be inspected here, which says nothing about its health."""


class _LayerView:
    """Lazily indexed layer stack answering what a path resolves to at runtime."""

    def __init__(
        self,
        client: Any,
        repository: str,
        layers: Sequence[Mapping[str, Any]],
    ) -> None:
        self._client = client
        self._repository = repository
        self._layers = list(reversed(layers))
        self._indexes: dict[
            int, tuple[dict[str, tarfile.TarInfo], set[str], set[str]]
        ] = {}

    def _index(
        self, position: int
    ) -> tuple[dict[str, tarfile.TarInfo], set[str], set[str]]:
        cached = self._indexes.get(position)
        if cached is not None:
            return cached
        layer = self._layers[position]
        raw = self._client.blob(
            self._repository, str(layer["digest"]), destination=True
        )
        entries: dict[str, tarfile.TarInfo] = {}
        whiteouts: set[str] = set()
        opaque: set[str] = set()
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as archive:
                for member in archive:
                    name = "/" + member.name.lstrip("./").rstrip("/")
                    directory, _, base = name.rpartition("/")
                    if base == ".wh..wh..opq":
                        opaque.add(directory or "/")
                    elif base.startswith(".wh."):
                        whiteouts.add(f"{directory}/{base[4:]}")
                    else:
                        entries[name] = member
        except (tarfile.TarError, EOFError, OSError) as error:
            raise RegistryError(
                f"layer {layer['digest']} is not a readable tar archive: {error}"
            ) from error
        self._indexes[position] = (entries, whiteouts, opaque)
        return self._indexes[position]

    def lookup(self, path: str) -> tarfile.TarInfo | None:
        parents = [
            "/".join(path.split("/")[:depth]) or "/"
            for depth in range(1, len(path.split("/")))
        ]
        for position in range(len(self._layers)):
            entries, whiteouts, opaque = self._index(position)
            if path in entries:
                return entries[path]
            if path in whiteouts or any(
                parent in whiteouts or parent in opaque for parent in parents
            ):
                return None
        return None

    def resolve(self, path: str) -> tuple[str, tarfile.TarInfo | None]:
        pending = [part for part in path.split("/") if part]
        resolved: list[str] = []
        links = 0
        while pending:
            part = pending.pop(0)
            if part == ".":
                continue
            if part == "..":
                if resolved:
                    resolved.pop()
                continue
            current = "/" + "/".join([*resolved, part])
            member = self.lookup(current)
            if member is None:
                if pending:
                    resolved.append(part)
                    continue
                return current, None
            if member.issym() or (member.islnk() and pending):
                links += 1
                if links > _SMOKE_MAX_LINKS:
                    raise RegistryError(f"too many symlinks resolving {path}")
                target = member.linkname
                if member.islnk() or target.startswith("/"):
                    resolved = []
                pending = [p for p in target.split("/") if p] + pending
                continue
            resolved.append(part)
            if not pending:
                return current, member
        return "/" + "/".join(resolved), self.lookup("/" + "/".join(resolved))


def _smoke_manifest(client: Any, repository: str, reference: str) -> dict[str, Any]:
    raw = client.raw_manifest(f"{repository}@{reference}", destination=True)
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RegistryError(
            f"{repository}@{reference} has invalid manifest JSON"
        ) from error
    if not isinstance(value, dict):
        raise RegistryError(f"{repository}@{reference} manifest is not an object")
    return value


def smoke_test_image(client: Any, repository: str, digest_value: str) -> str:
    """Prove the image's entrypoint binary exists and is executable.

    Reads the manifest, config and layers from the registry and walks the
    layer stack the way a container runtime would, following symlinks and
    whiteouts. This catches the failure that shipped a bookshelf release with a
    mode 0644 /app/dotnet/dotnet, which only surfaced as `permission denied`
    after the pod rolled out. Returns a short description of what was checked.
    Raises SmokeUnverifiable when the image cannot be inspected this way, and
    RegistryError when it is provably broken.
    """
    manifest = _smoke_manifest(client, repository, digest_value)
    if manifest.get("mediaType") in _INDEX_MEDIA_TYPES:
        children = [
            item
            for item in manifest.get("manifests", [])
            if isinstance(item, dict)
            and (item.get("platform") or {}).get("os") == "linux"
            and (item.get("platform") or {}).get("architecture") == "amd64"
        ]
        if not children:
            raise SmokeUnverifiable("no linux/amd64 manifest to inspect")
        manifest = _smoke_manifest(client, repository, str(children[0]["digest"]))
    config_descriptor = manifest.get("config")
    layers = manifest.get("layers")
    if not isinstance(config_descriptor, dict) or not isinstance(layers, list):
        raise SmokeUnverifiable("manifest has no config and layers")
    try:
        config = json.loads(
            client.blob(repository, str(config_descriptor["digest"]), destination=True)
        )["config"]
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise RegistryError(
            f"{repository}@{digest_value} has an unreadable config"
        ) from error
    argv = list(config.get("Entrypoint") or []) or list(config.get("Cmd") or [])
    if not argv or not isinstance(argv[0], str):
        raise SmokeUnverifiable("image declares no entrypoint or command")
    if any(layer.get("mediaType") not in _SMOKE_LAYER_TYPES for layer in layers):
        raise SmokeUnverifiable("image has layers this check cannot read")
    if sum(int(layer.get("size", 0)) for layer in layers) > _SMOKE_MAX_IMAGE_BYTES:
        raise SmokeUnverifiable("image is too large to inspect")

    program = argv[0]
    workdir = config.get("WorkingDir") or "/"
    if "/" not in program:
        env = dict(
            item.split("=", 1) for item in config.get("Env") or [] if "=" in item
        )
        candidates = [
            f"{directory}/{program}"
            for directory in env.get("PATH", _SMOKE_DEFAULT_PATH).split(":")
            if directory
        ]
    elif program.startswith("/"):
        candidates = [program]
    else:
        candidates = [f"{workdir.rstrip('/')}/{program}"]

    view = _LayerView(client, repository, layers)
    found: list[str] = []
    for candidate in candidates:
        resolved, member = view.resolve(candidate)
        if member is None or member.isdir():
            continue
        if not member.mode & 0o111:
            raise RegistryError(
                f"entrypoint {candidate} resolves to {resolved} with mode "
                f"{member.mode & 0o7777:04o}, which is not executable"
            )
        found.append(resolved)
        break
    if not found:
        raise RegistryError(f"entrypoint {program} was not found in the image")
    return f"entrypoint {found[0]} is executable"


def _migrate_record_source_to_local(
    client: OciClient, record: dict[str, Any], destination_registry: str
) -> bool:
    """Repoint a first-party record at the local registry after verification.

    The local registry is authoritative, so migration selects its newest release
    tag and preserves the previous digest until the normal promotion path
    verifies and applies the candidate. Returns False when the local registry
    has no usable release tag.
    """
    source = record["source"]
    if source.get("registry") == destination_registry:
        return False
    destination_repository_name = str(record["destination_repository"])
    local_repository = f"{destination_registry}/{destination_repository_name}"
    try:
        tags = client.list_tags(local_repository, destination=True)
    except RegistryError:
        return False
    candidate = select_promotion_candidate(tags, source.get("tag"))
    if candidate is None:
        return False
    record["source"] = {
        **source,
        "registry": destination_registry,
        "repository": destination_repository_name,
        "tag": candidate,
        "reference": f"{local_repository}:{candidate}@{source.get('digest')}",
    }
    return True


def promote_first_party_lock(
    client: OciClient,
    lock: dict[str, Any],
    *,
    only: set[str] | None = None,
    exclude: set[str] | None = None,
    smoke_test: bool = True,
) -> dict[str, Any]:
    """Promote first-party lock records to newest producer tags.

    Promotion is verification-only: the producer pipeline must already have
    published the candidate tag to the destination registry (only
    publisher-<project> holds a write grant there). Candidates the producer
    has not published are reported as skipped, never mirrored.

    A candidate whose entrypoint is missing or not executable is skipped
    rather than promoted, because the scheduled job otherwise applies whatever
    tag is newest and Flux rolls it out unseen. Images the check cannot read are
    promoted and listed under `unverified`.

    Records still pointing at an external producer registry migrate to the
    local registry once the pinned digest is verified there, so GHCR remains
    a backup instead of a promotion dependency.
    """
    destination_registry = lock.get("destination_registry")
    if not isinstance(destination_registry, str) or not destination_registry:
        raise RegistryError("lock has no destination registry")
    promoted: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    migrated: list[str] = []
    unverified: list[dict[str, str]] = []
    records: list[dict[str, Any]] = []
    for record in lock["images"]:
        if (
            record.get("kind") != "first-party"
            or (only is not None and record.get("destination_repository") not in only)
            or (exclude is not None and record.get("destination_repository") in exclude)
        ):
            records.append(record)
            continue
        destination_repository_name = str(record["destination_repository"])
        if _migrate_record_source_to_local(client, record, destination_registry):
            migrated.append(destination_repository_name)
        source = record["source"]
        source_repository = f"{source['registry']}/{source['repository']}"
        source_is_local = source["registry"] == destination_registry
        try:
            tags = client.list_tags(source_repository, destination=source_is_local)
        except RegistryError as error:
            skipped.append(
                {
                    "destination_repository": destination_repository_name,
                    "reason": f"tag listing failed: {error}",
                }
            )
            records.append(record)
            continue
        candidate = select_promotion_candidate(tags, source.get("tag"))
        if candidate is None:
            skipped.append(
                {
                    "destination_repository": destination_repository_name,
                    "reason": "no promotion tags found",
                }
            )
            records.append(record)
            continue
        candidate_reference = f"{source_repository}:{candidate}"
        new_digest, media_type, platforms = _inspect_digest(
            client, candidate_reference, destination=source_is_local
        )
        previous_digest = str(record["digest"])
        if candidate == source.get("tag") and new_digest == previous_digest:
            skipped.append(
                {
                    "destination_repository": destination_repository_name,
                    "reason": f"already at {candidate_reference}",
                }
            )
            records.append(record)
            continue
        destination_tagged = (
            f"{destination_registry}/{destination_repository_name}:{candidate}"
        )
        try:
            observed_destination, _, _ = _inspect_digest(
                client, destination_tagged, destination=True
            )
        except RegistryError:
            observed_destination = None
        if observed_destination is None:
            skipped.append(
                {
                    "destination_repository": destination_repository_name,
                    "reason": (
                        f"producer has not published {candidate_reference} "
                        f"to {destination_tagged}"
                    ),
                }
            )
            records.append(record)
            continue
        if observed_destination != new_digest:
            skipped.append(
                {
                    "destination_repository": destination_repository_name,
                    "reason": (
                        f"refusing to overwrite {destination_tagged}: "
                        f"expected {new_digest}, observed {observed_destination}"
                    ),
                }
            )
            records.append(record)
            continue
        if smoke_test:
            try:
                smoke_test_image(
                    client,
                    f"{destination_registry}/{destination_repository_name}",
                    new_digest,
                )
            except SmokeUnverifiable as error:
                unverified.append(
                    {
                        "destination_repository": destination_repository_name,
                        "reason": str(error),
                    }
                )
            except TransientRegistryError:
                raise
            except RegistryError as error:
                skipped.append(
                    {
                        "destination_repository": destination_repository_name,
                        "reason": (
                            f"smoke test failed for {destination_tagged}"
                            f"@{new_digest}: {error}"
                        ),
                    }
                )
                records.append(record)
                continue
        retention_class = str(record.get("retention_class", "deployed"))
        updated = dict(record)
        updated["source"] = {
            "registry": destination_registry,
            "repository": destination_repository_name,
            "tag": candidate,
            "digest": new_digest,
            "reference": f"{destination_tagged}@{new_digest}",
        }
        updated["digest"] = new_digest
        updated["media_type"] = media_type
        updated["platforms"] = platforms
        updated["destination_tags"] = sorted(
            {
                candidate,
                f"retention-{retention_class}-{new_digest.removeprefix('sha256:')[:16]}",
            }
        )
        updated["resolution"] = {"status": "source-registry-verified"}
        records.append(updated)
        promoted.append(
            {
                "destination_repository": destination_repository_name,
                "consumers": list(record.get("consumers", [])),
                "previous_tag": source.get("tag"),
                "tag": candidate,
                "previous_digest": previous_digest,
                "digest": new_digest,
            }
        )
    lock["images"] = sorted(records, key=lambda item: item["id"])
    errors = validate_lock(lock)
    if errors:
        raise RegistryError("promoted lock is invalid: " + "; ".join(errors))
    return {
        "promoted": promoted,
        "skipped": skipped,
        "migrated": migrated,
        "unverified": unverified,
    }


OBSERVED_MAX_AGE_SECONDS = 24 * 3600


def observed_snapshot_age(root: pathlib.Path, now: float) -> float | None:
    """Seconds since the committed live snapshot was captured, if known."""
    path = root / "registry/observed-images.json"
    if not path.exists():
        return None
    observed_at = read_json(path).get("observed_at")
    if not isinstance(observed_at, str):
        return None
    try:
        captured = dt.datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0.0, now - captured.timestamp())


def filter_transient_observed_errors(
    errors: Sequence[Mapping[str, str]], previous_digests: set[str]
) -> list[Mapping[str, str]]:
    """Drop live-observation errors that a just-landed promotion explains.

    The cluster keeps running the previous digest until Flux reconciles, so
    observed: consumers may legitimately pin a promoted record's previous
    digest. Anything else (file consumers, unknown digests) still fails.
    """
    remaining: list[Mapping[str, str]] = []
    for item in errors:
        _, _, digest = item["reference"].partition("@")
        if item["consumer"].startswith("observed:") and digest in previous_digests:
            continue
        remaining.append(item)
    return remaining


def rewrite_observed_digests(
    root: pathlib.Path,
    *,
    destination_registry: str,
    destination_repository: str,
    previous_digest: str,
    digest: str,
) -> int:
    """Advance explained live observations to a promoted digest.

    The cluster converges on rollout; without this the pre-rollout snapshot
    fails policy checks on the just-landed lock. Unknown digests are never
    touched, so genuine drift still fails the gate.
    """
    if previous_digest == digest:
        return 0
    path = root / "registry/observed-images.json"
    if not path.exists():
        return 0
    old = f"{destination_registry}/{destination_repository}@{previous_digest}"
    new = f"{destination_registry}/{destination_repository}@{digest}"
    text = path.read_text(encoding="utf-8")
    count = text.count(old)
    if count:
        path.write_text(text.replace(old, new), encoding="utf-8")
    return count


def rewrite_consumer_digests(
    root: pathlib.Path,
    consumers: Sequence[str],
    *,
    destination_registry: str,
    destination_repository: str,
    previous_digest: str,
    digest: str,
) -> list[str]:
    if previous_digest == digest:
        return []
    old = f"{destination_registry}/{destination_repository}@{previous_digest}"
    new = f"{destination_registry}/{destination_repository}@{digest}"
    updated: list[str] = []
    consumers = list(consumers)
    for image in discover_inventory(root)["images"]:
        if image["source"]["reference"] == old:
            consumers.extend(image["consumers"])
    handled: set[str] = set()
    for consumer in dict.fromkeys(consumers):
        if consumer.startswith("observed:"):
            continue
        relative, _, _ = consumer.partition(":")
        if relative in handled:
            continue
        path = root / relative
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise RegistryError(f"consumer {consumer} no longer pins {old}")
        path.write_text(text.replace(old, new), encoding="utf-8")
        handled.add(relative)
        updated.append(relative)
    return updated


def copy_plan(lock: Mapping[str, Any]) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    registry = lock["destination_registry"]
    for record in sorted(lock["images"], key=lambda item: item["id"]):
        source = record["source"]
        destination = f"{registry}/{record['destination_repository']}"
        steps.append(
            {
                "id": record["id"],
                "source": f"{source['registry']}/{source['repository']}@{record['digest']}",
                "destination": f"{destination}@{record['digest']}",
                "destination_tags": record["destination_tags"],
                "expected_digest": record["digest"],
                "media_type": record["media_type"],
                "platforms": record["platforms"],
                "required_referrers": record["referrers"]["required"],
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "registry-copy-plan",
        "generated_at": _timestamp(),
        "source_revision": lock.get("source_revision", "unavailable"),
        "destination_registry": registry,
        "steps": steps,
    }


def _inspect_digest(
    client: OciClient,
    reference: str,
    *,
    destination: bool,
    timeout: float | None = None,
) -> tuple[str, str, list[str]]:
    if isinstance(client, OciClient):
        raw = client.raw_manifest(reference, destination=destination, timeout=timeout)
    else:
        raw = client.raw_manifest(reference, destination=destination)
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    try:
        manifest = json.loads(raw)
    except json.JSONDecodeError as error:
        raise RegistryError(
            f"registry returned invalid manifest JSON for {reference}"
        ) from error
    media_type = manifest.get("mediaType")
    if not isinstance(media_type, str):
        raise RegistryError(f"manifest lacks mediaType for {reference}")
    return digest, media_type, _platforms(manifest)


def checked_tags(record: Mapping[str, Any]) -> list[str]:
    """Destination tags whose target matters.

    Zot fetches `upstream/**` on demand and keeps its untagged manifests, so a
    digest there needs no tag. Reading one would ask the upstream registry and
    move the local tag to whatever it serves now.
    """
    return [] if record["kind"] == "upstream" else list(record["destination_tags"])


def verify_record(
    client: OciClient,
    lock: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    timeout: float | None = None,
) -> dict[str, Any]:
    destination = f"{lock['destination_registry']}/{record['destination_repository']}@{record['digest']}"
    observed, media_type, platforms = _inspect_digest(
        client, destination, destination=True, timeout=timeout
    )
    errors: list[str] = []
    if observed != record["digest"]:
        errors.append(
            f"digest mismatch: expected {record['digest']}, observed {observed}"
        )
    if media_type != record["media_type"]:
        errors.append(
            f"media type mismatch: expected {record['media_type']}, observed {media_type}"
        )
    # Platforms are only derivable from an index. A single-arch manifest
    # carries no `manifests` list, so its observed platforms are always empty
    # while the lock may still record the platform it was built for.
    if media_type in _INDEX_MEDIA_TYPES and platforms != record["platforms"]:
        errors.append(
            f"platform mismatch: expected {record['platforms']}, observed {platforms}"
        )
    referrer_outcomes: list[dict[str, Any]] = []
    for descriptor in record["referrers"]["required"]:
        digest = descriptor.get("digest") if isinstance(descriptor, dict) else None
        if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
            errors.append("required referrer has an invalid digest")
            continue
        ref = f"{lock['destination_registry']}/{record['destination_repository']}@{digest}"
        try:
            observed_referrer, _, _ = _inspect_digest(
                client, ref, destination=True, timeout=timeout
            )
            matched = observed_referrer == digest
        except TransientRegistryError:
            # An unreachable registry says nothing about whether the referrer
            # is there, so it must not be recorded as a missing referrer.
            raise
        except RegistryError:
            observed_referrer = None
            matched = False
        referrer_outcomes.append(
            {
                "expected_digest": digest,
                "observed_digest": observed_referrer,
                "matched": matched,
            }
        )
        if not matched:
            errors.append(f"required referrer missing or mismatched: {digest}")

    tag_outcomes: list[dict[str, Any]] = []
    for tag in checked_tags(record):
        reference = (
            f"{lock['destination_registry']}/{record['destination_repository']}:{tag}"
        )
        try:
            observed_tag, _, _ = _inspect_digest(
                client, reference, destination=True, timeout=timeout
            )
        except TransientRegistryError:
            # Same reasoning as the referrer probe: a registry Cloudflare is
            # intercepting would otherwise be reported as a missing tag, which
            # is the exact false drift this check exists to catch.
            raise
        except RegistryError:
            observed_tag = None
        matched = observed_tag == record["digest"]
        tag_outcomes.append(
            {
                "tag": tag,
                "expected_digest": record["digest"],
                "observed_digest": observed_tag,
                "matched": matched,
            }
        )
        if not matched:
            # A retention tag pointing at the wrong manifest is how the ledfx
            # index became untagged and collectable, and the digest check above
            # cannot see it, so the tag target is compared directly.
            detail = "missing" if observed_tag is None else f"points at {observed_tag}"
            errors.append(
                f"destination tag {tag} {detail}, expected {record['digest']}"
            )

    return {
        "id": record["id"],
        "status": "verified" if not errors else "failed",
        "destination": destination,
        "expected_digest": record["digest"],
        "observed_digest": observed,
        "platforms": {"expected": record["platforms"], "observed": platforms},
        "referrers": referrer_outcomes,
        "tags": tag_outcomes,
        "errors": errors,
    }


def reconcile_retention(
    client: OciClient,
    lock: Mapping[str, Any],
    *,
    kind: str | None = None,
    image_timeout: float = 900,
    dry_run: bool = False,
    progress: Any = None,
) -> dict[str, Any]:
    """Ensure every first-party retention tag resolves to the locked digest.

    The lock declares the tags a deployed digest must stay reachable by.
    `apps/**` is writable only by the per-project publishers, so the importer
    never creates them. This creates the missing ones from the manifest
    already present in the destination, so no blob is re-uploaded. Upstream
    digests are kept by the registry's retention policy instead.

    It is deliberately additive. A tag that already matches is left alone, and
    a tag that exists but resolves to a different manifest is reported as a
    conflict and never overwritten: that is the ledfx failure, and clobbering
    it would destroy the only evidence of what the tag used to point at.
    """
    if progress is None:
        progress = _ignore_progress
    registry = lock["destination_registry"]
    outcomes: list[dict[str, Any]] = []
    errors: list[str] = []
    for record in sorted(lock["images"], key=lambda item: item["id"]):
        if kind is not None and record["kind"] != kind:
            continue
        tags = [tag for tag in checked_tags(record) if tag.startswith("retention-")]
        if not tags:
            continue
        base = f"{registry}/{record['destination_repository']}"
        for tag in tags:
            tagged = f"{base}:{tag}"
            started = time.monotonic()
            try:
                observed, _, _ = _inspect_digest(client, tagged, destination=True)
            except RegistryError:
                observed = None
            if observed == record["digest"]:
                status = "present"
            elif observed is None:
                status = "would-create" if dry_run else "created"
                if not dry_run:
                    remaining = max(1.0, image_timeout - (time.monotonic() - started))
                    try:
                        _copy_with_timeout(
                            client, f"{base}@{record['digest']}", tagged, remaining
                        )
                    except RegistryError as error:
                        status = "failed"
                        errors.append(f"{record['id']} {tag}: {error}")
                progress(f"{status} {record['id']} tag={tag}")
            else:
                status = "conflict"
                errors.append(
                    f"{record['id']} {tag} resolves to {observed}, expected "
                    f"{record['digest']}; left untouched"
                )
                progress(f"conflict {record['id']} tag={tag}")
            outcomes.append(
                {
                    "id": record["id"],
                    "kind": record["kind"],
                    "tag": tag,
                    "status": status,
                    "expected_digest": record["digest"],
                    "observed_digest": observed,
                }
            )
    counts: dict[str, int] = {}
    for outcome in outcomes:
        counts[outcome["status"]] = counts.get(outcome["status"], 0) + 1
    return operation_report(
        "reconcile-retention",
        lock,
        outcomes,
        status_override="failed" if errors else "ok",
        summary={"counts": counts, "errors": sorted(errors)},
    )


def _is_read_failure(outcome: Mapping[str, Any]) -> bool:
    """True when a record failed because its content could not be read.

    A digest or media-type mismatch means the manifest was read and found
    wrong, which is a verdict about the registry's contents. A record that only
    reports a failed inspection, or a tag that came back unreadable, carries no
    such verdict.
    """
    errors = outcome.get("errors") or []
    if not errors:
        return False
    decisive = ("digest mismatch", "media type mismatch", "platform mismatch")
    if any(any(marker in error for marker in decisive) for error in errors):
        return False
    return not any("points at" in error for error in errors)


def _demote_coordinated_read_failures(
    outcomes: list[dict[str, Any]], *, share: float = 0.2, minimum: int = 8
) -> None:
    """Downgrade a mass read failure to inconclusive rather than drift.

    Cloudflare Access does not always answer with a redirect; sometimes it
    returns an auth-shaped status, which is indistinguishable from zot rejecting
    the content. Probing cannot separate the two. The shape of the run can: real
    drift is isolated to particular images, whereas an edge answering for the
    registry fails a scattered set of independent repositories within seconds of
    each other, and each run so far picked a different subset.

    So when a large share of the run could not be read at all, the honest
    conclusion is that the run could not see the registry, not that the registry
    lost content.
    """
    total = len(outcomes)
    if total == 0:
        return
    unreadable = [
        item
        for item in outcomes
        if item.get("status") == "failed" and _is_read_failure(item)
    ]
    # Both a share and a floor. On a small lock a single failure is the whole
    # run, and one genuinely missing image must still be reported as drift.
    if len(unreadable) < minimum or len(unreadable) / total < share:
        return
    reason = (
        f"{len(unreadable)} of {total} images could not be read at all in this run, "
        "which is the signature of an intercepted or unreachable registry rather "
        "than content loss; rerun before treating it as drift"
    )
    for item in unreadable:
        item["status"] = "indeterminate"
        item["errors"] = [reason]


def verify_lock(
    client: OciClient, lock: Mapping[str, Any], *, kind: str | None = None
) -> dict[str, Any]:
    outcomes: list[dict[str, Any]] = []
    for record in sorted(lock["images"], key=lambda item: item["id"]):
        if kind is not None and record["kind"] != kind:
            continue
        try:
            outcome = verify_record(client, lock, record)
        except TransientRegistryError as error:
            outcome = {
                "id": record["id"],
                "status": "indeterminate",
                "destination": f"{lock['destination_registry']}/{record['destination_repository']}@{record['digest']}",
                "expected_digest": record["digest"],
                "observed_digest": None,
                "platforms": {"expected": record["platforms"], "observed": []},
                "referrers": [],
                "tags": [],
                "errors": [str(error)],
            }
        except RegistryError as error:
            outcome = {
                "id": record["id"],
                "status": "failed",
                "destination": f"{lock['destination_registry']}/{record['destination_repository']}@{record['digest']}",
                "expected_digest": record["digest"],
                "observed_digest": None,
                "platforms": {"expected": record["platforms"], "observed": []},
                "referrers": [],
                "tags": [],
                "errors": [str(error)],
            }
        outcomes.append(outcome)
    _demote_coordinated_read_failures(outcomes)
    return operation_report("verify", lock, outcomes)


def _copy_with_timeout(
    client: OciClient, source: str, destination: str, timeout: float
) -> None:
    if isinstance(client, OciClient):
        client.copy(source, destination, timeout=timeout)
    else:
        client.copy(source, destination)


def _copy_one(
    client: OciClient,
    lock: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    image_timeout: float,
    progress: Any,
) -> dict[str, Any]:
    started = time.monotonic()
    destination_base = (
        f"{lock['destination_registry']}/{record['destination_repository']}"
    )
    source = f"{record['source']['registry']}/{record['source']['repository']}@{record['digest']}"
    status = "reused"
    errors: list[str] = []
    observed_digest: str | None = None

    def remaining() -> float:
        value = image_timeout - (time.monotonic() - started)
        if value <= 0:
            raise RegistryError(f"image copy timed out after {image_timeout:g} seconds")
        return value

    def fetch(digest: str, tag: str) -> bool:
        """Have the registry serve a digest; copy it only when it cannot.

        Reading a missing digest makes zot fetch it. The copy covers a source
        zot does not mirror or cannot read anonymously.
        """
        try:
            _inspect_digest(
                client,
                f"{destination_base}@{digest}",
                destination=True,
                timeout=remaining(),
            )
            return False
        except RegistryError:
            _copy_with_timeout(
                client,
                f"{record['source']['registry']}/{record['source']['repository']}@{digest}",
                f"{destination_base}:{tag}",
                remaining(),
            )
            return True

    try:
        progress(f"started {record['id']}")
        if record["kind"] == "upstream":
            short = record["digest"].removeprefix("sha256:")[:16]
            if fetch(record["digest"], f"retention-deployed-{short}"):
                status = "copied"
                progress(f"copied {record['id']}")
        for tag in checked_tags(record):
            tagged_destination = f"{destination_base}:{tag}"
            try:
                observed, _, _ = _inspect_digest(
                    client,
                    tagged_destination,
                    destination=True,
                    timeout=remaining(),
                )
            except RegistryError:
                _copy_with_timeout(client, source, tagged_destination, remaining())
                status = "copied"
                progress(f"copied {record['id']} tag={tag}")
            else:
                if observed != record["digest"]:
                    observed_digest = observed
                    raise RegistryError(
                        f"refusing to overwrite conflicting destination tag "
                        f"{record['destination_repository']}:{tag}: expected "
                        f"{record['digest']}, observed {observed}"
                    )
        for descriptor in record["referrers"]["required"]:
            digest = descriptor["digest"]
            referrer_tag = f"referrer-{digest.removeprefix('sha256:')[:16]}"
            if fetch(digest, referrer_tag):
                status = "copied"
                progress(f"copied {record['id']} referrer={digest}")
        verification = verify_record(client, lock, record, timeout=remaining())
        if verification["status"] != "verified":
            errors.extend(verification["errors"])
    except (RegistryError, KeyError, TypeError) as error:
        errors.append(str(error))
    outcome = {
        "id": record["id"],
        "status": "failed" if errors else status,
        "source": source,
        "destination": f"{destination_base}@{record['digest']}",
        "expected_digest": record["digest"],
        "observed_digest": (
            observed_digest
            if observed_digest is not None
            else (record["digest"] if not errors else None)
        ),
        "platforms": {
            "expected": record["platforms"],
            "observed": record["platforms"] if not errors else [],
        },
        "referrers": [],
        "errors": errors,
    }
    progress(f"{'failed' if errors else 'finished'} {record['id']}")
    return outcome


def _ignore_progress(message: str) -> None:
    del message


def copy_lock(
    client: OciClient,
    lock: Mapping[str, Any],
    *,
    kind: str | None = None,
    concurrency: int = 3,
    image_timeout: float = 900,
    progress: Any = None,
    prioritize: Mapping[str, set[str]] | None = None,
) -> dict[str, Any]:
    if not 1 <= concurrency <= 8:
        raise RegistryError("copy concurrency must be between 1 and 8")
    if image_timeout <= 0:
        raise RegistryError("image timeout must be positive")
    if progress is None:
        progress = _ignore_progress

    preferred = prioritize or {}
    records = [
        record
        for record in sorted(
            lock["images"],
            key=lambda item: (
                item["digest"] not in preferred.get(item["destination_repository"], ()),
                item["id"],
            ),
        )
        if kind is None or record["kind"] == kind
    ]
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = {
            executor.submit(
                _copy_one,
                client,
                lock,
                record,
                image_timeout=image_timeout,
                progress=progress,
            ): record
            for record in records
        }
        outcomes = [future.result() for future in as_completed(futures)]
    outcomes.sort(key=lambda item: item["id"])
    return operation_report("copy", lock, outcomes)


def operation_report(
    command: str,
    lock: Mapping[str, Any],
    outcomes: list[dict[str, Any]],
    *,
    status_override: str | None = None,
    summary: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    failures = sum(item["status"] == "failed" for item in outcomes)
    indeterminate = sum(item["status"] == "indeterminate" for item in outcomes)
    base = {
        "total": len(outcomes),
        "failed": failures,
        "indeterminate": indeterminate,
    }
    if summary:
        base.update(summary)
    if status_override is None:
        if failures:
            status = "failed"
        elif indeterminate:
            status = "indeterminate"
        else:
            status = "ok"
    else:
        status = status_override
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "registry-operation-report",
        "command": command,
        "generated_at": _timestamp(),
        "source_revision": lock.get("source_revision", "unavailable"),
        "status": status,
        "summary": base,
        "images": outcomes,
    }


def check_consumers(root: pathlib.Path, lock: Mapping[str, Any]) -> dict[str, Any]:
    inventory = discover_inventory(root)
    allowed = {
        (registry, repository, digest)
        for record in lock["images"]
        for registry, repository in (
            (record["source"]["registry"], record["source"]["repository"]),
            (lock["destination_registry"], record["destination_repository"]),
        )
        for digest in (record["digest"],)
    }
    exceptions = lock.get("mirror_exceptions", [])
    errors: list[dict[str, str]] = []
    drift: list[dict[str, str]] = []
    for image in inventory["images"]:
        reference = image["source"]["reference"]
        parsed = ImageReference.parse(reference)
        if (
            parsed.digest is not None
            and (parsed.registry, parsed.repository, parsed.digest) in allowed
        ):
            continue
        for consumer in image["consumers"]:
            if _matches_exception(reference, consumer, exceptions):
                continue
            entry = {
                "consumer": consumer,
                "reference": reference,
                "error": "consumer is not an exact locked local digest and has no tested mirror exception",
            }
            if consumer.startswith("observed:"):
                drift.append(entry)
            else:
                errors.append(entry)
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "registry-policy-report",
        "generated_at": _timestamp(),
        "source_revision": inventory["source_revision"],
        "status": "ok" if not errors else "failed",
        "checked_consumers": sum(
            len(item["consumers"]) for item in inventory["images"]
        ),
        "errors": sorted(
            errors, key=lambda item: (item["consumer"], item["reference"])
        ),
        "drift": sorted(drift, key=lambda item: (item["consumer"], item["reference"])),
        "discovery_gaps": inventory["unresolved_inputs"],
    }


def _matches_exception(reference: str, consumer: str, exceptions: Any) -> bool:
    if not isinstance(exceptions, list):
        return False
    for exception in exceptions:
        if not isinstance(exception, dict):
            continue
        if (
            exception.get("source_reference") == reference
            and isinstance(exception.get("consumer"), str)
            and fnmatch.fnmatchcase(consumer, exception["consumer"])
            and exception.get("tested") is True
            and isinstance(exception.get("evidence"), str)
            and exception["evidence"]
            and isinstance(exception.get("reason"), str)
            and exception["reason"]
        ):
            return True
    return False


def render_node_config(lock: Mapping[str, Any], username: str, password: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._@+-]{1,128}", username):
        raise RegistryError("registry username contains unsupported characters")
    if not password or "\x00" in password or "\n" in password or "\r" in password:
        raise RegistryError("registry password file must contain one nonempty line")
    destination_registry = str(lock["destination_registry"])
    mappings: dict[str, dict[str, str]] = {}
    for record in lock["images"]:
        source = record["source"]
        registry = source["registry"]
        repository = source["repository"]
        destination = record["destination_repository"]
        if registry == destination_registry and repository == destination:
            continue
        previous = mappings.setdefault(registry, {}).setdefault(repository, destination)
        if previous != destination:
            raise RegistryError(
                f"source repository {registry}/{repository} has conflicting rewrite destinations"
            )

    # The destination registry is listed as a mirror in its own right, not only
    # when something upstream rewrites onto it, so containerd and Spegel resolve
    # it through the same block. It gets no rewrite section of its own.
    mirrored_registries = sorted(set(mappings.keys()) | {destination_registry})
    lines = ["mirrors:"]
    for registry in mirrored_registries:
        lines.extend(
            [
                f"  {json.dumps(registry)}:",
                "    endpoint:",
                f"      - {json.dumps('https://' + destination_registry)}",
            ]
        )
        if mappings.get(registry):
            lines.append("    rewrite:")
            for repository, destination in sorted(mappings[registry].items()):
                pattern = "^" + re.escape(repository) + "$"
                lines.append(f"      {json.dumps(pattern)}: {json.dumps(destination)}")
    lines.extend(
        [
            "configs:",
            f"  {json.dumps(destination_registry)}:",
            "    auth:",
            f"      username: {json.dumps(username)}",
            f"      password: {json.dumps(password)}",
            "    tls:",
            "      insecure_skip_verify: false",
            "",
        ]
    )
    return "\n".join(lines)


def render_access_control(lock: Mapping[str, Any]) -> dict[str, Any]:
    read = ["read"]
    write = ["read", "create", "update"]
    administer = ["read", "create", "update", "delete"]
    repositories: dict[str, Any] = {
        "**": {"defaultPolicy": []},
        "apps/**": {
            "policies": [
                {"users": ["node"], "actions": read},
            ],
            "defaultPolicy": [],
        },
        "upstream/**": {
            "policies": [
                {"users": ["node"], "actions": read},
                {"users": ["importer"], "actions": write},
            ],
            "defaultPolicy": [],
        },
    }
    for record in sorted(
        lock["images"], key=lambda item: item["destination_repository"]
    ):
        repository = record["destination_repository"]
        if record["kind"] == "upstream" and repository in PROJECTCTL_PULL_REPOSITORIES:
            repositories[repository] = {
                "policies": [
                    {"users": ["node", "projectctl-pull"], "actions": read},
                    {"users": ["importer"], "actions": write},
                ],
                "defaultPolicy": [],
            }
        if record["kind"] != "first-party":
            continue
        project = repository.removeprefix("apps/")
        publishers = [f"publisher-{project}"]
        local_publisher = (record.get("producer") or {}).get("local_publisher")
        if local_publisher:
            if local_publisher != f"forgejo-{project}":
                raise RegistryError(
                    "Local publisher identity does not match its application"
                )
            publishers.append(local_publisher)
        repositories[repository] = {
            "policies": [
                {"users": ["node"], "actions": read},
                {"users": publishers, "actions": write},
            ],
            "defaultPolicy": [],
        }
    # First-party repositories whose first image is published by a protected
    # operation rather than by hand: the grant must exist before any lock
    # record does. Each gets the same scoped publisher a record would grant.
    for repository in RESERVED_FIRST_PARTY:
        repositories.setdefault(
            repository,
            {
                "policies": [
                    {"users": ["node"], "actions": read},
                    {
                        "users": [f"publisher-{repository.removeprefix('apps/')}"],
                        "actions": write,
                    },
                ],
                "defaultPolicy": [],
            },
        )
    return {
        "repositories": repositories,
        "adminPolicy": {"users": ["maintenance"], "actions": administer},
    }


def parse_htpasswd(content: str) -> dict[str, str]:
    """Map user to hash from an htpasswd file, ignoring blanks and comments."""
    entries: dict[str, str] = {}
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        user, separator, value = stripped.partition(":")
        if not separator or not user:
            continue
        entries[user] = value
    return entries


def _auth_file_user(auth: str) -> str:
    decoded = base64.b64decode(auth).decode()
    user, separator, _ = decoded.partition(":")
    if not separator:
        raise RegistryError("registry auth entry is not base64 of user:password")
    return user


def _verify_htpasswd(path: pathlib.Path, user: str, password: str) -> bool:
    """Ask `htpasswd` whether the password matches, keeping it off argv.

    Exit 0 matches, 3 is a mismatch and 6 an unknown user; anything else means
    the file or the hash is not usable and the caller reports it rather than
    treating it as a pass.
    """
    result = subprocess.run(
        ["htpasswd", "-v", "-i", str(path), user],
        input=password + "\n",
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return True
    if result.returncode in (3, 6):
        return False
    raise RegistryError(
        f"htpasswd could not verify {user}: {result.stderr.strip() or result.returncode}"
    )


def _verify_one(
    errors: list[dict[str, str]],
    checked: list[dict[str, str]],
    orphans: list[dict[str, str]],
    path: pathlib.Path,
    entries: Mapping[str, str],
    variable: str,
    name: str,
    registry: str,
    user: str,
    password: str,
    expected_users: set[str] | None,
) -> None:
    """Record one auth entry's outcome against the htpasswd."""
    field = {"variable": variable, "registry": registry, "user": user}
    if user not in entries:
        # A variable naming an account the lock never grants a role to is
        # leftover from a retired identity, which is cleanup rather than an
        # outage. One the policy does grant a role to would break whichever job
        # needs it, so that stays fatal.
        if expected_users is not None and user not in expected_users:
            orphans.append(
                {
                    **field,
                    "reason": (
                        f"{name} auth file names {user}, which the access-control "
                        f"policy never grants a role to; delete the variable"
                    ),
                }
            )
            return
        errors.append(
            {
                **field,
                "error": f"{name} auth file has no htpasswd entry for {user}",
            }
        )
        return
    if not _HASH_RE.match(entries[user]):
        errors.append(
            {
                **field,
                "error": (
                    f"htpasswd entry for {user} is not a usable hash; repair it "
                    f"before trusting the comparison"
                ),
            }
        )
        return
    try:
        matches = _verify_htpasswd(path, user, password)
    except RegistryError as error:
        errors.append({**field, "error": str(error)})
        return
    if not matches:
        errors.append(
            {
                **field,
                "error": (
                    f"{name} auth file password does not match the htpasswd entry "
                    f"for {user}; the two are rotated together or not at all"
                ),
            }
        )
        return
    checked.append(field)


def access_control_users(lock: Mapping[str, Any]) -> set[str]:
    """Every account the rendered policy grants a role to."""
    policy = render_access_control(lock)
    users: set[str] = set(policy.get("adminPolicy", {}).get("users", []))
    for repository in policy.get("repositories", {}).values():
        for rule in repository.get("policies", []):
            users.update(rule.get("users", []))
    return users


def check_auth_consistency(
    htpasswd_content: str,
    auth_files: Mapping[str, str],
    expected_users: set[str] | None = None,
) -> dict[str, Any]:
    """Verify each registry auth file's password still matches the htpasswd.

    zot authenticates against the htpasswd, but CI authenticates with the
    separate `REGISTRY_*_AUTH_FILE` variables that a password rotation has to
    update in lockstep. When they drift the only symptom is a job failing with
    a bare 401, which is indistinguishable from a network fault, so verify the
    pairs offline instead.

    Auth files whose user has no htpasswd entry are errors. The reverse, an
    htpasswd user with no auth file, is not: some accounts are only ever used
    by hand.
    """
    entries = parse_htpasswd(htpasswd_content)
    errors: list[dict[str, str]] = []
    checked: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    orphans: list[dict[str, str]] = []
    with tempfile.TemporaryDirectory() as directory:
        path = pathlib.Path(directory) / "htpasswd"
        path.write_text(htpasswd_content, encoding="utf-8")
        path.chmod(0o600)
        for variable in sorted(auth_files):
            name = variable.removeprefix("REGISTRY_").removesuffix("_AUTH_FILE").lower()
            try:
                payload = json.loads(auth_files[variable])
                auths = payload["auths"]
                if not isinstance(auths, dict) or not auths:
                    raise RegistryError("auth file has no auths entries")
            except (
                KeyError,
                TypeError,
                ValueError,
                RegistryError,
                json.JSONDecodeError,
            ) as error:
                errors.append(
                    {"variable": variable, "error": f"unreadable auth file: {error}"}
                )
                continue
            for registry, config in sorted(auths.items()):
                # The htpasswd authenticates zot, so only destination-registry
                # entries can be compared against it. A source auth file's
                # upstream credentials are somebody else's accounts and are
                # deliberately not here to be checked.
                if registry != DEFAULT_REGISTRY:
                    skipped.append(
                        {
                            "variable": variable,
                            "registry": registry,
                            "reason": "not the destination registry",
                        }
                    )
                    continue
                try:
                    user = _auth_file_user(config["auth"])
                    password = (
                        base64.b64decode(config["auth"]).decode().partition(":")[2]
                    )
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    RegistryError,
                    binascii.Error,
                ) as error:
                    errors.append(
                        {
                            "variable": variable,
                            "registry": registry,
                            "error": f"unreadable auth entry: {error}",
                        }
                    )
                    continue
                _verify_one(
                    errors,
                    checked,
                    orphans,
                    path,
                    entries,
                    variable,
                    name,
                    registry,
                    user,
                    password,
                    expected_users,
                )
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "registry-auth-consistency-report",
        "generated_at": _timestamp(),
        "status": "ok" if not errors else "failed",
        "checked_accounts": checked,
        "skipped_entries": sorted(
            skipped, key=lambda item: (item["variable"], item["registry"])
        ),
        "orphaned_accounts": orphans,
        "htpasswd_users": sorted(entries),
        "errors": errors,
    }


_SEMVER_RE = re.compile(
    r"^(?P<prefix>v)?(?P<major>\d+)(?:\.(?P<minor>\d+))?(?:\.(?P<patch>\d+))?(?:-(?P<suffix>[\w\.\-]+))?$",
    re.ASCII,
)
_PRERELEASE_KEYWORD_RE = re.compile(
    r"^(?:alpha|beta|rc|preview|dev|pre|ea|snapshot)", re.IGNORECASE
)
_REVISION_RE = re.compile(
    r"(?:^|-)(build|security|sec|patch|r)-?(\d+)(?:$|-)", re.IGNORECASE
)


def _compare_prerelease_identifiers(id1: str, id2: str) -> int:
    """Compare two dot-separated pre-release identifiers according to SemVer 2.0 spec item 11."""
    if id1 == id2:
        return 0
    is_num1 = id1.isdigit()
    is_num2 = id2.isdigit()
    if is_num1 and is_num2:
        v1, v2 = int(id1), int(id2)
        return -1 if v1 < v2 else 1
    if is_num1:
        # Numeric identifiers always have lower precedence than non-numeric identifiers
        return -1
    if is_num2:
        return 1
    # Both are non-numeric: compared lexical in ASCII sort order
    return -1 if id1 < id2 else 1


def _compare_prereleases(p1: str, p2: str) -> int:
    """Compare two pre-release strings according to SemVer 2.0 (spec item 11)."""
    parts1 = p1.split(".")
    parts2 = p2.split(".")
    for sub1, sub2 in zip(parts1, parts2):
        cmp = _compare_prerelease_identifiers(sub1, sub2)
        if cmp != 0:
            return cmp
    if len(parts1) != len(parts2):
        return -1 if len(parts1) < len(parts2) else 1
    return 0


@dataclasses.dataclass(frozen=True)
class SemVer:
    major: int
    minor: int = 0
    patch: int = 0
    prefix: str = ""
    flavor: str | None = None
    revision_type: str | None = None
    revision_value: int | None = None
    prerelease: str | None = None
    raw: str = ""

    @property
    def version_tuple(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    def is_compatible_flavor(self, other: SemVer) -> bool:
        return (self.flavor or "").lower() == (
            other.flavor or ""
        ).lower() and self.revision_type == other.revision_type

    def __lt__(self, other: SemVer) -> bool:
        if self.version_tuple != other.version_tuple:
            return self.version_tuple < other.version_tuple
        if self.prerelease is not None and other.prerelease is None:
            return True
        if self.prerelease is None and other.prerelease is not None:
            return False
        if self.prerelease is not None and other.prerelease is not None:
            cmp = _compare_prereleases(self.prerelease, other.prerelease)
            if cmp != 0:
                return cmp < 0
        if self.revision_value is not None and other.revision_value is not None:
            return self.revision_value < other.revision_value
        return False

    def __le__(self, other: SemVer) -> bool:
        return self < other or self == other

    def __gt__(self, other: SemVer) -> bool:
        return other < self

    def __ge__(self, other: SemVer) -> bool:
        return other <= self

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return (
            self.version_tuple == other.version_tuple
            and self.prerelease == other.prerelease
            and (self.flavor or "").lower() == (other.flavor or "").lower()
            and self.revision_type == other.revision_type
            and self.revision_value == other.revision_value
        )


def parse_semver(tag: str | None) -> SemVer | None:
    if not tag:
        return None
    match = _SEMVER_RE.fullmatch(tag.strip())
    if not match:
        return None
    prefix = match.group("prefix") or ""
    major = int(match.group("major"))
    minor = int(match.group("minor")) if match.group("minor") is not None else 0
    patch = int(match.group("patch")) if match.group("patch") is not None else 0
    raw_suffix = match.group("suffix")
    flavor: str | None = None
    revision_type: str | None = None
    revision_value: int | None = None
    prerelease: str | None = None

    if raw_suffix:
        s = raw_suffix
        m_rev = _REVISION_RE.search(s)
        if m_rev:
            rt = m_rev.group(1).lower()
            if rt == "sec":
                rt = "security"
            revision_type = rt
            revision_value = int(m_rev.group(2))
            s = _REVISION_RE.sub("", s).strip("-")

        parts = [p for p in s.split("-") if p]
        pre_parts = [p for p in parts if _PRERELEASE_KEYWORD_RE.match(p)]
        flavor_parts = [p for p in parts if not _PRERELEASE_KEYWORD_RE.match(p)]
        prerelease = "-".join(pre_parts) or None
        flavor = "-".join(flavor_parts) or None

    return SemVer(
        major=major,
        minor=minor,
        patch=patch,
        prefix=prefix,
        flavor=flavor,
        revision_type=revision_type,
        revision_value=revision_value,
        prerelease=prerelease,
        raw=tag.strip(),
    )


def find_upstream_update_candidates(
    tags: Sequence[str],
    current_tag: str,
    constraint: str = "minor",
) -> dict[str, Any]:
    if constraint not in {"patch", "minor", "major", "all"}:
        raise RegistryError(f"unsupported update constraint: {constraint!r}")

    parsed_current = parse_semver(current_tag)
    if parsed_current is None:
        return {
            "current_tag": current_tag,
            "parseable": False,
            "reason": "unsupported tag format or mutable tag",
            "flavor": None,
            "latest_patch": None,
            "latest_minor": None,
            "latest_major": None,
            "selected_candidate": None,
        }

    parsed_tags: list[SemVer] = []
    for tag in tags:
        v = parse_semver(tag)
        if v is None:
            continue
        if not v.is_compatible_flavor(parsed_current):
            continue
        if v.prefix != parsed_current.prefix:
            continue
        if parsed_current.prerelease is None and v.prerelease is not None:
            continue
        parsed_tags.append(v)

    patch_updates = [
        v
        for v in parsed_tags
        if v.major == parsed_current.major
        and v.minor == parsed_current.minor
        and v > parsed_current
    ]
    minor_updates = [
        v
        for v in parsed_tags
        if v.major == parsed_current.major and v.minor > parsed_current.minor
    ]
    major_updates = [v for v in parsed_tags if v.major > parsed_current.major]

    best_patch = max(patch_updates).raw if patch_updates else None
    best_minor = max(minor_updates).raw if minor_updates else None
    best_major = max(major_updates).raw if major_updates else None

    selected: str | None = None
    if constraint == "patch":
        selected = best_patch
    elif constraint == "minor":
        selected = best_minor or best_patch
    elif constraint == "major":
        selected = best_major or best_minor or best_patch
    elif constraint == "all":
        selected = best_major or best_minor or best_patch

    return {
        "current_tag": current_tag,
        "parseable": True,
        "flavor": parsed_current.flavor,
        "latest_patch": best_patch,
        "latest_minor": best_minor,
        "latest_major": best_major,
        "selected_candidate": selected,
    }


def discover_upstream_updates(
    client: OciClient,
    lock: Mapping[str, Any],
    *,
    constraint: str = "minor",
    only: set[str] | None = None,
) -> dict[str, Any]:
    if constraint not in {"patch", "minor", "major", "all"}:
        raise RegistryError(f"unsupported update constraint: {constraint!r}")

    destination_registry = lock.get("destination_registry", DEFAULT_REGISTRY)
    entries: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for record in lock.get("images", []):
        if record.get("kind") != "upstream":
            continue
        dest_repo = str(record.get("destination_repository", ""))
        if only is not None and dest_repo not in only:
            continue

        source = record.get("source", {})
        source_registry = source.get("registry")
        source_repository = source.get("repository")
        current_tag = source.get("tag")

        if not source_registry or not source_repository or not current_tag:
            entries.append(
                {
                    "destination_repository": dest_repo,
                    "current_tag": current_tag,
                    "current_digest": record.get("digest"),
                    "error": "missing source registry, repository, or tag in lock record",
                    "update_available": False,
                    "automerge_permitted": False,
                    "requires_manual_review": True,
                }
            )
            continue

        source_full_repo = f"{source_registry}/{source_repository}"
        source_is_local = source_registry == destination_registry

        try:
            tags = client.list_tags(source_full_repo, destination=source_is_local)
        except RegistryError as error:
            errors.append(
                {
                    "destination_repository": dest_repo,
                    "source_repository": source_full_repo,
                    "error": f"tag listing failed: {error}",
                }
            )
            continue

        candidates = find_upstream_update_candidates(
            tags, current_tag, constraint=constraint
        )
        update_available = candidates.get("selected_candidate") is not None

        entries.append(
            {
                "destination_repository": dest_repo,
                "source_repository": source_full_repo,
                "current_tag": current_tag,
                "current_digest": record.get("digest"),
                "flavor": candidates.get("flavor"),
                "parseable": candidates.get("parseable", False),
                "latest_patch": candidates.get("latest_patch"),
                "latest_minor": candidates.get("latest_minor"),
                "latest_major": candidates.get("latest_major"),
                "selected_candidate": candidates.get("selected_candidate"),
                "update_available": update_available,
                "automerge_permitted": False,
                "requires_manual_review": True,
            }
        )

    updates = [e for e in entries if e.get("update_available")]
    up_to_date = [
        e for e in entries if not e.get("update_available") and e.get("parseable")
    ]
    unparseable = [e for e in entries if not e.get("parseable")]

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "registry-upstream-discovery-report",
        "generated_at": _timestamp(),
        "status": "ok" if not errors else "partial",
        "constraint": constraint,
        "automerge_policy": "manual-review-required",
        "policy_note": (
            "Container image updates must be verified and mirrored to "
            f"{destination_registry} before GitOps consumption. "
            "Automerge is strictly prohibited."
        ),
        "summary": {
            "total_upstream_images": len(entries),
            "updates_available": len(updates),
            "up_to_date": len(up_to_date),
            "unparseable_or_mutable": len(unparseable),
            "errors": len(errors),
        },
        "updates": updates,
        "all_images": entries,
        "errors": errors,
    }


def _normalize_cve_entry(item: Any) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(item, dict):
        return None, f"invalid CVE entry: expected object, got {type(item).__name__}"
    cve_id = item.get("id") or item.get("VulnerabilityID") or item.get("cve")
    if not cve_id or not isinstance(cve_id, str) or not cve_id.strip():
        return None, "invalid CVE entry: missing or empty vulnerability ID"
    severity = str(item.get("severity") or item.get("Severity") or "UNKNOWN").upper()
    package = str(item.get("package") or item.get("PkgName") or item.get("name") or "")
    installed = str(
        item.get("installed_version")
        or item.get("InstalledVersion")
        or item.get("version")
        or ""
    )
    fixed = str(
        item.get("fixed_version") or item.get("FixedVersion") or item.get("fixed") or ""
    )
    title = str(item.get("title") or item.get("Title") or item.get("description") or "")
    return {
        "id": cve_id.strip(),
        "severity": severity,
        "package": package,
        "installed_version": installed,
        "fixed_version": fixed,
        "title": title,
    }, None


def _normalize_cve_list(raw_vulnerabilities: Sequence[Any]) -> list[dict[str, Any]]:
    cves: list[dict[str, Any]] = []
    for item in raw_vulnerabilities:
        entry, err = _normalize_cve_entry(item)
        if entry is not None:
            cves.append(entry)
    return sorted(cves, key=lambda c: (c["severity"], c["id"], c["package"]))


def _extract_trivy_metadata(item: Mapping[str, Any]) -> tuple[str | None, str | None]:
    repo: str | None = None
    digest: str | None = None
    metadata = item.get("Metadata")
    repo_digests = metadata.get("RepoDigests", []) if isinstance(metadata, dict) else []
    if isinstance(repo_digests, list) and repo_digests:
        first = str(repo_digests[0])
        if "@" in first:
            r_part, _, d_part = first.partition("@")
            digest = d_part.strip()
            repo = r_part.strip()
    if not digest and item.get("ArtifactName"):
        art = str(item["ArtifactName"])
        if "@" in art:
            r_part, _, d_part = art.partition("@")
            digest = d_part.strip()
            repo = r_part.strip()
    if not digest and item.get("digest"):
        digest = str(item["digest"])
    if not repo and item.get("destination_repository"):
        repo = str(item["destination_repository"])
    if repo and "/" in repo:
        parts = repo.split("/")
        if "." in parts[0] or ":" in parts[0] or parts[0] == "localhost":
            repo = "/".join(parts[1:])
    return repo, digest


def _normalize_scan_item(item: Any, fallback_key: str | None = None) -> dict[str, Any]:
    if item is None:
        return {
            "status": "indeterminate",
            "scanner_status": "missing",
            "scanner_error": "no scan results provided",
            "cves": [],
            "digest": None,
            "repository": fallback_key,
        }
    if not isinstance(item, dict):
        return {
            "status": "indeterminate",
            "scanner_status": "error",
            "scanner_error": (
                f"invalid scan payload: expected object, got {type(item).__name__}"
            ),
            "cves": [],
            "digest": None,
            "repository": fallback_key,
        }

    trivy_repo, trivy_digest = _extract_trivy_metadata(item)
    repo = trivy_repo or (
        str(item.get("destination_repository"))
        if item.get("destination_repository")
        else fallback_key
    )
    digest = trivy_digest or (
        str(item.get("digest"))
        if item.get("digest")
        else (
            fallback_key
            if fallback_key and fallback_key.startswith("sha256:")
            else None
        )
    )

    # Validate explicit scanner failure or non-ok statuses
    scanner_status_field = item.get("scanner_status")
    if scanner_status_field is not None and scanner_status_field != "ok":
        return {
            "status": "indeterminate",
            "scanner_status": (
                "indeterminate" if scanner_status_field == "indeterminate" else "error"
            ),
            "scanner_error": str(
                item.get("scanner_error")
                or item.get("error")
                or f"scanner_status={scanner_status_field}"
            ),
            "cves": [],
            "digest": digest,
            "repository": repo,
        }

    status_field = item.get("status")
    if status_field is not None and status_field not in ("ok", "clean", "vulnerable"):
        return {
            "status": "indeterminate",
            "scanner_status": (
                "indeterminate" if status_field == "indeterminate" else "error"
            ),
            "scanner_error": str(
                item.get("error")
                or item.get("scanner_error")
                or f"unrecognized or failed status {status_field!r}"
            ),
            "cves": [],
            "digest": digest,
            "repository": repo,
        }

    error_field = item.get("error") or item.get("scanner_error")
    if error_field:
        return {
            "status": "indeterminate",
            "scanner_status": "error",
            "scanner_error": str(error_field),
            "cves": [],
            "digest": digest,
            "repository": repo,
        }

    if "Results" in item:
        results = item.get("Results")
        if not isinstance(results, list):
            return {
                "status": "indeterminate",
                "scanner_status": "error",
                "scanner_error": "malformed Trivy Results: expected list",
                "cves": [],
                "digest": digest,
                "repository": repo,
            }
        trivy_vulns: list[dict[str, Any]] = []
        for res in results:
            if not isinstance(res, dict):
                return {
                    "status": "indeterminate",
                    "scanner_status": "error",
                    "scanner_error": "malformed Trivy target: expected dict",
                    "cves": [],
                    "digest": digest,
                    "repository": repo,
                }
            target_name = res.get("Target")
            if not isinstance(target_name, str) or not target_name.strip():
                return {
                    "status": "indeterminate",
                    "scanner_status": "error",
                    "scanner_error": "malformed Trivy target: missing or empty Target string",
                    "cves": [],
                    "digest": digest,
                    "repository": repo,
                }
            if "Vulnerabilities" in res:
                vulns = res["Vulnerabilities"]
                if not isinstance(vulns, list):
                    return {
                        "status": "indeterminate",
                        "scanner_status": "error",
                        "scanner_error": "malformed Vulnerabilities in Trivy target: expected list",
                        "cves": [],
                        "digest": digest,
                        "repository": repo,
                    }
                for v in vulns:
                    entry, err = _normalize_cve_entry(v)
                    if err is not None:
                        return {
                            "status": "indeterminate",
                            "scanner_status": "error",
                            "scanner_error": f"malformed vulnerability entry in Trivy target: {err}",
                            "cves": [],
                            "digest": digest,
                            "repository": repo,
                        }
                    assert entry is not None
                    trivy_vulns.append(entry)
        cves = sorted(trivy_vulns, key=lambda c: (c["severity"], c["id"], c["package"]))
        return {
            "status": "vulnerable" if cves else "clean",
            "scanner_status": "ok",
            "scanner_error": None,
            "cves": cves,
            "digest": digest,
            "repository": repo,
        }

    if "cves" in item or "vulnerabilities" in item:
        raw_list = item.get("cves") if "cves" in item else item.get("vulnerabilities")
        if not isinstance(raw_list, list):
            return {
                "status": "indeterminate",
                "scanner_status": "error",
                "scanner_error": "malformed cves list: expected list",
                "cves": [],
                "digest": digest,
                "repository": repo,
            }
        norm_cves: list[dict[str, Any]] = []
        for c in raw_list:
            entry, err = _normalize_cve_entry(c)
            if err is not None:
                return {
                    "status": "indeterminate",
                    "scanner_status": "error",
                    "scanner_error": f"malformed CVE entry in findings: {err}",
                    "cves": [],
                    "digest": digest,
                    "repository": repo,
                }
            assert entry is not None
            norm_cves.append(entry)
        cves = sorted(norm_cves, key=lambda c: (c["severity"], c["id"], c["package"]))
        return {
            "status": "vulnerable" if cves else "clean",
            "scanner_status": "ok",
            "scanner_error": None,
            "cves": cves,
            "digest": digest,
            "repository": repo,
        }

    return {
        "status": "indeterminate",
        "scanner_status": "error",
        "scanner_error": (
            "invalid or malformed scan payload: missing findings envelope"
        ),
        "cves": [],
        "digest": digest,
        "repository": repo,
    }


def scan_images(
    lock: Mapping[str, Any],
    scan_one: Callable[[str, str, str], Mapping[str, Any]],
    *,
    registry: str = DEFAULT_REGISTRY,
    only: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Scan every locked image and build an `audit_cves` scans document.

    `scan_one` receives the destination repository, locked digest, and
    digest-pinned reference, and returns the raw scanner report for that
    image. Per-image failures are recorded as error items (which
    `audit_cves` reports as indeterminate) so one broken image never
    aborts the remaining scans.
    """
    images: list[dict[str, Any]] = []
    scanned = 0
    errors = 0
    for record in lock.get("images", []):
        dest_repo = str(record.get("destination_repository", ""))
        digest_val = str(record.get("digest", ""))
        if only is not None and dest_repo not in only:
            continue
        ref = f"{registry}/{dest_repo}@{digest_val}"
        if not dest_repo or not _DIGEST_RE.match(digest_val):
            errors += 1
            images.append(
                {
                    "destination_repository": dest_repo,
                    "digest": digest_val or None,
                    "scanner_status": "error",
                    "scanner_error": f"invalid locked image, cannot scan {ref}",
                }
            )
            continue
        try:
            images.append(dict(scan_one(dest_repo, digest_val, ref)))
            scanned += 1
        except Exception as error:
            errors += 1
            images.append(
                {
                    "destination_repository": dest_repo,
                    "digest": digest_val,
                    "scanner_status": "error",
                    "scanner_error": str(error),
                }
            )
    return {
        "schema_version": SCHEMA_VERSION,
        "command": "scan",
        "status": "ok",
        "scanned": scanned,
        "errors": errors,
        "images": images,
    }


def audit_cves(
    lock: Mapping[str, Any],
    scan_results: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    previous_report: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Decoupled CVE auditor and delta reporter.

    Differentiates scanner infrastructure errors (timeouts, network, DB sync)
    as 'indeterminate' from clean zero-CVE scans ('clean') and actual
    vulnerabilities ('vulnerable').
    Binds scan evidence strictly to locked image digests.
    Tracks CVE deltas (new, resolved, unchanged) between successive audits,
    preserving baseline findings during outages rather than falsely resolving them.
    """
    items: list[dict[str, Any]] = []
    if isinstance(scan_results, dict):
        if "images" in scan_results and isinstance(scan_results["images"], list):
            items = [_normalize_scan_item(it) for it in scan_results["images"]]
        elif "Results" in scan_results and isinstance(scan_results["Results"], list):
            items = [_normalize_scan_item(scan_results)]
        else:
            for k, v in scan_results.items():
                items.append(_normalize_scan_item(v, fallback_key=k))
    elif isinstance(scan_results, list):
        items = [_normalize_scan_item(it) for it in scan_results]

    scans_by_digest: dict[str, dict[str, Any]] = {}
    scans_by_repo_and_digest: dict[tuple[str, str], dict[str, Any]] = {}
    scans_by_repo_unbound: dict[str, list[dict[str, Any]]] = {}
    mismatched_digests_by_repo: dict[str, list[str]] = {}

    for item in items:
        dig = item.get("digest")
        rep = item.get("repository")
        if dig:
            scans_by_digest[dig] = item
            if rep:
                scans_by_repo_and_digest[(rep, dig)] = item
                mismatched_digests_by_repo.setdefault(rep, []).append(dig)
        elif rep:
            scans_by_repo_unbound.setdefault(rep, []).append(item)

    prev_by_digest: dict[str, Any] = {}
    prev_by_repo: dict[str, Any] = {}
    if isinstance(previous_report, dict) and "images" in previous_report:
        for prev_img in previous_report["images"]:
            if isinstance(prev_img, dict):
                p_dest = prev_img.get("destination_repository")
                p_digest = prev_img.get("digest")
                if p_digest:
                    prev_by_digest[p_digest] = prev_img
                if p_dest:
                    prev_by_repo[p_dest] = prev_img

    evaluated_images: list[dict[str, Any]] = []
    count_clean = 0
    count_vulnerable = 0
    count_indeterminate = 0
    all_new_cves: list[dict[str, Any]] = []
    all_resolved_cves: list[dict[str, Any]] = []

    for record in lock.get("images", []):
        dest_repo = str(record.get("destination_repository", ""))
        digest_val = str(record.get("digest", ""))

        scan: dict[str, Any] | None = None
        if digest_val and digest_val in scans_by_digest:
            scan = scans_by_digest[digest_val]
        elif (dest_repo, digest_val) in scans_by_repo_and_digest:
            scan = scans_by_repo_and_digest[(dest_repo, digest_val)]
        elif (
            dest_repo in mismatched_digests_by_repo
            and digest_val not in mismatched_digests_by_repo[dest_repo]
        ):
            scan = {
                "status": "indeterminate",
                "scanner_status": "missing",
                "scanner_error": (
                    f"scan digest mismatch: required {digest_val}, "
                    f"observed {mismatched_digests_by_repo[dest_repo]}"
                ),
                "cves": [],
            }
        elif dest_repo in scans_by_repo_unbound:
            unbound_scan = scans_by_repo_unbound[dest_repo][0]
            if not digest_val:
                scan = unbound_scan
            elif (
                unbound_scan.get("scanner_status") == "error"
                or unbound_scan.get("status") in ("error", "failed", "indeterminate")
                or unbound_scan.get("scanner_error")
            ):
                scan = unbound_scan
            else:
                scan = {
                    "status": "indeterminate",
                    "scanner_status": "missing",
                    "scanner_error": "scan missing verified digest association",
                    "cves": [],
                }

        if scan is None:
            scan = {
                "status": "indeterminate",
                "scanner_status": "missing",
                "scanner_error": "no scan results provided",
                "cves": [],
            }

        status = scan["status"]
        scanner_status = scan["scanner_status"]
        scanner_error = scan.get("scanner_error")
        cves = scan.get("cves", [])

        prev_entry = prev_by_digest.get(digest_val)
        if prev_entry is None and not digest_val:
            prev_entry = prev_by_repo.get(dest_repo)

        prev_baseline: dict[str, Any] | None = None
        if prev_entry is not None:
            last_succ = prev_entry.get("last_successful")
            if (
                isinstance(last_succ, dict)
                and (not digest_val or last_succ.get("digest") == digest_val)
                and last_succ.get("status") in ("clean", "vulnerable")
                and isinstance(last_succ.get("cves"), list)
            ):
                prev_baseline = last_succ
            elif (
                prev_entry.get("status") in ("clean", "vulnerable")
                and prev_entry.get("scanner_status") == "ok"
                and (not digest_val or prev_entry.get("digest") == digest_val)
                and isinstance(prev_entry.get("cves"), list)
            ):
                prev_baseline = {
                    "digest": digest_val,
                    "status": prev_entry["status"],
                    "cves": prev_entry["cves"],
                }

        curr_successful = status in ("clean", "vulnerable") and scanner_status == "ok"

        if not curr_successful:
            count_indeterminate += 1
            last_known = (
                prev_baseline.get("cves", [])
                if prev_baseline is not None
                else (
                    prev_entry.get("cves", [])
                    if prev_entry
                    and (not digest_val or prev_entry.get("digest") == digest_val)
                    else []
                )
            )
            delta = {
                "status": "unknown",
                "new_cves": [],
                "resolved_cves": [],
                "unchanged_cves": [],
            }
            cves = last_known
            current_last_successful = prev_baseline
        else:
            if cves:
                count_vulnerable += 1
            else:
                count_clean += 1

            if prev_baseline is None:
                delta = {
                    "status": "initial_baseline",
                    "new_cves": cves,
                    "resolved_cves": [],
                    "unchanged_cves": [],
                }
                all_new_cves.extend(cves)
            else:
                prev_map = {
                    c["id"]: c
                    for c in prev_baseline.get("cves", [])
                    if isinstance(c, dict) and "id" in c
                }
                curr_map = {c["id"]: c for c in cves if "id" in c}
                new_ids = sorted(set(curr_map) - set(prev_map))
                resolved_ids = sorted(set(prev_map) - set(curr_map))
                unchanged_ids = sorted(set(curr_map) & set(prev_map))
                delta = {
                    "status": "computed",
                    "new_cves": [curr_map[cid] for cid in new_ids],
                    "resolved_cves": [prev_map[cid] for cid in resolved_ids],
                    "unchanged_cves": [curr_map[cid] for cid in unchanged_ids],
                }
                all_new_cves.extend(delta["new_cves"])
                all_resolved_cves.extend(delta["resolved_cves"])

            current_last_successful = {
                "digest": digest_val,
                "status": status,
                "cves": cves,
            }

        evaluated_images.append(
            {
                "destination_repository": dest_repo,
                "digest": digest_val,
                "kind": record.get("kind"),
                "status": status,
                "scanner_status": scanner_status,
                "scanner_error": scanner_error,
                "cves": cves,
                "delta": delta,
                "last_successful": current_last_successful,
            }
        )

    if count_indeterminate > 0:
        overall_status = "indeterminate"
    elif count_vulnerable > 0:
        overall_status = "vulnerable"
    else:
        overall_status = "clean"

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "registry-cve-report",
        "generated_at": _timestamp(),
        "status": overall_status,
        "summary": {
            "total_images": len(evaluated_images),
            "clean_images": count_clean,
            "vulnerable_images": count_vulnerable,
            "indeterminate_images": count_indeterminate,
            "total_cves": sum(len(img["cves"]) for img in evaluated_images),
            "new_cves_count": len(all_new_cves),
            "resolved_cves_count": len(all_resolved_cves),
        },
        "images": sorted(
            evaluated_images, key=lambda img: img["destination_repository"]
        ),
        "delta": {
            "new_cves": all_new_cves,
            "resolved_cves": all_resolved_cves,
        },
    }
