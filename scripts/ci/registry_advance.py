"""Advance eligible upstream image updates on a schedule, one step per run.

Renovate proposes image updates as PRs that change one declaration and carry
their own lock records. Those records overlap every other
registry change, so a Renovate branch goes stale as soon as anything else
merges and the merge policy refuses it (35 sat for a week in 2026-11). The
schedule therefore takes only Renovate's declaration change and rebuilds it
on current main, adding just that image's records (scripts/registry/advance.py
`mirror`), and Renovate closes its own PR once it merges. The run has the
registry fetch the image first, so the eligible workloads move in the same
change (scripts/registry/ordering.py). Each run takes one step:

- adopt: a consumer references an upstream mirror digest no longer declared,
  and the declared replacement (the one sharing its upstream tag, when the
  repository is declared several times) is locked and served by the registry:
  open a PR that moves the eligible consumers of that replacement and merge it
  on the required checks; ineligible ones stay where they are for a person;
- update: otherwise rebuild the oldest eligible open Renovate image bump on
  current main as its own PR and merge it on the required checks. It moves the
  consumers too, except those outside their hours, those still settling an
  earlier update and the PostgreSQL clients: a later adopt moves these.

No run waits for the required checks. A run that finds the same content
already pushed within STALE_PENDING merges it if those checks passed and
otherwise leaves it running; it rebuilds from main and force-pushes the
schedule's branch only for new content, a validated change main moved past,
or one stale beyond STALE_PENDING, so an interrupted run cannot leave a PR
stuck. Until 2026-12-22 every run rebuilt and then polled for up to 30
minutes, outliving the 15-minute promote schedule.

Before either step, a run settles every adopt it merged in the last eight days
that has no verdict yet: once Flux has applied it, the moved workloads must
roll out and run the new digests (scripts/registry/advance.py `verify`, through
the read-only registry-advance identity). A healthy adopt is marked verified; a
failed one is reverted by a PR that names the digest, and that digest is never
adopted again. A change whose PR already failed the required checks is held for
`FAILED_RETRY` while its content stays the same, and the run moves on to the
next candidate. An unsettled adopt holds only its own repository, so a weekly
CronJob waiting for its run does not stall other updates; a revert ends the
run, which publishes at most one change.

Eligible updates keep the same major version, outside the denied namespaces
and repositories (config/registry/advance-policy.json). A mirror needs every
consumer to be a Deployment whose main container has a readiness probe, or a
CronJob; init containers count, since verify checks their digests too. An
adopt applies the same test to each consumer file and moves only those that
pass. Producer base images
(gitops/producer-base-images/base-images.yaml) need no workload to mirror;
their consumers here are the development projects' CI step images
(config/ci/projectctl-contracts.json), where a bad image fails a project's
build without touching a running service. The Woodpecker clone image is
enforcement code and stays with the operator. A RollingUpdate keeps the old pod
serving; a Recreate restarts and is reverted if it does not come back; a
CronJob, which must run at least weekly, is verified by its next scheduled run
and reverted if that run fails (it is never run off schedule). StatefulSets, DaemonSets and everything
else stay with a person or the controller.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from scripts.ci import chart_advance, postgres_backup_canary
from scripts.registry.advance import (
    SOURCE,
    adoptions,
    declarations,
    declared,
    kustomize_namespaces,
    mirror,
    overriding_namespace,
    scheduled_runs,
    source_tags,
    verify,
)
from scripts.registry.ordering import TRAILER

FORGEJO = "https://git.rupan.dev/api/v1/repos/JEFF7712/homelab"
REGISTRY = "https://registry.rupan.dev"
RENOVATE = "homelab-renovate"
POLICY = Path("config/registry/advance-policy.json")
DECLARATION = re.compile(r"^gitops/(?:[^/]+/)+(registry-sources|base-images)\.ya?ml$")
BASE_IMAGES = Path("gitops/producer-base-images/base-images.yaml")
CONTRACTS = "config/ci/projectctl-contracts.json"
RECORDS = {"registry/images.lock.json"}
IDENTITY = ["-c", "user.name=Homelab CI", "-c", "user.email=ci@rupan.dev"]
ADOPT_BRANCH = "registry-advance/adopt-"
REVERT_BRANCH = "registry-advance/revert-"
VERIFIED = "<!-- registry-advance: verified -->"
REVERTED = "<!-- registry-advance: reverted -->"
# A weekly CronJob's first scheduled run on the new image decides its adopt;
# anything that rolls out decides within minutes.
SETTLE_WINDOW = 8 * 24 * 3600
# How long a change that failed the required checks waits before the same
# content is tried again. One PR that could not pass was rebuilt and
# revalidated 440 times in five days and blocked every update behind it
# (#2662, 2026-12); a flake or a fix on main still clears within hours.
FAILED_RETRY = 6 * 3600
# How long a pushed change may wait for its required checks before a run
# rebuilds it anyway, so a lost status or webhook cannot hold it forever.
STALE_PENDING = 2 * 3600
# Deployments one change may restart. A busybox update restarted 11 at once,
# which filled homelab-03's disk with their images and evicted them (#3006).
MAX_RESTARTS = 4
CONTENT_KEY = re.compile(r"^Content-Key: ([0-9a-f]{64})$", re.MULTILINE)
MIRROR_REFERENCE = re.compile(r"registry\.rupan\.dev/[^\s\"'@]+@sha256:[0-9a-f]{64}")
REVERTED_DIGEST = re.compile(r"^reverted: (\S+@sha256:[0-9a-f]{64})$", re.MULTILINE)


def repository_of(reference: str) -> str:
    return "upstream/" + re.sub(r":[A-Za-z0-9._-]+$", "", reference.split("@")[0])


def major(tag: str | None) -> str | None:
    match = re.match(r"v?(\d+)", tag or "")
    return match[1] if match else None


def tags(lock: Mapping[str, Any], repository: str) -> dict[str, str | None]:
    """Upstream source tag of each locked digest of a mirror repository."""
    return source_tags(lock).get(repository, {})


def renovate_bump(files: list[str], diff: str) -> tuple[str, str] | None:
    """(old, new) source reference of a Renovate PR that changes one declaration."""
    declarations_changed = [f for f in files if DECLARATION.match(f)]
    if len(declarations_changed) != 1 or set(files) - RECORDS - set(
        declarations_changed
    ):
        return None
    removed, added = [], []
    current = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:]
        elif current == declarations_changed[0] and not line.startswith(("---", "+++")):
            if line.startswith("-"):
                removed += SOURCE.findall(line)
            elif line.startswith("+"):
                added += SOURCE.findall(line)
    if len(removed) != 1 or len(added) != 1:
        return None
    if repository_of(removed[0]) != repository_of(added[0]):
        return None
    return removed[0], added[0]


def workloads_using(
    files: Iterable[tuple[str, str]], reference: str
) -> list[tuple[str, dict]]:
    """Documents using a reference, in the namespace kustomize deploys them to."""
    files = list(files)
    namespaces = kustomize_namespaces(files)
    found = []
    for path, text in files:
        if reference not in text:
            continue
        override = overriding_namespace(path, namespaces)
        for document in yaml.safe_load_all(text):
            if isinstance(document, dict) and reference in yaml.safe_dump(document):
                if override:
                    document["metadata"] = {
                        **(document.get("metadata") or {}),
                        "namespace": override,
                    }
                found.append((path, document))
    return found


def ineligible(
    repository: str,
    old_tag: str | None,
    new_tag: str | None,
    documents: list[tuple[str, dict]],
    old_reference: str,
    policy: Mapping[str, Any],
    base: bool = False,
) -> str | None:
    """None when the scheduled path may take this update, else the reason.

    A base image needs no consumer to be mirrored; whatever consumers it has
    are still checked."""
    if repository in policy.get("deny_repositories", []):
        return "repository is denied"
    if repository == postgres_backup_canary.REPOSITORY and (
        not policy.get("postgres_backup_clients")
        or major(old_tag) not in postgres_backup_canary.SERIES
        or not documents
        or any(not postgres_backup_canary.allowed(path, doc) for path, doc in documents)
    ):
        return "PostgreSQL clients require an allowlisted backup CronJob"
    if major(old_tag) is None or major(old_tag) != major(new_tag):
        return f"not a same-major update ({old_tag} -> {new_tag})"
    if not documents and not base:
        return "no workload references the old mirror"
    for path, document in documents:
        if path == CONTRACTS:
            continue
        metadata = document.get("metadata") or {}
        name = metadata.get("name")
        if metadata.get("namespace") in policy.get("deny_namespaces", []):
            return f"{path}: namespace {metadata.get('namespace')} is denied"
        held = policy.get("held_namespaces", {})
        if metadata.get("namespace") in held:
            return f"{path}: namespace {metadata.get('namespace')} {held[metadata.get('namespace')]}"
        kind = document.get("kind")
        spec = document.get("spec") or {}
        if kind == "CronJob":
            # Its next scheduled run verifies it within the settle window, so
            # it must run at least weekly and not be suspended.
            schedule = str(spec.get("schedule", ""))
            fields = schedule.split()
            weekly = schedule in ("@hourly", "@daily", "@midnight", "@weekly") or (
                len(fields) == 5 and fields[2:4] == ["*", "*"]
            )
            if spec.get("suspend"):
                return f"{path}: {name} is suspended, so no run can verify it"
            if not weekly:
                return f"{path}: {name} runs less often than weekly ({schedule})"
            template = ((spec.get("jobTemplate") or {}).get("spec") or {}).get(
                "template"
            ) or {}
        elif kind == "Deployment":
            template = spec.get("template") or {}
        else:
            return f"{path}: {name} is a {kind}"
        pod = template.get("spec") or {}
        # Init containers are fine: verify requires the pods' init container
        # statuses to report the new digest too, and a failing init container
        # stalls the rollout, which is reverted.
        for container in pod.get("containers") or []:
            if kind != "Deployment":
                continue
            if old_reference in str(container.get("image", "")) and not container.get(
                "readinessProbe"
            ):
                return f"{path}: {name}/{container.get('name')} has no readiness probe"
    return None


def mirror_reason(
    old: str,
    new: str,
    files: list[tuple[str, str]],
    policy: Mapping[str, Any],
    bases: str,
) -> str | None:
    """Permit selected inventory-only imports without widening workload adoption."""
    repository = repository_of(new)
    reference = f"{repository}@{old.split('@')[1]}"
    documents = workloads_using(files, reference)

    def tag(source: str) -> str | None:
        name = source.split("@")[0]
        return name.rsplit(":", 1)[-1] if ":" in name.rsplit("/", 1)[-1] else None

    return ineligible(
        repository,
        tag(old),
        tag(new),
        documents,
        reference,
        policy,
        base=old in bases or repository in policy.get("mirror_without_workload", []),
    )


def effective_policy(policy: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """The policy an adopt is judged by at `now`: windowed namespaces are held
    outside their hours (start inclusive, end exclusive, in their timezone)."""
    effective = dict(policy)
    window = policy.get("window_namespaces") or {}
    hour = now.astimezone(ZoneInfo(window.get("timezone", "UTC"))).hour
    start, end = window.get("start_hour", 0), window.get("end_hour", 24)
    if not start <= hour < end:
        effective["held_namespaces"] = {
            namespace: f"adopts only between {start:02d}:00 and {end:02d}:00 "
            f"{window.get('timezone', 'UTC')}"
            for namespace in window.get("namespaces", [])
        }
    return effective


def first_batch(
    files: Iterable[tuple[str, str]], rewrites: Mapping[str, dict[str, str]]
) -> dict[str, dict[str, str]]:
    """The consumer files one change moves: at most MAX_RESTARTS Deployments,
    but always one file. A later run moves the rest once this batch settles, so
    files with CronJobs, which can take a week to settle, go last."""
    texts = dict(files)
    kinds = {
        path: [
            document.get("kind")
            for document in yaml.safe_load_all(texts[path])
            if isinstance(document, dict)
            and any(old in yaml.safe_dump(document) for old in pairs)
        ]
        for path, pairs in rewrites.items()
    }
    batch: dict[str, dict[str, str]] = {}
    restarts = 0
    for path in sorted(rewrites, key=lambda path: ("CronJob" in kinds[path], path)):
        restarts += kinds[path].count("Deployment")
        if batch and restarts > MAX_RESTARTS:
            break
        batch[path] = rewrites[path]
    return batch


def adopt_candidates(
    files: list[tuple[str, str]],
    current: Mapping[str, set[str]],
    lock: Mapping[str, Any],
    policy: Mapping[str, Any],
) -> list[tuple[str, dict[str, dict[str, str]], str]]:
    """(repository, rewrites, new digest) per eligible target, and why others wait.

    Eligibility is judged per file: an ineligible consumer (a denied namespace,
    an init container) stays on its digest without holding back the others.
    A repository declared under several tags yields one candidate per target.
    """
    locked = declared(lock)
    rewrites, _ = adoptions(
        files,
        current,
        locked,
        source_tags(lock),
        series_repositories=(postgres_backup_canary.REPOSITORY,),
    )
    by_target: dict[tuple[str, str], dict[str, dict[str, str]]] = {}
    for path, pairs in rewrites.items():
        for old, new in pairs.items():
            repository = re.sub(r"^registry\.rupan\.dev/", "", old.split("@")[0])
            repository = re.sub(r":[A-Za-z0-9._-]+$", "", repository)
            target = (repository, new.split("@")[1])
            by_target.setdefault(target, {}).setdefault(path, {})[old] = new
    candidates = []
    for (repository, new), target_rewrites in sorted(by_target.items()):
        known = tags(lock, repository)
        eligible: dict[str, dict[str, str]] = {}
        for path, pairs in sorted(target_rewrites.items()):
            reasons = (
                ineligible(
                    repository,
                    known.get(old),
                    known.get(new),
                    [
                        found
                        for found in workloads_using(files, f"{repository}@{old}")
                        if found[0] == path
                    ],
                    f"{repository}@{old}",
                    policy,
                )
                for old in sorted({o.split("@")[1] for o in pairs})
            )
            reason = next((r for r in reasons if r), None)
            if reason:
                print(f"adopt {repository}: not eligible: {reason}")
                continue
            eligible[path] = pairs
        if eligible:
            candidates.append((repository, first_batch(files, eligible), new))
    return candidates


def api(token: str, path: str, *, data: dict | None = None, raw: bool = False) -> Any:
    request = urllib.request.Request(
        FORGEJO + path,
        data=None if data is None else json.dumps(data).encode(),
        headers={"Authorization": f"token {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read()
    return body.decode() if raw else (json.loads(body) if body else {})


# The first request for a digest makes zot fetch the whole image. Zot carries
# on when the request is dropped (nginx drops it after 15 minutes), and a
# later run finds the image there, so a run asks briefly and moves on: waiting
# 14 minutes held the 15-minute promote schedule past its next run.
FETCH_TIMEOUT = 4 * 60


def registry_serves(repository: str, digest: str) -> bool:
    """Whether the registry holds this digest, fetching it when it does not."""
    password = Path(os.environ["REGISTRY_NODE_PASSWORD_FILE"]).read_text().strip()
    auth = base64.b64encode(f"node:{password}".encode()).decode()
    request = urllib.request.Request(
        f"{REGISTRY}/v2/{repository}/manifests/{digest}",
        method="HEAD",
        headers={
            "Authorization": f"Basic {auth}",
            "Accept": ", ".join(
                [
                    "application/vnd.oci.image.index.v1+json",
                    "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                    "application/vnd.docker.distribution.manifest.v2+json",
                ]
            ),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT):
            return True
    except TimeoutError:
        return False
    except urllib.error.HTTPError as error:
        if error.code in {404, 502, 504}:
            return False
        raise


def bump_declaration(root: Path, old: str, new: str) -> str | None:
    """Apply a Renovate declaration bump to this tree; return the file changed.

    None when no declaration still names the old reference: main already moved
    past it, and Renovate closes its PR once main declares the new one.
    """
    candidates = [
        *(root / "gitops").rglob("registry-sources.y*ml"),
        *(root / "gitops").rglob("base-images.y*ml"),
    ]
    for path in sorted(candidates):
        text = path.read_text()
        if old in text:
            path.write_text(fit_line_length(text.replace(old, new, 1), new))
            return path.relative_to(root).as_posix()
    return None


LINE_LIMIT = 120
LINE_LENGTH_EXEMPTION = "  # yamllint disable-line rule:line-length"


def fit_line_length(text: str, reference: str) -> str:
    """Exempt the line declaring `reference` from yamllint's line limit when a
    longer tag pushed it over (music-assistant 2.10.4 -> 2.10.12 went from 120
    to 121 characters, and every run rebuilt the failing mirror, #1946)."""
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if (
            reference in line
            and len(line) > LINE_LIMIT
            and "yamllint disable" not in line
        ):
            lines[index] = line + LINE_LENGTH_EXEMPTION
    return "\n".join(lines)


def rebuild_mirror(root: Path, old: str, new: str) -> list[str] | None:
    """Stage Renovate's bump plus only its new records, on the current tree.

    `mirror` resolves the declarations a commit added, so the bump is
    committed, mirrored against its parent, and the commit undone, leaving
    the declaration and records staged for one clean commit.
    """
    changed = bump_declaration(root, old, new)
    if changed is None:
        return None
    subprocess.run(["git", "add", "--", changed], cwd=root, check=True)
    subprocess.run(
        ["git", *IDENTITY, "commit", "-q", "-m", "declaration"], cwd=root, check=True
    )
    try:
        mirror(root, "HEAD~1")
    finally:
        subprocess.run(["git", "reset", "-q", "--soft", "HEAD~1"], cwd=root, check=True)
    paths = [changed, *sorted(RECORDS)]
    subprocess.run(["git", "add", "--", *paths], cwd=root, check=True)
    return paths


def content_key(diff: str) -> str:
    """Identity of a change that survives a rebuild on a newer main.

    Only the changed lines count, not their positions or the lock's timestamp.
    """
    lines = [
        line
        for line in diff.splitlines()
        if line.startswith(("+", "-")) and '"generated_at"' not in line
    ]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def failed_recently(token: str, pull: Mapping[str, Any], key: str, now: float) -> bool:
    """Whether this PR carries the same content and failed a required check
    within FAILED_RETRY."""
    from scripts.ci.promote_commit import _required_contexts

    sha = pull["head"]["sha"]
    message = (api(token, f"/git/commits/{sha}").get("commit") or {}).get("message", "")
    if key not in CONTENT_KEY.findall(message):
        return False
    statuses = api(token, f"/commits/{sha}/status").get("statuses") or []
    for context in _required_contexts():
        latest = max(
            (s for s in statuses if s.get("context") == context),
            key=lambda s: s.get("updated_at", ""),
            default=None,
        )
        if latest is None or latest.get("status") not in {"failure", "error"}:
            continue
        failed = parse_time(latest.get("updated_at"))
        if failed is not None and now - failed < FAILED_RETRY:
            return True
    return False


def awaiting(token: str, pull: Mapping[str, Any], key: str, now: float) -> bool:
    """Whether this PR already carries the same content, pushed within
    STALE_PENDING, so the run should settle it rather than rebuild it.

    Rebuilding force-pushes a new head and restarts its validation, so a run
    that rebuilt whenever main moved could keep a change from ever merging.
    """
    sha = pull["head"]["sha"]
    commit = api(token, f"/git/commits/{sha}").get("commit") or {}
    if key not in CONTENT_KEY.findall(commit.get("message", "")):
        return False
    pushed = parse_time((commit.get("committer") or {}).get("date"))
    return pushed is not None and now - pushed < STALE_PENDING


def publish(token: str, branch: str, title: str, body: str, paths: list[str]) -> bool:
    """Commit paths on the current tree and force-push the schedule's branch
    for a later run to merge, or settle the same content already pushed.

    False, with the tree back at HEAD, when the same content failed those
    checks recently: the caller moves on to its next candidate.
    """
    from scripts.ci.promote_commit import advance_pull

    subprocess.run(["git", "add", "--", *paths], check=True)
    key = content_key(
        subprocess.run(
            ["git", "diff", "--cached", "--unified=0", "--no-color", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )
    pull = next(
        (
            p
            for p in api(token, "/pulls?state=open&limit=100")
            if p["head"]["ref"] == branch
        ),
        None,
    )
    if pull is not None and failed_recently(token, pull, key, time.time()):
        subprocess.run(["git", "reset", "-q", "--hard", "HEAD"], check=True)
        print(
            f"held {pull['html_url']}: this content failed the required checks; "
            f"retrying {FAILED_RETRY // 3600}h after the failure"
        )
        return False
    if pull is not None and awaiting(token, pull, key, time.time()):
        if advance_pull(token, pull, rebase=False) != "behind":
            subprocess.run(["git", "reset", "-q", "--hard", "HEAD"], check=True)
            return True
        # Validated but main moved on: rebuild on it, as Forgejo cannot
        # rebase lock records that other registry changes touched.
    subprocess.run(
        [
            "git",
            *IDENTITY,
            "commit",
            "-q",
            "-m",
            f"{title}\n\n{body}\n\nContent-Key: {key}",
        ],
        check=True,
    )
    with tempfile.TemporaryDirectory(prefix="forgejo-publish-") as temporary:
        helper = Path(temporary) / "credential"
        helper.write_text(
            "#!/usr/bin/env bash\nif [[ $1 == get ]]; then\n"
            '  printf "%s\\n" "username=homelab-publisher" "password=$CI_PUBLISH_TOKEN"\nfi\n'
        )
        helper.chmod(0o700)
        subprocess.run(
            [
                "git",
                "-c",
                "credential.helper=",
                "-c",
                f"credential.https://git.rupan.dev.helper={helper}",
                "push",
                "--force",
                "https://git.rupan.dev/JEFF7712/homelab.git",
                f"HEAD:refs/heads/{branch}",
            ],
            check=True,
            env=dict(os.environ, CI_PUBLISH_TOKEN=token),
        )
    if pull is None:
        pull = api(
            token,
            "/pulls",
            data={"base": "main", "head": branch, "title": title, "body": body},
        )
        print(f"opened {pull['html_url']}")
    else:
        print(f"refreshed {pull['html_url']}")
    print("a later run merges it once the required checks pass")
    return True


def adopt_branch(repository: str, digest: str) -> str:
    key = hashlib.sha256((repository + digest).encode()).hexdigest()[:12]
    return f"{ADOPT_BRANCH}{key}"


def publish_adopt(token: str, repository: str, digest: str, changed: list[str]) -> bool:
    title = f"apps: move {repository.removeprefix('upstream/')} to {digest[:19]}"
    body = (
        "Point the consumers at the mirror main already imports "
        "(scheduled registry-advance, scripts/ci/registry_advance.py)."
    )
    return publish(token, adopt_branch(repository, digest), title, body, changed)


def rewrite(root: Path, rewrites: Mapping[str, Mapping[str, str]]) -> None:
    """Move each consumer file from its old mirror references to the new ones."""
    for path, pairs in rewrites.items():
        text = (root / path).read_text()
        for old, new in pairs.items():
            text = text.replace(old, new)
        (root / path).write_text(text)


def movable_consumers(
    root: Path,
    files: list[tuple[str, str]],
    repository: str,
    digest: str,
    policy: Mapping[str, Any],
    held: set[str],
) -> dict[str, dict[str, str]]:
    """Consumers that may move with the declaration already rebuilt in this tree.

    Empty when there are none, when a later adopt must move them, or when the
    registry could not fetch the image yet.
    """
    if (
        repository == postgres_backup_canary.REPOSITORY
        or repository in held
        or f"{repository}@{digest}" in held
    ):
        return {}
    lock = json.loads((root / "registry/images.lock.json").read_text())
    for candidate, rewrites, new in adopt_candidates(
        files, declarations(root), lock, policy
    ):
        if (candidate, new) == (repository, digest):
            return rewrites if registry_serves(repository, digest) else {}
    return {}


def publish_update(
    token: str, number: int, repository: str, new: str, paths: list[str]
) -> bool:
    """Publish a declaration, its lock records and its consumers together."""
    name, digest = new.split("@")
    title = f"apps: update {name.removeprefix('docker.io/')}"
    body = (
        f"Renovate #{number}'s declaration change, rebuilt on current main with "
        "only its new lock records, and its consumers moved to it (scheduled "
        "registry-advance, scripts/ci/registry_advance.py). The registry already "
        "holds the image.\n\n"
        f"{TRAILER}: {repository}@{digest}"
    )
    return publish(token, adopt_branch(repository, digest), title, body, paths)


def publish_mirror(
    token: str, number: int, old: str, new: str, paths: list[str]
) -> bool:
    branch = f"registry-advance/mirror-{hashlib.sha256((old + new).encode()).hexdigest()[:12]}"
    title = f"registry: declare {new.split('@')[0].removeprefix('docker.io/')}"
    body = (
        f"Renovate #{number}'s declaration change, rebuilt on current main with "
        "only its new lock records (scheduled registry-advance, "
        "scripts/ci/registry_advance.py). Renovate closes its PR once main "
        "declares the new image."
    )
    return publish(token, branch, title, body, paths)


def mirror_pairs(diff: str) -> dict[str, dict[str, str]]:
    """{path: {new mirror reference: old one}} from an adopt PR's diff."""
    pairs: dict[str, dict[str, str]] = {}
    path = ""
    removed: list[str] = []
    added: list[str] = []

    def flush() -> None:
        if path and removed and len(removed) == len(added):
            pairs.setdefault(path, {}).update(dict(zip(added, removed, strict=True)))

    for line in diff.splitlines():
        if line.startswith("diff --git "):
            flush()
            path, removed, added = "", [], []
        elif line.startswith("+++ b/"):
            path = line[6:]
        elif line.startswith("-") and not line.startswith("---"):
            removed += MIRROR_REFERENCE.findall(line)
        elif line.startswith("+") and not line.startswith("+++"):
            added += MIRROR_REFERENCE.findall(line)
    flush()
    return pairs


def reverted_digests(pulls: Iterable[Mapping[str, Any]]) -> set[str]:
    """Mirror references a merged revert named; they are never adopted again."""
    return {
        reference
        for pull in pulls
        if str((pull.get("head") or {}).get("ref", "")).startswith(REVERT_BRANCH)
        and pull.get("merged")
        for reference in REVERTED_DIGEST.findall(pull.get("body") or "")
    }


def unsettled_adopts(
    pulls: Iterable[Mapping[str, Any]], comments: Any, now: float
) -> list[Mapping[str, Any]]:
    """Adopts merged in the window with no verdict yet, oldest first."""
    found = []
    for pull in pulls:
        if not str((pull.get("head") or {}).get("ref", "")).startswith(ADOPT_BRANCH):
            continue
        merged = parse_time(pull.get("merged_at"))
        if merged is None or now - merged > SETTLE_WINDOW:
            continue
        bodies = " ".join(c.get("body", "") for c in comments(pull["number"]))
        if VERIFIED in bodies or REVERTED in bodies:
            continue
        found.append(pull)
    return sorted(found, key=lambda p: str(p.get("merged_at") or ""))


def adopted_repositories(diff: str) -> set[str]:
    """Mirror repositories an adopt PR moves."""
    return {
        repository_of(new.removeprefix("registry.rupan.dev/upstream/"))
        for pairs in mirror_pairs(diff).values()
        for new in pairs
    }


def recent_closed(token: str, now: float) -> list[dict[str, Any]]:
    """Closed PRs updated within the settle window, newest first."""
    pulls: list[dict[str, Any]] = []
    for page in range(1, 21):
        batch = api(
            token, f"/pulls?state=closed&sort=recentupdate&limit=50&page={page}"
        )
        pulls += batch
        updated = parse_time((batch[-1] if batch else {}).get("updated_at"))
        if len(batch) < 50 or updated is None or now - updated > SETTLE_WINDOW:
            break
    return pulls


def parse_time(value: Any) -> float | None:
    if not value:
        return None
    import datetime

    return datetime.datetime.fromisoformat(
        str(value).replace("Z", "+00:00")
    ).timestamp()


def flux_applied(
    kustomizations: list[Mapping[str, Any]],
    paths: list[str],
    merged_at: float,
    committed: Any,
) -> bool:
    """Whether every Flux Kustomization owning a path applied a revision at
    least as new as the merge. Main only moves forward through merges, so a
    newer applied commit contains it."""
    for path in paths:
        owners = [
            k
            for k in kustomizations
            if path.startswith(
                str((k.get("spec") or {}).get("path", "")).lstrip("./") + "/"
            )
        ]
        if not owners:
            continue
        owner = max(owners, key=lambda k: len(str(k["spec"]["path"])))
        revision = str((owner.get("status") or {}).get("lastAppliedRevision", ""))
        sha = revision.rsplit(":", 1)[-1]
        applied = committed(sha) if sha else None
        if applied is None or applied < merged_at:
            return False
    return True


def settle(root: Path, token: str, pull: Mapping[str, Any]) -> str:
    """Verify an adopt the schedule merged, or revert it. Returns the outcome."""
    number = pull["number"]
    diff = api(token, f"/pulls/{number}.diff", raw=True)
    pairs = mirror_pairs(diff)
    paths = sorted(pairs)
    kubectl = os.environ.get("KUBECTL", "kubectl")
    kustomizations = json.loads(
        subprocess.run(
            [kubectl, "-n", "flux-system", "get", "kustomizations", "-o", "json"],
            check=True,
            capture_output=True,
            text=True,
            cwd="/tmp",
        ).stdout
    )["items"]

    def committed(sha: str) -> float | None:
        try:
            commit = api(token, f"/git/commits/{sha}")
        except urllib.error.HTTPError:
            return None
        return parse_time(
            ((commit.get("commit") or {}).get("committer") or {}).get("date")
        )

    merged_at = parse_time(pull.get("merged_at")) or time.time()
    if not flux_applied(kustomizations, paths, merged_at, committed):
        print(f"settle #{number}: waiting for Flux to apply it")
        return "waiting"
    failures = verify(root, paths, timeout="5m")
    cron_failures, waiting = scheduled_runs(root, paths, merged_at)
    failures += cron_failures
    if waiting and not failures:
        print(f"settle #{number}: waiting for {'; '.join(waiting)}")
        return "waiting"
    if not failures:
        api(
            token,
            f"/issues/{number}/comments",
            data={"body": f"{VERIFIED}\nRolled out and running the new digests."},
        )
        print(f"settle #{number}: verified")
        return "verified"
    for path, rewrites in pairs.items():
        text = (root / path).read_text()
        for new, old in rewrites.items():
            text = text.replace(new, old)
        (root / path).write_text(text)
    names = sorted({new for rewrites in pairs.values() for new in rewrites})
    branch = f"{REVERT_BRANCH}{number}"
    title = f"apps: revert #{number}, its rollout failed"
    body = (
        f"#{number} did not roll out (scheduled registry-advance):\n\n"
        + "\n".join(f"- {failure}" for failure in failures)
        + "\n\n"
        + "\n".join(
            f"reverted: {name.removeprefix('registry.rupan.dev/')}" for name in names
        )
    )
    if not publish(token, branch, title, body, paths):
        return "waiting"
    api(
        token,
        f"/issues/{number}/comments",
        data={"body": f"{REVERTED}\nRollout failed; reverted by {branch}."},
    )
    print(f"settle #{number}: reverted")
    return "reverted"


def main() -> int:
    from scripts.ci.operation import SupersededSource, current_source

    try:
        current_source(dict(os.environ))
    except SupersededSource:
        print("Skipping: main moved on; the newer commit advances")
        return 0
    root = Path.cwd()
    token = os.environ["FORGEJO_PUBLISH_TOKEN"]
    policy = json.loads(POLICY.read_text())
    lock = json.loads((root / "registry/images.lock.json").read_text())
    files = [
        (path.relative_to(root).as_posix(), path.read_text())
        for path in sorted((root / "gitops").rglob("*"))
        if path.is_file()
        and path.suffix in (".yaml", ".yml")
        and not path.name.startswith("postgres-client-")
    ] + [(CONTRACTS, (root / CONTRACTS).read_text())]
    closed = recent_closed(token, time.time())
    # Settle every pending adopt; one waiting on a weekly CronJob holds only
    # its own repository. A revert publishes a commit, and each run publishes
    # at most one, so a revert ends the run.
    busy: set[str] = set()
    for pending in unsettled_adopts(
        closed,
        lambda number: api(token, f"/issues/{number}/comments"),
        time.time(),
    ):
        outcome = settle(root, token, pending)
        if outcome == "reverted":
            return 0
        if outcome == "waiting":
            busy |= adopted_repositories(
                api(token, f"/pulls/{pending['number']}.diff", raw=True)
            )
    charts_outcome, busy_charts = chart_advance.settle_bumps(
        root, token, closed, time.time(), api, publish
    )
    if charts_outcome == "reverted":
        return 0
    blocked = reverted_digests(closed)
    for repository, rewrites, digest in adopt_candidates(
        files, declarations(root), lock, effective_policy(policy, datetime.now(UTC))
    ):
        if repository in busy:
            print(f"adopt {repository}: an earlier adopt of it is still settling")
            continue
        if f"{repository}@{digest}" in blocked:
            print(
                f"adopt {repository}: {digest} was reverted; waiting for a newer image"
            )
            continue
        if not registry_serves(repository, digest):
            print(f"adopt {repository}: waiting for the import of {digest}")
            continue
        cleanup: list[str] = []
        if repository == postgres_backup_canary.REPOSITORY:
            series = major(tags(lock, repository).get(digest))
            assert series is not None
            result, paths = postgres_backup_canary.prepare(root, series, digest)
            print(f"adopt {repository}@{digest}: scratch restore {result}")
            if result == "stage":
                if publish(
                    token,
                    f"registry-advance/postgres-{series}-{digest[7:19]}",
                    f"backups: rehearse PostgreSQL {series} client {digest[:19]}",
                    "Verify a fresh dump in scratch storage before updating backup clients.",
                    paths,
                ):
                    return 0
                continue
            if result != "ready":
                continue
            cleanup = postgres_backup_canary.clear(root, series)
        rewrite(root, rewrites)
        if publish_adopt(token, repository, digest, sorted([*rewrites, *cleanup])):
            return 0
    for pull in sorted(
        api(token, "/pulls?state=open&limit=100"), key=lambda p: p["number"]
    ):
        if (pull.get("user") or {}).get("login") != RENOVATE:
            continue
        number = pull["number"]
        changed = [f["filename"] for f in api(token, f"/pulls/{number}/files")]
        found = renovate_bump(changed, api(token, f"/pulls/{number}.diff", raw=True))
        if found is None:
            continue
        old, new = found
        repository = repository_of(new)
        reason = mirror_reason(
            old, new, files, policy, (root / BASE_IMAGES).read_text()
        )
        if reason:
            print(f"mirror #{number} {repository}: not eligible: {reason}")
            continue
        paths = rebuild_mirror(root, old, new)
        if paths is None:
            print(f"mirror #{number} {repository}: main no longer declares {old}")
            continue
        consumers = movable_consumers(
            root,
            files,
            repository,
            new.split("@")[1],
            effective_policy(policy, datetime.now(UTC)),
            busy | blocked,
        )
        if consumers:
            print(f"update #{number} {repository}: moving {', '.join(consumers)}")
            rewrite(root, consumers)
            if publish_update(
                token, number, repository, new, sorted({*paths, *consumers})
            ):
                return 0
            continue
        print(f"mirror #{number} {repository}: rebuilding on main")
        if publish_mirror(token, number, old, new, paths):
            return 0
    if chart_advance.step(
        root,
        token,
        lock,
        effective_policy(policy, datetime.now(UTC)),
        busy_charts,
        api,
        publish,
        registry_serves,
        RENOVATE,
    ):
        return 0
    print("nothing to advance")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
