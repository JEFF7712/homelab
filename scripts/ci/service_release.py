"""Protected image releases for first-party services built from this repo.

The coordinator runs in a protected CI operation, archives the validated
service source, and ships itself to the builder over SSH. The builder pulls
the digest-pinned base with the registry reader, builds, optionally tests
inside the image, pushes with the service's scoped publisher, and verifies
the published runtime contract. The coordinator then prints a promotion
patch that `just ship` turns into the Flux PR. This file must stay
self-contained: the builder executes it without the repository.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REGISTRY = "registry.rupan.dev"
MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json, "
    "application/vnd.docker.distribution.manifest.v2+json"
)


@dataclass(frozen=True)
class Release:
    name: str
    service: str
    repository: str
    identity: str
    record: str
    consumers: tuple[str, ...]
    # The Woodpecker file secret holding the publisher's OCI auth file. None
    # means the builder holds it in HOST_CREDENTIALS, installed by the
    # registry-provision-publishers operation, so a new service needs no
    # operator-created secret.
    auth_variable: str | None
    # Expected runtime contract; None skips that field for vendor bases.
    entrypoint: tuple[str, ...] | None = None
    user: str | None = None
    # Hashed requirements downloaded into wheelhouse/ inside the base image.
    requirements: str | None = None
    # Wheel supply fetched by the coordinator before archiving.
    wheel_fetch: str | None = None
    tests: tuple[str, ...] = ()
    # A vendor base that installs packages at build time needs the network.
    build_network: bool = False
    # A service template (image __IMAGE__) the first publish renders into the
    # first consumer, listing it in that directory's kustomization and
    # inserting the lock record. Later publishes move the digest as usual.
    bootstrap: str | None = None


RELEASES = {
    release.name: release
    for release in (
        Release(
            name="spotify-matrix",
            service="services/led-matrix",
            repository="apps/spotify-matrix",
            identity="publisher-spotify-matrix",
            record="first-party-apps-spotify-matrix",
            consumers=("gitops/led-matrix/deployment.yaml",),
            auth_variable="REGISTRY_MATRIX_PUBLISHER_AUTH_FILE",
            entrypoint=("python", "/app/ha_matrix_streamer.py"),
            user="1000:1000",
            requirements="requirements.txt",
            tests=(
                "test_ha_source.py",
                "test_arcade_polish.py",
                "test_streaming.py",
                "test_spotify_limits.py",
            ),
        ),
        Release(
            name="bus-display",
            service="services/bus-display",
            repository="apps/bus-display",
            identity="publisher-bus-display",
            record="first-party-apps-bus-display-244cb03cb790",
            consumers=("gitops/websites/bus-display/deployment.yaml",),
            auth_variable="REGISTRY_BUS_DISPLAY_PUBLISHER_AUTH_FILE",
            entrypoint=("python3", "/app/bus_service.py"),
            user="1000:1000",
            wheel_fetch="services/bus-display/scripts/fetch-wheels.sh",
        ),
        Release(
            name="lidarr-extended",
            service="services/lidarr-extended",
            repository="apps/lidarr-extended",
            identity="publisher-lidarr-extended",
            record="first-party-apps-lidarr-extended-c59cbeca30f2",
            consumers=("gitops/media/arr.yaml",),
            auth_variable="REGISTRY_LIDARR_EXTENDED_PUBLISHER_AUTH_FILE",
            build_network=True,
        ),
        # CUDA wheels and model weights come from outside PyPI, so the build
        # fetches them by hash with network (see its Dockerfile).
        Release(
            name="song-timeline",
            service="services/song-timeline",
            repository="apps/song-timeline",
            identity="publisher-song-timeline",
            record="first-party-apps-song-timeline",
            consumers=("gitops/media/song-timeline.yaml",),
            auth_variable=None,
            entrypoint=("python", "/app/server.py"),
            user="1000:1000",
            tests=("test_timeline.py", "test_jobs.py"),
            build_network=True,
            bootstrap="services/song-timeline/deploy/song-timeline.yaml",
        ),
    )
}
IMAGE_PLACEHOLDER = "__IMAGE__"
HOST_CREDENTIALS = Path("/persist/service-release-ci/publishers")
OWNER = "JEFF7712/homelab"


def publisher_auth(release: Release, auth: dict[str, Any]) -> str:
    try:
        if set(auth["auths"]) != {REGISTRY}:
            raise ValueError
        token = auth["auths"][REGISTRY]["auth"]
        user, password = base64.b64decode(token, validate=True).decode().split(":", 1)
        if (
            user != release.identity
            or not password
            or any(c in password for c in "\r\n")
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(
            f"Supply the protected {release.identity} OCI auth file; global Docker login is not used"
        ) from error
    return token


def host_credential(release: Release) -> Path:
    return HOST_CREDENTIALS / f"{release.name}.json"


def release_auth(release: Release, request: dict[str, Any]) -> dict[str, Any]:
    """The publisher auth file: from the request, or held by the builder."""
    if release.auth_variable is not None:
        return request["publisher_auth"]
    path = host_credential(release)
    if not path.is_file():
        raise ValueError(
            f"{release.identity} is not provisioned on the builder; run "
            "`just ship --resume <main> --deploy registry-provision-publishers`"
        )
    return json.loads(path.read_text())


def registry_get(token: str, path: str) -> bytes:
    request = urllib.request.Request(
        f"https://{REGISTRY}/v2/{path}",
        headers={"Authorization": "Basic " + token, "Accept": MANIFEST_TYPES},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        raise RuntimeError(
            f"Registry read failed with HTTP {error.code}; check the protected publisher credential and repository policy"
        ) from None


def preflight(release: Release, auth: dict[str, Any]) -> str:
    token = publisher_auth(release, auth)
    registry_get(token, "")
    return token


def check_request(request: dict[str, Any]) -> Release:
    release = RELEASES.get(request.get("release", ""))
    if release is None:
        raise ValueError("Unknown service release")
    if not re.fullmatch(r"[0-9a-f]{40}", request.get("sha", "")):
        raise ValueError("Service release requires an exact source SHA")
    for name in ("number", "parent"):
        if type(request.get(name)) is not int or request[name] <= 0:
            raise ValueError("Service release requires positive pipeline identities")
    if release.auth_variable is not None:
        publisher_auth(release, request.get("publisher_auth", {}))
    elif "publisher_auth" in request:
        raise ValueError(f"{release.name} uses the builder-held publisher credential")
    password = request.get("registry_read_password", "")
    if not password or any(c in password for c in "\r\n"):
        raise ValueError("Service release requires the separate registry reader")
    return release


def verify_publication(
    release: Release, token: str, tag: str, image_id: str, sha: str
) -> dict[str, Any]:
    repository = release.repository
    raw = registry_get(token, f"{repository}/manifests/{tag}")
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    manifest = json.loads(raw)
    if "config" not in manifest:
        raise ValueError("Published reference is an index, not a single image")
    config_digest = manifest["config"]["digest"]
    # Docker's classic store identifies an image by its config digest; the
    # containerd image store (homelab-04) by its manifest digest.
    if image_id not in {config_digest, digest}:
        raise ValueError("Published image differs from the tested local image")
    config_raw = registry_get(token, f"{repository}/blobs/{config_digest}")
    if "sha256:" + hashlib.sha256(config_raw).hexdigest() != config_digest:
        raise ValueError("Published image configuration checksum differs")
    config = json.loads(config_raw)
    runtime = config["config"]
    if (
        runtime["Labels"]["org.opencontainers.image.revision"] != sha
        or (release.user is not None and runtime.get("User") != release.user)
        or (
            release.entrypoint is not None
            and runtime.get("Entrypoint") != list(release.entrypoint)
        )
        or config["architecture"] != "amd64"
        or config["os"] != "linux"
    ):
        raise ValueError(f"Published {release.name} runtime contract differs")
    # Verify the immutable reference too, rather than relying on a mutable tag.
    if registry_get(token, f"{repository}/manifests/{digest}") != raw:
        raise ValueError(f"Published {release.name} digest lookup differs")
    return {
        "source_revision": sha,
        "repository": repository,
        "tag": tag,
        "digest": digest,
        "config_digest": config_digest,
        "media_type": manifest["mediaType"],
        "image": f"{REGISTRY}/{repository}@{digest}",
    }


def unpack_source(release: Release, encoded: str, destination: Path) -> None:
    with tarfile.open(
        fileobj=io.BytesIO(base64.b64decode(encoded, validate=True))
    ) as archive:
        for member in archive.getmembers():
            name = Path(member.name)
            if (
                name.is_absolute()
                or ".." in name.parts
                or not (member.isfile() or member.isdir())
                or not (
                    name.as_posix() in {"services", release.service}
                    or name.is_relative_to(release.service)
                )
            ):
                raise ValueError("Service source archive contains an unexpected path")
        archive.extractall(destination, filter="data")


def retain_publication(release: Release, token: str, receipt: dict[str, Any]) -> str:
    repository = release.repository
    digest = receipt["digest"]
    raw = registry_get(token, f"{repository}/manifests/{digest}")
    if "sha256:" + hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Retention input checksum differs")
    tag = "retention-candidate-" + digest.removeprefix("sha256:")[:16]
    request = urllib.request.Request(
        f"https://{REGISTRY}/v2/{repository}/manifests/{tag}",
        data=raw,
        method="PUT",
        headers={
            "Authorization": "Basic " + token,
            "Content-Type": receipt["media_type"],
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        if response.status != 201:
            raise ValueError("Retention tag creation failed")
    if registry_get(token, f"{repository}/manifests/{tag}") != raw:
        raise ValueError("Retention tag checksum differs")
    return tag


def require_new_tag(release: Release, token: str, tag: str) -> None:
    request = urllib.request.Request(
        f"https://{REGISTRY}/v2/{release.repository}/manifests/{tag}",
        method="HEAD",
        headers={"Authorization": "Basic " + token, "Accept": MANIFEST_TYPES},
    )
    try:
        with urllib.request.urlopen(request, timeout=30):
            pass
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return
        raise RuntimeError(f"Tag preflight failed with HTTP {error.code}") from None
    raise ValueError(
        "Pipeline tag already exists; inspect the prior receipt before retrying"
    )


# Lines of the release log a failure carries back to the CI log, since the
# log itself is readable only by the builder account.
FAILURE_TAIL = 40


def log_tail(log: Path, lines: int = FAILURE_TAIL) -> str:
    with log.open("rb") as handle:
        handle.seek(max(0, log.stat().st_size - 65536))
        text = handle.read().decode(errors="replace")
    return "\n".join(text.splitlines()[-lines:])


def execute(command: list[str], log: Path, **kwargs: Any) -> None:
    with log.open("ab") as output:
        result = subprocess.run(
            command, stdout=output, stderr=subprocess.STDOUT, **kwargs
        )
    if result.returncode:
        # Commands authenticate through --config files, so their output
        # carries no credentials.
        raise RuntimeError(
            f"Service release failed; last lines of {log}:\n" + log_tail(log)
        )


def pinned_base(dockerfile: str) -> str | None:
    match = re.search(
        r"(registry\.rupan\.dev/upstream/\S+@sha256:[0-9a-f]{64})", dockerfile
    )
    return match[1] if match else None


def worker(request: dict[str, Any]) -> dict[str, Any]:
    release = check_request(request)
    credential = release_auth(release, request)
    token = preflight(release, credential)
    root = Path("/persist/service-release-ci")
    root.mkdir(mode=0o700, exist_ok=True)
    work = Path(
        tempfile.mkdtemp(prefix=f"{release.name}-{request['number']}-", dir=root)
    )
    log = work / "release.log"
    source = work / "source"
    unpack_source(release, request["source_archive"], source)
    service = source / release.service
    base = pinned_base((service / "Dockerfile").read_text())
    if base is None and not release.build_network:
        raise ValueError(f"{release.name} Dockerfile must pin its local base by digest")
    tag = f"ci-{request['number']}-{request['sha'][:12]}"
    require_new_tag(release, token, tag)
    image = f"{REGISTRY}/{release.repository}:{tag}"
    with tempfile.TemporaryDirectory(prefix="credentials-", dir=work) as temporary:
        protected = Path(temporary)
        for name, auth in (
            ("publisher", credential),
            (
                "reader",
                {
                    "auths": {
                        REGISTRY: {
                            "auth": base64.b64encode(
                                ("node:" + request["registry_read_password"]).encode()
                            ).decode()
                        }
                    }
                },
            ),
        ):
            directory = protected / name
            directory.mkdir(mode=0o700)
            path = directory / "config.json"
            path.write_text(json.dumps(auth))
            path.chmod(0o600)
        reader = ["docker", "--config", str(protected / "reader")]
        writer = ["docker", "--config", str(protected / "publisher")]
        if base is not None:
            execute([*reader, "pull", base], log)
        if release.requirements is not None:
            if base is None:
                raise ValueError("Wheel downloads require a pinned local base")
            wheels = service / "wheelhouse"
            wheels.mkdir()
            execute(
                [
                    *reader,
                    "run",
                    "--rm",
                    "--cap-drop=ALL",
                    "--user",
                    f"{os.getuid()}:{os.getgid()}",
                    "-e",
                    "HOME=/tmp",
                    "-v",
                    f"{service / release.requirements}:/requirements.txt:ro",
                    "-v",
                    f"{wheels}:/wheels",
                    base,
                    "python",
                    "-m",
                    "pip",
                    "download",
                    "--require-hashes",
                    "--only-binary=:all:",
                    "--dest",
                    "/wheels",
                    "-r",
                    "/requirements.txt",
                ],
                log,
            )
        execute(
            [
                *reader,
                "buildx",
                "build",
                "--load",
                "--provenance=false",
                "--network=" + ("default" if release.build_network else "none"),
                "--platform=linux/amd64",
                "--label",
                "org.opencontainers.image.revision=" + request["sha"],
                "--tag",
                image,
                str(service),
            ],
            log,
        )
        if release.tests:
            tests = work / "tests"
            tests.mkdir(mode=0o755)
            for name in release.tests:
                (tests / name).write_bytes((service / name).read_bytes())
            execute(
                [
                    *reader,
                    "run",
                    "--rm",
                    "--network=none",
                    "--read-only",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--tmpfs",
                    "/tmp:rw,size=64m",
                    "-v",
                    f"{tests}:/tests:ro",
                    "-e",
                    "PYTHONPATH=/app",
                    "--entrypoint",
                    "python",
                    image,
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    "/tests",
                    "-v",
                ],
                log,
            )
        image_id = subprocess.check_output(
            [*reader, "image", "inspect", "--format", "{{.Id}}", image], text=True
        ).strip()
        execute([*writer, "push", image], log)
        receipt = verify_publication(release, token, tag, image_id, request["sha"])
        receipt["retention_tag"] = retain_publication(release, token, receipt)
    receipt.update(
        release=release.name,
        pipeline=request["number"],
        parent_validation=request["parent"],
    )
    (work / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def promotion_patch(release: Release, root: Path, receipt: dict[str, Any]) -> str:
    digest = receipt["digest"]
    tag = receipt["tag"]
    retention_tag = "retention-candidate-" + digest.removeprefix("sha256:")[:16]
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest) or not re.fullmatch(
        r"ci-[1-9][0-9]*-[0-9a-f]{12}", tag
    ):
        raise ValueError("Invalid publication receipt")
    if receipt["repository"] != release.repository:
        raise ValueError("Publication receipt names another repository")
    if receipt.get("retention_tag") != retention_tag:
        raise ValueError("Publication receipt lacks the verified retention tag")
    lock = json.loads((root / "registry/images.lock.json").read_text())
    if release.bootstrap is not None and not any(
        r["id"] == release.record for r in lock["images"]
    ):
        return bootstrap_patch(release, root, receipt)
    patch = []
    for name in (
        *release.consumers,
        "registry/images.lock.json",
    ):
        old = (root / name).read_text()
        if name.endswith(".yaml"):
            new, count = re.subn(
                rf"{re.escape(REGISTRY + '/' + release.repository)}@sha256:[0-9a-f]{{64}}",
                f"{REGISTRY}/{release.repository}@{digest}",
                old,
            )
            if count != 1:
                raise ValueError(
                    f"Expected exactly one pinned {release.repository} image in {name}"
                )
        else:
            document = json.loads(old)
            records = [r for r in document["images"] if r["id"] == release.record]
            if len(records) != 1:
                raise ValueError(f"Expected exactly one {release.record} record")
            record = records[0]
            record.update(
                digest=digest,
                destination_tags=[tag, retention_tag],
                retention_class="candidate",
            )
            record["producer"]["pipeline_status"] = "verified-ci-build-published"
            record["source"].update(
                tag=tag,
                digest=digest,
                reference=f"{REGISTRY}/{release.repository}:{tag}@{digest}",
            )
            if "media_type" in record:
                record["media_type"] = receipt["media_type"]
            new = json.dumps(document, indent=2) + "\n"
        patch.extend(
            difflib.unified_diff(
                old.splitlines(True),
                new.splitlines(True),
                fromfile="a/" + name,
                tofile="b/" + name,
            )
        )
    return "".join(patch)


def _diff(name: str, old: str, new: str) -> list[str]:
    return list(
        difflib.unified_diff(
            old.splitlines(True),
            new.splitlines(True),
            fromfile="a/" + name if old else "/dev/null",
            tofile="b/" + name,
        )
    )


def _listed(kustomization: str, resource: str) -> str:
    """kustomization with resource appended to its top-level resources."""
    lines = kustomization.splitlines(True)
    start = lines.index("resources:\n")
    end = start + 1
    while end < len(lines) and lines[end].startswith("  - "):
        end += 1
    if f"  - {resource}\n" in lines[start:end]:
        raise ValueError(f"{resource} is already listed")
    return "".join([*lines[:end], f"  - {resource}\n", *lines[end:]])


def bootstrap_patch(release: Release, root: Path, receipt: dict[str, Any]) -> str:
    """First publish: render the consumer from its template, list it in its
    kustomization, and insert the first-party lock record."""
    assert release.bootstrap is not None
    digest = receipt["digest"]
    image = f"{REGISTRY}/{release.repository}@{digest}"
    consumer = release.consumers[0]
    if (root / consumer).exists():
        raise ValueError(f"{consumer} exists but has no {release.record} record")
    template = (root / release.bootstrap).read_text()
    if template.count(IMAGE_PLACEHOLDER) != 1:
        raise ValueError(f"{release.bootstrap} needs exactly one {IMAGE_PLACEHOLDER}")
    rendered = template.replace(IMAGE_PLACEHOLDER, image)
    line = next(
        number
        for number, text in enumerate(rendered.splitlines(), start=1)
        if image in text
    )
    kustomization = Path(consumer).parent / "kustomization.yaml"
    old_kustomization = (root / kustomization).read_text()
    name = "registry/images.lock.json"
    old_lock = (root / name).read_text()
    document = json.loads(old_lock)
    document["images"].append(
        {
            "authenticity": {
                "reason": "no source verification policy is declared for this inventory record",
                "status": "unsupported",
            },
            "consumers": [f"{consumer}:{line}"],
            "destination_repository": release.repository,
            "destination_tags": [receipt["tag"], receipt["retention_tag"]],
            "digest": digest,
            "id": release.record,
            "kind": "first-party",
            "media_type": receipt["media_type"],
            "platforms": ["linux/amd64"],
            "producer": {
                "location": f"{release.service}/Dockerfile",
                "owner": OWNER,
                "pipeline_status": "verified-ci-build-published",
            },
            "referrers": {"required": [], "source_status": "not-enumerated"},
            "resolution": {"status": "source-registry-verified"},
            "retention_class": "candidate",
            "source": {
                "digest": digest,
                "reference": f"{REGISTRY}/{release.repository}:{receipt['tag']}@{digest}",
                "registry": REGISTRY,
                "repository": release.repository,
                "tag": receipt["tag"],
            },
        }
    )
    return "".join(
        [
            *_diff(consumer, "", rendered),
            *_diff(
                kustomization.as_posix(),
                old_kustomization,
                _listed(old_kustomization, Path(consumer).name),
            ),
            *_diff(name, old_lock, json.dumps(document, indent=2) + "\n"),
        ]
    )


def source_archive(release: Release, sha: str) -> bytes:
    """The committed service tree, plus a verified wheelhouse when declared."""
    archive = subprocess.check_output(["git", "archive", sha, release.service])
    if release.wheel_fetch is None:
        return archive
    # The wheelhouse lives in Forgejo generic packages, which only the
    # package-read identity can fetch; the source-read token gets 401.
    subprocess.run(
        ["bash", release.wheel_fetch],
        check=True,
        env=dict(
            os.environ, FORGEJO_SOURCE_READ_TOKEN=os.environ["FORGEJO_PACKAGE_TOKEN"]
        ),
    )
    wheelhouse = Path(release.service) / "wheelhouse"
    buffer = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(archive)) as committed,
        tarfile.open(fileobj=buffer, mode="w") as combined,
    ):
        for member in committed.getmembers():
            combined.addfile(
                member, committed.extractfile(member) if member.isfile() else None
            )
        for path in sorted(wheelhouse.iterdir()):
            combined.add(path, arcname=path.as_posix(), recursive=False)
    return buffer.getvalue()


BUILDER = "service-release@10.0.30.14"


def coordinate(name: str) -> None:
    from scripts.ci.native_release import ssh_command

    release = RELEASES[name]
    sha = os.environ["CI_COMMIT_SHA"]
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != sha:
        raise ValueError("Release checkout differs from validated source")
    request = {
        "release": release.name,
        "sha": sha,
        "number": int(os.environ["CI_PIPELINE_NUMBER"]),
        "parent": int(os.environ["CI_OPERATION_PARENT"]),
        "registry_read_password": os.environ["REGISTRY_READ_PASSWORD"],
    }
    if release.auth_variable is not None:
        request["publisher_auth"] = json.loads(
            Path(os.environ[release.auth_variable]).read_text()
        )
    check_request(request)
    if release.auth_variable is not None:
        preflight(release, request["publisher_auth"])
    request["source_archive"] = base64.b64encode(source_archive(release, sha)).decode()
    # The builder account's forced command runs the worker deployed on
    # homelab-04; no code or command travels with the request.
    command = ssh_command(BUILDER)
    command.insert(1, "-T")
    result = subprocess.run(
        command,
        input=json.dumps(request),
        capture_output=True,
        text=True,
    )
    if result.returncode:
        # The worker never prints credentials; its stderr carries the
        # failing check or traceback, which otherwise only lives on the
        # builder when the failure happens before a release log exists.
        detail = "\n".join(result.stderr.strip().splitlines()[-(FAILURE_TAIL + 15) :])
        raise RuntimeError(
            f"{release.name} builder failed; inspect "
            f"/persist/service-release-ci/{release.name}-*/release.log on homelab-04\n"
            + detail
        )
    receipt = json.loads(result.stdout.splitlines()[-1])
    if receipt["source_revision"] != sha or receipt["pipeline"] != request["number"]:
        raise ValueError("Builder returned another source or pipeline")
    output = Path("artifacts/service-release") / release.name
    output.mkdir(parents=True, exist_ok=True)
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    patch = promotion_patch(release, Path.cwd(), receipt)
    (output / "promotion.patch").write_text(patch)
    print(f"{release.name} image publication verified: " + receipt["image"])
    # The patch holds only public digests and tags. `just ship` reads it from
    # this log and ships it as the Flux promotion PR. It is base64 encoded
    # because Woodpecker masks every line of multi-line secrets, and lines of
    # pretty-printed JSON secrets ("{", "},") also occur in a lock patch.
    print("----- BEGIN PROMOTION PATCH (base64) -----")
    encoded = base64.b64encode(patch.encode()).decode()
    for start in range(0, len(encoded), 76):
        print(encoded[start : start + 76])
    print("----- END PROMOTION PATCH -----")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("doctor", "coordinate", "worker"))
    parser.add_argument("release", nargs="?", choices=sorted(RELEASES))
    parser.add_argument("--auth-file", type=Path)
    args = parser.parse_args()
    if args.mode == "worker":
        print(json.dumps(worker(json.load(sys.stdin))))
        return
    if args.release is None:
        parser.error(f"{args.mode} requires a release name")
    release = RELEASES[args.release]
    if args.mode == "coordinate":
        coordinate(release.name)
        return
    if args.auth_file is None:
        parser.error("doctor requires --auth-file for the protected publisher")
    preflight(release, json.loads(args.auth_file.read_text()))
    print(
        f"{release.identity} authentication succeeded; write access has not been exercised"
    )


if __name__ == "__main__":
    main()
