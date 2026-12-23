from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shlex
import subprocess
import threading
import time
import urllib.request
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from scripts.ci import build_users
from scripts.ci.applications import Application, load_catalog
from scripts.ci.applications import configuration as application_configuration
from scripts.ci.deployment_risk import (
    APPROVAL_REQUIRED,
    authority_digest,
    changed_authority,
    host_operation,
    nix_authority_change,
    protected_paths,
)
from scripts.ci.deployment_source import compatible_changes
from scripts.ci.development_projects import (
    DevelopmentProject,
    load_development_projects,
)
from scripts.ci.development_projects import configuration as development_configuration
from scripts.verifier.freshness import narrowed, overlap

IMAGE = "registry.rupan.dev/upstream/docker.io/nixos/nix@sha256:746280551ddc1c72177d1a597c05eacac86dfaa18d5d649bf86411278bcd5470"
VALIDATION = "validation-v2"
# Validates a merged tree whose validation-v2 reused an independent branch
# head's result; deployment does not wait for it.
BACKSTOP = "main-backstop"
# Job steps build as the unprivileged users that BUILD_USERS adds first;
# see scripts/ci/build_users.py for why neither the image's nixbld users nor
# root work.
BUILD_USERS = build_users.setup_command()
NIX_CONFIG = (
    "experimental-features = nix-command flakes\n"
    "accept-flake-config = true\n"
    "sandbox = false\n"
    f"{build_users.NIX_SETTING}\n"
    "max-jobs = 2\n"
    "cores = 4\n"
    "connect-timeout = 5\n"
    "download-attempts = 3\n"
    "extra-substituters = http://10.0.30.20:8090?priority=30\n"
    "extra-trusted-public-keys = homelab-niks3-1:LXFpoJ6mA2PYYca5dMeXCu+I2Qqt6i8WeOlh5qTUhec=\n"
)
# One dev-shell resolution for the whole gate. Dependency provisioning
# is managed inside validate repository. Formatting runs alongside
# repository validation. Each lane is timed with scripts.ci.run and a slowest-first
# summary prints at the end; the summary never fails the step, and the
# step exits with the gate result.
VALIDATION_COMMAND = (
    "nix develop ./flake#ci -c bash -e -c '"
    'mkdir -p "$TF_PLUGIN_CACHE_DIR"; '
    "python -m scripts.ci.run fmt -- just fmt-check & f=$!; "
    "python -m scripts.ci.run gate -- python -m scripts.ci.validate repository & c=$!; "
    'rc=0; wait "$f" || rc=1; wait "$c" || rc=1; '
    "python -m scripts.ci.timings_report || true; exit $rc'"
)
START_TIME = int(time.time())
GRANTS_URL = "http://127.0.0.1:8020/api/grants"
REPOSITORY_URL = "https://git.rupan.dev/JEFF7712/homelab.git"
# A branch touching more paths than this almost certainly needs the full
# gate anyway, and the list travels in the step environment.
SCOPE_FILES_LIMIT = 1000

# Branch heads validated as main would validate their merge: head commit ->
# (tree, main tip the head contains). Kept in memory, so a policy restart
# only costs one more main validation.
BRANCH_VALIDATIONS: dict[str, tuple[str, str]] = {}
BRANCH_VALIDATIONS_LIMIT = 512
BRANCH_VALIDATIONS_LOCK = threading.Lock()


def record_branch_validation(commit: str, tree: str, main: str) -> None:
    with BRANCH_VALIDATIONS_LOCK:
        BRANCH_VALIDATIONS.pop(commit, None)
        BRANCH_VALIDATIONS[commit] = (tree, main)
        while len(BRANCH_VALIDATIONS) > BRANCH_VALIDATIONS_LIMIT:
            BRANCH_VALIDATIONS.pop(next(iter(BRANCH_VALIDATIONS)))


def find_branch_validation(
    tree: str,
    parent: str,
    records: dict[str, tuple[str, str]],
    pipelines: list[dict[str, Any]],
    details: Callable[[int], dict[str, Any]],
    now: int,
) -> dict[str, Any] | None:
    """A green branch push that already validated this main commit's content.

    A merge commit whose tree equals a branch head that contained the merge's
    first parent changes exactly what that branch push validated, and the
    branch ran main's whole-suite backstop, so validating it again on main
    proves nothing new. The branch pipeline must have passed validation-v2
    within 24 hours.
    """
    heads = {
        commit
        for commit, (head_tree, main) in records.items()
        if head_tree == tree and main == parent
    }
    return green_branch_push(heads, pipelines, details, now)


def green_branch_push(
    heads: set[str],
    pipelines: list[dict[str, Any]],
    details: Callable[[int], dict[str, Any]],
    now: int,
) -> dict[str, Any] | None:
    """A same-repository branch push of one of heads that passed validation-v2
    within 24 hours."""
    for item in pipelines:
        if (
            item.get("commit") not in heads
            or item.get("event") != "push"
            or item.get("branch") in {None, "", "main"}
            or item.get("from_fork")
            or item.get("status") != "success"
            or now - item.get("finished", 0) > 86400
        ):
            continue
        workflows = details(item["number"]).get("workflows") or []
        if any(
            w.get("name") == VALIDATION and w.get("state") == "success"
            for w in workflows
        ):
            return item
    return None


OPERATOR_AUTHORS = frozenset({"rupan", "JEFF7712"})
AGENT_AUTHOR = "homelab-agent"
DEPLOY_AUTHORS = OPERATOR_AUTHORS | {AGENT_AUTHOR}


def verify_request(headers: Any, body: bytes, public_key: bytes, now: int) -> None:
    label = "woodpecker-ci-extensions"
    signature_input = headers.get("Signature-Input", "")
    match = re.fullmatch(
        rf'{label}=(\("@request-target" "content-digest"\)(?:;[a-z]+=(?:"[^"\\]*"|[0-9]+))+)',
        signature_input,
    )
    if not match:
        raise ValueError("Unsupported signature parameters")
    parameters = match[1]
    created = re.search(r";created=([0-9]+)(?:;|$)", parameters)
    if not created or not -5 <= now - int(created[1]) <= 60:
        raise ValueError("Expired signature")
    digest = (
        "sha-256=:" + base64.b64encode(hashlib.sha256(body).digest()).decode() + ":"
    )
    if headers.get("Content-Digest") != digest:
        raise ValueError("Invalid content digest")
    signature = re.fullmatch(
        rf"{label}=:([A-Za-z0-9+/=]+):", headers.get("Signature", "")
    )
    if not signature:
        raise ValueError("Missing signature")
    key = serialization.load_pem_public_key(public_key)
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("Expected Ed25519 key")
    signed = f'"@request-target": /config\n"content-digest": {digest}\n"@signature-params": {parameters}'
    key.verify(base64.b64decode(signature[1], validate=True), signed.encode())


def grant_approved(digest: str) -> bool:
    """Whether the approvals service holds a passkey grant for this digest.

    Any failure to ask counts as no grant, so an unreachable dashboard holds
    the deployment rather than admitting it.
    """
    try:
        with urllib.request.urlopen(f"{GRANTS_URL}/{digest}", timeout=5) as response:
            return json.load(response).get("approved") is True
    except Exception:
        return False


def api(url: str, token: str) -> Any:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def find_reusable_validation(
    request: dict[str, Any],
    catalog: dict[str, Any],
    api_token: str = "",
    now: int | None = None,
    pipelines: list[dict[str, Any]] | None = None,
    pr_getter: Any | None = None,
    policy_start_time: int = 0,
) -> dict[str, Any] | None:
    pipeline = request.get("pipeline", {})
    if pipeline.get("event") != "pull_request":
        return None
    if pipeline.get("from_fork"):
        return None
    commit = pipeline.get("commit")
    if not commit or len(commit) != 40:
        return None

    ref = pipeline.get("ref", "")
    match = re.match(r"refs/pull/(\d+)/head", ref)
    if not match:
        return None
    pr_number = match.group(1)

    try:
        if pr_getter is not None:
            pr_data = pr_getter(pr_number)
        else:
            credentials = request.get("netrc", {})
            if not credentials.get("password"):
                return None
            pr_data = api(
                f"https://git.rupan.dev/api/v1/repos/JEFF7712/homelab/pulls/{pr_number}",
                credentials["password"],
            )
        if pr_data.get("state") != "open":
            return None
        if pr_data.get("base", {}).get("ref") != "main":
            return None
        if pr_data.get("head", {}).get("sha") != commit:
            return None
    except Exception:
        return None

    now_ts = now if now is not None else int(time.time())
    if pipelines is None:
        if not api_token:
            return None
        try:
            pipelines = api(
                "http://127.0.0.1:8000/api/repos/1/pipelines?per_page=50",
                api_token,
            )
        except Exception:
            return None

    if pipelines is None:
        return None

    for candidate in pipelines:
        if candidate.get("commit") != commit:
            continue
        if candidate.get("id") == pipeline.get("id"):
            continue
        if candidate.get("from_fork"):
            continue
        if candidate.get("event") not in {"push", "pull_request", "manual"}:
            continue
        created = candidate.get("created", 0)
        if policy_start_time and created < policy_start_time:
            continue
        status = candidate.get("status")
        if status == "success":
            finished = candidate.get("finished", 0)
            if now_ts - finished <= 86400:
                return candidate
        elif status in {"pending", "running"}:
            if now_ts - created <= 7200:
                return candidate

    return None


# Scheduled operations by Woodpecker cron name, from config/ci/schedules.json.
# Agents own that file; the policy runs only read-only scheduled operations and
# mutations the catalog grants to agents (scheduled_target_allowed), so a
# schedule never runs an operator-only operation. A schedule that outlives its
# interval queues behind itself and every queued operation then fails the
# current-main check, so an overlapping run reports a schedule-overlap
# workflow instead of queueing more work. It passes while the earlier run is
# only slow: that run does the work, and a red skip every 15 minutes (about
# 80% of schedule runs from 2026-12-16 to 21) hid the failures that needed
# someone. It fails, and the repository monitor alerts, once the earlier run
# has been active for STUCK_SCHEDULE_SECONDS.
SCHEDULES_PATH = Path(__file__).resolve().parents[2] / "config/ci/schedules.json"


def load_schedules(path: Path = SCHEDULES_PATH) -> dict[str, tuple[str, ...]]:
    schedules = json.loads(path.read_text())["schedules"]
    return {name: tuple(entry["operations"]) for name, entry in schedules.items()}


SCHEDULES = load_schedules()


def scheduled_target_allowed(operation: dict[str, Any]) -> bool:
    """A schedule may run read-only operations and agent-granted mutations."""
    return not operation["mutation"] or bool(operation.get("agent"))


# A schedule run still marked running this long after creation lost its
# job: an agent restart kills the container but Woodpecker never closes the
# pipeline. Counting it as an overlap failed every promote run after
# pipeline #19804 was stranded by the homelab-04 switch on 2026-11-21.
STRANDED_SCHEDULE_SECONDS = 6 * 3600
# Four intervals of the fastest schedule: an active run this old is stuck,
# not slow.
STUCK_SCHEDULE_SECONDS = 3600
# A red main commit was revalidated by every schedule run: four full
# validations an hour on the sandbox tier, each failing the same test, which
# held a sandbox slot ten minutes in fifteen and queued agents' PRs behind
# them (2026-11-21). Schedules now retry a failed commit hourly, so a flaky
# failure still heals and a real one costs one validation an hour.
FAILED_VALIDATION_RETRY = 3600
# Scheduled work that runs whatever main's validation says: the watchdog
# reports missing or stuck validation, and cache-publish keeps the Nix cache
# that every validation substitutes from warm, so gating either on main
# hides or prolongs the outage it serves.
UNGATED_SCHEDULED = ("webhook-watchdog", "cache-publish")


# Main's pipelines a schedule reads, newest first: up to this many pages of 50
# from the last day, which holds about 200 (four promote and two maintenance
# runs an hour plus merges).
MAIN_PIPELINE_PAGES = 6


def main_pipelines(get: Callable[[str], Any], now: int) -> list[dict[str, Any]]:
    """Main's push, manual and cron pipelines from the last 24 hours.

    schedule_state looks for main's validation of the current commit here.
    The 50 newest pipelines of any branch hid it behind 52 Renovate pipelines
    on 2026-12-22, so fleet-reboot queued its own full validation behind them
    and ran 74 minutes late, after its reboot window.
    """
    after = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 86400))
    pipelines: list[dict[str, Any]] = []
    for page in range(1, MAIN_PIPELINE_PAGES + 1):
        batch = get(
            "http://127.0.0.1:8000/api/repos/1/pipelines?branch=main"
            f"&event=push,manual,cron&after={after}&perPage=50&page={page}"
        )
        pipelines += batch
        if len(batch) < 50:
            break
    return pipelines


def schedule_state(
    request: dict[str, Any],
    pipelines: list[dict[str, Any]],
    details: Any,
    now: int,
) -> tuple[bool, str]:
    """(overlap, main validation) for a cron request on the current main commit.

    Overlap: another run of the same schedule (Woodpecker records the cron
    name as the sender) is still pending or running, unless it was created
    more than STRANDED_SCHEDULE_SECONDS ago. Main validation is
    "validated" when a push, manual, or cron pipeline already passed
    validation-v2 for this commit within 24 hours, "validating" when one is
    still running it, "failed" when one failed it within the retry interval,
    and "none" otherwise.
    """
    pipeline = request["pipeline"]
    name, commit = pipeline.get("cron"), pipeline.get("commit")
    overlap = any(
        item.get("event") == "cron"
        and item.get("sender") == name
        and item.get("status") in {"pending", "running"}
        and item.get("number") != pipeline.get("number")
        and now - item.get("created", 0) <= STRANDED_SCHEDULE_SECONDS
        for item in pipelines
    )
    state = "none"
    for item in pipelines:
        if (
            item.get("commit") != commit
            or item.get("event") not in {"push", "manual", "cron"}
            or item.get("branch") != "main"
            or now - item.get("created", 0) > 86400
            or item.get("number") == pipeline.get("number")
        ):
            continue
        workflows = details(item["number"]).get("workflows") or []
        states = {w.get("state") for w in workflows if w.get("name") == VALIDATION}
        if "success" in states:
            return overlap, "validated"
        if states & {"pending", "running"} and item.get("status") in {
            "pending",
            "running",
        }:
            state = "validating"
        elif (
            "failure" in states
            and state == "none"
            and now - (item.get("finished") or item.get("created", 0))
            <= FAILED_VALIDATION_RETRY
        ):
            state = "failed"
    return overlap, state


def schedule_stuck(
    request: dict[str, Any], pipelines: list[dict[str, Any]], now: int
) -> bool:
    """Whether the overlapping earlier run has been active STUCK_SCHEDULE_SECONDS,
    short of STRANDED_SCHEDULE_SECONDS, after which it no longer overlaps."""
    pipeline = request["pipeline"]
    return any(
        item.get("event") == "cron"
        and item.get("sender") == pipeline.get("cron")
        and item.get("status") in {"pending", "running"}
        and item.get("number") != pipeline.get("number")
        and STUCK_SCHEDULE_SECONDS
        <= now - item.get("created", 0)
        <= STRANDED_SCHEDULE_SECONDS
        for item in pipelines
    )


def defers_to_branch_push(pipeline: dict[str, Any], pull: dict[str, Any]) -> bool:
    """A same-repository PR is validated by its branch push pipeline.

    Forgejo sends both events for every PR commit, and the branch push
    reports the same required status on the same commit, so validating the
    PR event again only doubles sandbox load. Forks never get a branch push
    here and always validate in the PR pipeline.
    """
    return (
        not pipeline.get("from_fork")
        and pull.get("state") == "open"
        and pull.get("base", {}).get("ref") == "main"
        and pull.get("head", {}).get("sha") == pipeline.get("commit")
        and pull.get("head", {}).get("repo", {}).get("full_name") == "JEFF7712/homelab"
    )


REGISTRY_LOCK_PATHS = frozenset(
    {"registry/images.inventory.json", "registry/images.lock.json"}
)


def push_changed_files(
    request: dict[str, Any], mirror: SourceMirror | None = None
) -> tuple[str, ...] | None:
    """Complete first-parent diff; missing mirror evidence forces the full gate.

    Compare APIs may truncate file lists or report only a rename's destination.
    Scope validation from exact Git trees instead of those display-oriented lists.
    """
    if mirror is None:
        return None
    return mirror.push_changes(
        request["pipeline"].get("commit", ""), request.get("netrc", {})
    )


class SourceMirror:
    """Blobless mirror for diffing a branch push against its merge base.

    Validation clones are shallow and credential-free, so a sandbox step
    cannot see where a branch left main. Without that, a new branch has no
    usable range and a branch updated from main reports main's changes as
    its own, and both fall back to the full gate. The policy already holds
    the clone credentials, so it computes the branch's own changes here.
    """

    def __init__(
        self, path: Path, remote: str = REPOSITORY_URL, timeout: float = 20
    ) -> None:
        self.path = path
        self.remote = remote
        self.timeout = timeout
        self.lock = threading.Lock()

    def git(self, *args: str, env: dict[str, str] | None = None) -> bytes:
        return subprocess.run(
            ["git", "-C", str(self.path), *args],
            check=True,
            capture_output=True,
            timeout=self.timeout,
            env={**os.environ, "HOME": str(self.path), **(env or {})},
        ).stdout

    def branch_changes(
        self, commit: str, credentials: dict[str, Any]
    ) -> tuple[str, ...] | None:
        """Paths commit changes since its merge base with main, or None."""
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            return None
        if not self.lock.acquire(timeout=self.timeout):
            return None
        try:
            if not (self.path / "HEAD").exists():
                self.path.mkdir(parents=True, exist_ok=True)
                subprocess.run(
                    ["git", "init", "--quiet", "--bare", str(self.path)],
                    check=True,
                    capture_output=True,
                    timeout=self.timeout,
                )
            auth = base64.b64encode(
                f"{credentials.get('login', '')}:{credentials.get('password', '')}".encode()
            ).decode()
            self.git(
                "fetch",
                "--quiet",
                "--no-tags",
                "--filter=blob:none",
                self.remote,
                "+refs/heads/main:refs/heads/main",
                commit,
                env={
                    "GIT_TERMINAL_PROMPT": "0",
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "http.extraHeader",
                    "GIT_CONFIG_VALUE_0": f"Authorization: Basic {auth}",
                },
            )
            base = self.git("merge-base", "refs/heads/main", commit).decode().strip()
            changes = self.git(
                "diff", "--name-only", "--no-renames", "-z", base, commit
            )
        except (OSError, subprocess.SubprocessError):
            return None
        finally:
            self.lock.release()
        return tuple(os.fsdecode(path) for path in changes.split(b"\0") if path)

    def contains_main(self, commit: str) -> tuple[str, str] | None:
        """(tree, main tip) when commit contains main, after branch_changes."""
        try:
            with self.lock:
                main = self.git("rev-parse", "refs/heads/main").decode().strip()
                self.git("merge-base", "--is-ancestor", main, commit)
                tree = self.git("rev-parse", commit + "^{tree}").decode().strip()
        except (OSError, subprocess.SubprocessError):
            return None
        return tree, main

    def merge_identity(self, commit: str) -> tuple[str, str] | None:
        """(tree, first parent) of a main commit, after push_changes."""
        try:
            with self.lock:
                tree = self.git("rev-parse", commit + "^{tree}").decode().strip()
                parent = self.git("rev-parse", commit + "^1").decode().strip()
        except (OSError, subprocess.SubprocessError):
            return None
        return tree, parent

    def independent_head(self, commit: str) -> str | None:
        """The branch head of a merge whose two sides are independent.

        Independence is the merge policy's freshness rule
        (scripts/verifier/freshness.py) between the merge base and each
        parent: the head merged without revalidation because main's newer
        changes could not interact with it. Call after push_changes; anything
        unreadable counts as dependent.
        """
        no_fetch = {"GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"}

        def reader(revision: str) -> Callable[[str], str | None]:
            def read(path: str) -> str | None:
                try:
                    return self.git("show", f"{revision}:{path}", env=no_fetch).decode()
                except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
                    return None

            return read

        try:
            with self.lock:
                parents = self.git("rev-list", "--parents", "-n", "1", commit).split()
                if len(parents) != 3:
                    return None
                main, head = (item.decode() for item in parents[1:])
                base = self.git("merge-base", main, head).decode().strip()
                sides = {}
                for name, target in (("branch", head), ("main", main)):
                    out = self.git(
                        "diff", "--name-only", "--no-renames", "-z", base, target
                    )
                    sides[name] = [os.fsdecode(p) for p in out.split(b"\0") if p]
                reasons = overlap(
                    sides["branch"],
                    sides["main"],
                    narrowed(sides["branch"], reader(base), reader(head)),
                    narrowed(sides["main"], reader(base), reader(main)),
                )
        except (OSError, subprocess.SubprocessError):
            return None
        return None if reasons else head

    def push_changes(
        self, commit: str, credentials: dict[str, Any]
    ) -> tuple[str, ...] | None:
        if self.branch_changes(commit, credentials) is None:
            return None
        try:
            with self.lock:
                changes = self.git(
                    "diff", "--name-only", "--no-renames", "-z", commit + "^", commit
                )
            return tuple(os.fsdecode(path) for path in changes.split(b"\0") if path)
        except (OSError, subprocess.SubprocessError):
            return None

    def deployment_changes(
        self, before: str, after: str, credentials: dict[str, Any]
    ) -> tuple[str, ...] | None:
        if (
            not re.fullmatch(r"[0-9a-f]{40}", before)
            or self.branch_changes(after, credentials) is None
        ):
            return None
        try:
            with self.lock:
                self.git("merge-base", "--is-ancestor", before, after)
                changes = self.git(
                    "diff", "--name-only", "--no-renames", "-z", before, after
                )
            return tuple(os.fsdecode(path) for path in changes.split(b"\0") if path)
        except (OSError, subprocess.SubprocessError):
            return None

    def authority_changes(
        self,
        commit: str,
        credentials: dict[str, Any],
        baseline: dict[str, str],
        paths: tuple[str, ...],
        host: bool,
    ) -> tuple[list[str], str]:
        if self.branch_changes(commit, credentials) is None:
            raise HumanApprovalRequired("cannot verify deployed authorization baseline")
        with self.lock:
            tree = self.git("ls-tree", "-r", "-z", commit)
        candidate = {}
        for entry in tree.split(b"\0"):
            if not entry:
                continue
            metadata, name = entry.split(b"\t", 1)
            mode, _, digest = metadata.decode().split()
            candidate[os.fsdecode(name)] = mode + " " + digest
        changes = changed_authority(baseline, candidate, paths)
        for path in baseline.keys() | candidate.keys():
            if (
                not host
                or not path.endswith(".nix")
                or path in changes
                or baseline.get(path) == candidate.get(path)
            ):
                continue
            texts = []
            for identity in (baseline.get(path), candidate.get(path)):
                if identity is None:
                    texts.append("")
                    continue
                digest = identity.split()[1]
                try:
                    blob = api(
                        f"https://git.rupan.dev/api/v1/repos/JEFF7712/homelab/git/blobs/{digest}",
                        credentials["password"],
                    )
                    texts.append(base64.b64decode(blob["content"]).decode())
                except Exception as error:
                    raise HumanApprovalRequired(
                        f"cannot read {path} to compare authorization"
                    ) from error
            if nix_authority_change(*texts):
                changes.append(path)
        return sorted(changes), authority_digest(changes, candidate)


class StaleMainPush(ValueError):
    pass


class StaleDeployment(ValueError):
    pass


class HumanApprovalRequired(ValueError):
    pass


def configuration(
    request: dict[str, Any],
    operations: dict[str, Any],
    parent: dict[str, Any] | None = None,
    current: str = "",
    now: int | None = None,
    reusable: dict[str, Any] | None = None,
    merge_base: str = "",
    changed_files: tuple[str, ...] | None = None,
    schedule_overlap: bool = False,
    schedule_stuck: bool = False,
    main_validation: str = "none",
    branch_files: tuple[str, ...] | None = None,
    authority_changes: list[str] | None = None,
    authority_grant: str = "",
    source_compatible: bool = False,
    held_targets: dict[str, list[str]] | None = None,
    main_backstop: bool = False,
    branch_validation: dict[str, Any] | None = None,
    independent_validation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    repo, pipeline = request["repo"], request["pipeline"]
    if (
        repo["id"] != 1
        or repo.get("owner", repo.get("namespace")) != "JEFF7712"
        or repo["name"] != "homelab"
    ):
        raise ValueError("Repository is not authorized")
    if pipeline.get("variables"):
        raise ValueError("Pipeline variable overrides are prohibited")
    event = pipeline["event"]
    if event not in {
        "push",
        "pull_request",
        "pull_request_closed",
        "pull_request_metadata",
        "tag",
        "release",
        "manual",
        "deployment",
        "cron",
    }:
        raise ValueError("Unsupported event")
    if event in {"pull_request_closed", "pull_request_metadata"}:
        return {
            "configs": [
                {
                    "name": "pr-lifecycle.yaml",
                    "data": yaml.safe_dump(
                        {
                            "when": [{"event": event}],
                            "labels": {"tier": "sandbox", "type": "docker"},
                            "steps": [
                                {
                                    "name": "pr-lifecycle",
                                    "image": IMAGE,
                                    "commands": ["true"],
                                }
                            ],
                        },
                        sort_keys=False,
                    ),
                }
            ],
        }
    main = pipeline.get("ref") == "refs/heads/main" and not pipeline.get("from_fork")
    if main and event == "push" and current and current != pipeline.get("commit"):
        # Woodpecker cancels every other running push pipeline on main when
        # one starts, so a restart of an older main pipeline (or a late
        # webhook for a superseded merge) would kill the current tip's run.
        # Rejecting the config stops it before it starts.
        raise StaleMainPush("Main has moved past this commit; run the current main")
    configs: list[dict[str, str]] = []

    def add(name: str, workflow: dict[str, Any]) -> None:
        configs.append(
            {"name": name + ".yaml", "data": yaml.safe_dump(workflow, sort_keys=False)}
        )

    def operation_workflow(
        target: str, parent_number: str, depends_on: list[str] | None = None
    ) -> None:
        operation = operations[target]
        environment = dict(operation["environment"], NIX_CONFIG=NIX_CONFIG)
        environment.update(
            CI_OPERATION_PARENT=parent_number,
            CI_DEFAULT_BRANCH="main",
            CI_OPERATION=target,
            CI_OPERATION_OPERATOR="1"
            if pipeline.get("author") in OPERATOR_AUTHORS and event == "deployment"
            else "0",
        )
        # Operations serialize on the resource they act on (the catalog
        # group), so unrelated work runs in parallel. Scheduled read-only
        # work shares one group, so maintenance never holds more than one
        # trusted slot or queues an operator's plan behind it. Woodpecker
        # ignores this concurrency setting; mutations are serialized by the
        # group lock operation.py takes from scripts/ci/oplock.py.
        if event == "cron" and not operation["mutation"]:
            group = "scheduled-read-only"
        else:
            group = "resource-" + operation["group"]
        workflow: dict[str, Any] = {
            "when": [{"event": event}],
            "labels": {
                "tier": "deploy" if operation["mutation"] else "trusted",
                "type": "docker",
            },
            "concurrency": {"group": group, "limit": 1},
            "steps": [
                {
                    "name": target,
                    "image": IMAGE,
                    "environment": environment,
                    "commands": [
                        BUILD_USERS,
                        f"nix develop ./flake#ops -c python -m scripts.ci.operation {target}",
                    ],
                }
            ],
        }
        if depends_on:
            workflow["depends_on"] = depends_on
        add(target, workflow)

    if event != "deployment":
        if reusable is not None and event == "pull_request":
            add(
                "pr-validation-reused",
                {
                    "when": [{"event": "pull_request"}],
                    "labels": {"tier": "sandbox", "type": "docker"},
                    "steps": [
                        {
                            "name": "pr-validation-reused",
                            "image": IMAGE,
                            "commands": [
                                f"echo 'Reusing validation from pipeline #{reusable.get('number', 'unknown')}'"
                            ],
                        }
                    ],
                },
            )
            return {"configs": configs}

        if event == "cron" and schedule_overlap:
            commands = (
                [
                    "echo 'The previous run of this schedule has been active for"
                    f" over {STUCK_SCHEDULE_SECONDS // 60} minutes; it is stuck' >&2",
                    "exit 1",
                ]
                if schedule_stuck
                else [
                    "echo 'The previous run of this schedule is still"
                    " active; this run skips and the next one proceeds'",
                ]
            )
            add(
                "schedule-overlap",
                {
                    "when": [{"event": "cron"}],
                    "labels": {"tier": "sandbox", "type": "docker"},
                    "steps": [
                        {
                            "name": "schedule-overlap",
                            "image": IMAGE,
                            "commands": commands,
                        }
                    ],
                },
            )
            return {"configs": configs}
        reuse_main_validation = event == "cron" and main_validation == "validated"
        # Main's own validation of this commit is still running: a second
        # full validation would only compete with it for sandbox slots and
        # memory, so gated scheduled work waits for the next run.
        defer_to_main_validation = event == "cron" and main_validation == "validating"
        # Main's validation of this commit failed within the retry interval:
        # revalidating it would fail the same way, so gated work waits too.
        skip_failed_main = event == "cron" and main_validation == "failed"
        validation_env = {
            "NIX_CONFIG": NIX_CONFIG,
            "CI_LINT_EXTERNAL": "1",
            "TF_PLUGIN_CACHE_DIR": "/tmp/tofu-plugin-cache",
            # The flake lane copies the tree while Python lanes run; a .pyc
            # temp file vanishing mid-copy fails the gate (pipeline #3089).
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if event in {"cron", "tag"}:
            validation_env["CI_FULL_VALIDATION"] = "1"
        if event == "pull_request" and merge_base:
            validation_env["CI_MERGE_BASE"] = merge_base
        scope_files = changed_files if main else branch_files
        if (
            event == "push"
            and scope_files is not None
            and len(scope_files) <= SCOPE_FILES_LIMIT
        ):
            validation_env["CI_SCOPE_FILES"] = json.dumps(list(scope_files))
        if event == "push" and not main and main_backstop:
            # The branch contains main, so its merge can change nothing
            # else: validate as main would and let main reuse the result.
            validation_env["CI_MAIN_BACKSTOP"] = "1"

        if event == "push" and main and branch_validation is not None:
            add(
                VALIDATION,
                {
                    "when": [{"event": event}],
                    "labels": {"tier": "sandbox", "type": "docker"},
                    "steps": [
                        {
                            "name": VALIDATION,
                            "image": IMAGE,
                            "commands": [
                                "echo "
                                + shlex.quote(
                                    "Reusing validation of the same tree from pipeline"
                                    f" #{branch_validation.get('number')}"
                                    f" ({branch_validation.get('commit')})"
                                )
                            ],
                        }
                    ],
                },
            )
        elif event == "push" and main and independent_validation is not None:
            # The branch head passed validation and main's newer changes are
            # independent of it, so deployment may start from that result.
            # main-backstop still validates the merged tree: nothing gates on
            # it, and a failure turns main red and alerts.
            add(
                VALIDATION,
                {
                    "when": [{"event": event}],
                    "labels": {"tier": "sandbox", "type": "docker"},
                    "steps": [
                        {
                            "name": VALIDATION,
                            "image": IMAGE,
                            "commands": [
                                "echo "
                                + shlex.quote(
                                    "Reusing validation of the independent branch head"
                                    f" from pipeline #{independent_validation.get('number')}"
                                    f" ({independent_validation.get('commit')});"
                                    f" {BACKSTOP} validates the merged tree"
                                )
                            ],
                        }
                    ],
                },
            )
            add(
                BACKSTOP,
                {
                    "when": [{"event": event}],
                    "labels": {"tier": "sandbox", "type": "docker"},
                    "steps": [
                        {
                            "name": BACKSTOP,
                            "image": IMAGE,
                            "environment": validation_env,
                            "commands": [BUILD_USERS, VALIDATION_COMMAND],
                        }
                    ],
                },
            )
        elif not (
            reuse_main_validation or defer_to_main_validation or skip_failed_main
        ):
            add(
                VALIDATION,
                {
                    "when": [{"event": event}],
                    "labels": {"tier": "sandbox", "type": "docker"},
                    "steps": [
                        {
                            "name": VALIDATION,
                            "image": IMAGE,
                            "environment": validation_env,
                            "commands": [BUILD_USERS, VALIDATION_COMMAND],
                        }
                    ],
                },
            )
        if main and current == pipeline.get("commit"):
            if event == "push":
                # Only the plans that apply operations consume run here.
                for target in [
                    "opnsense-plan",
                    "cloudflare-plan",
                    "cloudflare-access-plan",
                ]:
                    operation_workflow(target, "${CI_PIPELINE_NUMBER}", [VALIDATION])
                # A committed lock asserts its content is in the registry;
                # nothing else fetches it, so the push that changes the lock
                # must import it. An unreadable diff imports anyway: healing
                # a lock that is already right is cheaper than a workload
                # stuck in ImagePullBackOff.
                if changed_files is None or REGISTRY_LOCK_PATHS.intersection(
                    changed_files
                ):
                    operation_workflow(
                        "registry-lock-import", "${CI_PIPELINE_NUMBER}", [VALIDATION]
                    )
            elif event == "cron" and pipeline.get("cron") in SCHEDULES:
                schedule = SCHEDULES[pipeline["cron"]]
                # Main validation of this exact commit already passed, so a
                # schedule reuses it instead of revalidating every run.
                gate = [] if reuse_main_validation else [VALIDATION]
                waiting = defer_to_main_validation or skip_failed_main
                # The watchdog always runs ungated; cache-publish does when
                # this pipeline has no validation of its own to follow.
                for target in UNGATED_SCHEDULED:
                    if target in schedule and (target == "webhook-watchdog" or waiting):
                        operation_workflow(target, "${CI_PIPELINE_NUMBER}", [])
                if waiting:
                    if not configs:
                        name, message = (
                            (
                                "awaiting-main-validation",
                                "Main validation of this commit is still"
                                " running; the next run proceeds",
                            )
                            if defer_to_main_validation
                            else (
                                "main-validation-failed",
                                "Main validation of this commit failed within"
                                f" {FAILED_VALIDATION_RETRY // 60} minutes;"
                                " gated work waits for a fix or the hourly retry",
                            )
                        )
                        add(
                            name,
                            {
                                "when": [{"event": "cron"}],
                                "labels": {"tier": "sandbox", "type": "docker"},
                                "steps": [
                                    {
                                        "name": name,
                                        "image": IMAGE,
                                        "commands": ["echo " + shlex.quote(message)],
                                    }
                                ],
                            },
                        )
                    return {"configs": configs}
                # An operation unpacks its needs' artifacts from this
                # pipeline, so it must start after they finish, and after its
                # prerequisite when the schedule runs that too.
                held = held_targets or {}
                for target in schedule:
                    if target == "webhook-watchdog":
                        continue
                    if not scheduled_target_allowed(operations[target]):
                        # Agents edit the schedules; an operator-only mutation
                        # listed there fails visibly instead of running.
                        add(
                            f"{target}-operator-only",
                            {
                                "when": [{"event": "cron"}],
                                "labels": {"tier": "sandbox", "type": "docker"},
                                "steps": [
                                    {
                                        "name": f"{target}-operator-only",
                                        "image": IMAGE,
                                        "commands": [
                                            "echo "
                                            + shlex.quote(
                                                f"{target} is operator-only and cannot"
                                                " run on a schedule"
                                            )
                                            + " >&2",
                                            "exit 1",
                                        ],
                                    }
                                ],
                            },
                        )
                        continue
                    if target in held:
                        # A host deployment that would activate unapproved
                        # authorization or storage changes waits for the
                        # operator, as an agent deployment would; the rest of
                        # the schedule still runs.
                        reason = "awaiting operator approval: " + ", ".join(
                            held[target][:12]
                        )
                        add(
                            f"{target}-held",
                            {
                                "when": [{"event": "cron"}],
                                "labels": {"tier": "sandbox", "type": "docker"},
                                "steps": [
                                    {
                                        "name": f"{target}-held",
                                        "image": IMAGE,
                                        "commands": [
                                            "echo " + shlex.quote(f"{target} {reason}")
                                        ],
                                    }
                                ],
                            },
                        )
                        continue
                    prerequisite = operations[target]["prerequisite"]
                    ordered = (
                        [prerequisite]
                        if prerequisite in schedule and prerequisite not in held
                        else []
                    )
                    operation_workflow(
                        target,
                        "${CI_PIPELINE_NUMBER}",
                        gate + list(operations[target]["needs"]) + ordered,
                    )
        return {"configs": configs}

    if not main or pipeline.get("author") not in DEPLOY_AUTHORS:
        raise ValueError("Deployment requires an authorized main-branch operator")
    target = pipeline.get("deploy_to", "")
    if target not in operations:
        raise ValueError("Unknown deployment target")
    # Agents deliver broadly, but not changes to the controls that bound them:
    # operator-only catalog entries, and authorization or storage sources the
    # running generation would activate, wait for an approval of their exact
    # content (a grant digest), however the request was authorized.
    if pipeline["author"] == AGENT_AUTHOR and operations[target]["mutation"]:
        if not operations[target].get("agent"):
            raise HumanApprovalRequired("operation changes authority or is destructive")
        if authority_changes is None:
            raise HumanApprovalRequired("cannot verify deployed authorization baseline")
        if authority_changes:
            grant = f" (grant {authority_grant})" if authority_grant else ""
            raise HumanApprovalRequired(
                f"authorization or storage source changed{grant}: "
                + ", ".join(authority_changes[:12])
            )
    if current != pipeline["commit"] and not source_compatible:
        raise StaleDeployment("Operation source must be the current main commit")
    # A parent may still be running: main-backstop does not gate deployment,
    # and validation-v2 must have passed (checked below) either way.
    if (
        not parent
        or parent.get("status") not in {"success", "failure", "running"}
        or parent.get("commit") != pipeline["commit"]
    ):
        raise ValueError("Successful validation of this commit is required")
    if (
        parent.get("event") not in {"push", "manual"}
        or parent.get("ref") != "refs/heads/main"
    ):
        raise ValueError("Parent must be main-branch validation")
    validated = parent.get("finished") or parent.get("created", 0)
    if (now or int(time.time())) - validated > 86400:
        raise ValueError("Validation has expired; run validation again")
    workflows = parent.get("workflows", [])
    if not any(
        w.get("name") in {VALIDATION, VALIDATION + ".yaml"}
        and w.get("state", w.get("status")) == "success"
        for w in workflows
    ):
        raise ValueError(
            "Parent does not contain the current mandatory validation workflow"
        )
    operation_workflow(target, str(parent["number"]))
    return {"configs": configs}


def held_schedule_targets(
    request: dict[str, Any],
    operations: dict[str, Any],
    mirror: Any,
    authority_baseline: dict[str, str] | None,
    grant_lookup: Callable[[str], bool],
) -> dict[str, list[str]]:
    """Scheduled host deployments that must wait, with the changes holding them.

    A cron run skips the agent deployment check, so a scheduled deploy-fleet
    gets the same one: the commit's authorization and storage sources against
    the deployed baseline, unless the operator granted their exact content.
    """
    pipeline = request["pipeline"]
    if pipeline.get("event") != "cron" or pipeline.get("cron") not in SCHEDULES:
        return {}
    held: dict[str, list[str]] = {}
    for target in SCHEDULES[pipeline["cron"]]:
        operation = operations.get(target, {})
        if not (operation.get("mutation") and host_operation(operation)):
            continue
        if mirror is None or authority_baseline is None:
            held[target] = ["cannot verify the deployed authorization baseline"]
            continue
        changes, grant = mirror.authority_changes(
            pipeline.get("commit", ""),
            request.get("netrc", {}),
            authority_baseline,
            protected_paths(target, True),
            True,
        )
        if changes and not grant_lookup(grant):
            held[target] = changes
    return held


def resolve_configuration(
    request: dict[str, Any],
    operations: dict[str, Any],
    applications: tuple[Application, ...],
    development_projects: tuple[DevelopmentProject, ...] = (),
    mirror: SourceMirror | None = None,
    authority_baseline: dict[str, str] | None = None,
    grant_lookup: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    grant_lookup = grant_lookup or grant_approved
    repo = request["repo"]
    if not (
        type(repo.get("id")) is int
        and repo["id"] == 1
        and repo.get("owner", repo.get("namespace")) == "JEFF7712"
        and repo.get("name") == "homelab"
    ):
        try:
            return application_configuration(request, applications)
        except ValueError as err:
            if (
                str(err) == "Application repository is not enrolled"
                and development_projects
            ):
                return development_configuration(request, development_projects)
            raise
    parent = None
    current = ""
    if request["pipeline"]["event"] == "deployment":
        number = int(request["pipeline"]["number"])
        parent = api(
            f"http://127.0.0.1:8000/api/repos/1/pipelines/{number}",
            os.environ["POLICY_API_TOKEN"],
        )
    reusable = None
    merge_base = ""
    changed_files = None
    schedule_overlap = False
    schedule_stuck_run = False
    main_validation = "none"
    if request["pipeline"].get("event") == "cron":
        token = os.environ["POLICY_API_TOKEN"]
        now = int(time.time())
        recent = main_pipelines(lambda url: api(url, token), now)
        schedule_stuck_run = schedule_stuck(request, recent, now)
        schedule_overlap, main_validation = schedule_state(
            request,
            recent,
            lambda number: api(
                f"http://127.0.0.1:8000/api/repos/1/pipelines/{number}", token
            ),
            now,
        )
    if (
        request["pipeline"].get("event") == "push"
        and request["pipeline"].get("ref") == "refs/heads/main"
    ):
        changed_files = push_changed_files(request, mirror)
    branch_files = None
    main_backstop = False
    authority_changes = None
    authority_grant = ""
    if (
        mirror is not None
        and request["pipeline"].get("event") == "push"
        and request["pipeline"].get("ref", "").startswith("refs/heads/")
        and request["pipeline"].get("ref") != "refs/heads/main"
    ):
        branch_files = mirror.branch_changes(
            request["pipeline"].get("commit", ""), request.get("netrc", {})
        )
        if branch_files is not None:
            identity = mirror.contains_main(request["pipeline"].get("commit", ""))
            if identity is not None:
                main_backstop = True
                record_branch_validation(
                    request["pipeline"]["commit"], identity[0], identity[1]
                )
    if (
        request["pipeline"].get("event") == "deployment"
        and request["pipeline"].get("author") == AGENT_AUTHOR
        and operations.get(request["pipeline"].get("deploy_to", ""), {}).get("mutation")
        and mirror is not None
        and authority_baseline is not None
    ):
        target = request["pipeline"]["deploy_to"]
        host = host_operation(operations[target])
        changes, authority_grant = mirror.authority_changes(
            request["pipeline"].get("commit", ""),
            request.get("netrc", {}),
            authority_baseline,
            protected_paths(target, host),
            host,
        )
        authority_changes = [] if changes and grant_lookup(authority_grant) else changes
    held_targets = held_schedule_targets(
        request, operations, mirror, authority_baseline, grant_lookup
    )
    if request["pipeline"].get("ref") == "refs/heads/main":
        credentials = request["netrc"]
        tip = api(
            "https://git.rupan.dev/api/v1/repos/JEFF7712/homelab/branches/main",
            credentials["password"],
        )
        current = tip["commit"]["id"]
    branch_validation = None
    independent_validation = None
    if (
        request["pipeline"].get("event") == "push"
        and request["pipeline"].get("ref") == "refs/heads/main"
        and current == request["pipeline"].get("commit")
        and changed_files is not None
        and mirror is not None
    ):
        identity = mirror.merge_identity(current)
        if identity is not None:
            with BRANCH_VALIDATIONS_LOCK:
                records = dict(BRANCH_VALIDATIONS)
            token = os.environ.get("POLICY_API_TOKEN", "")
            try:
                branch_validation = find_branch_validation(
                    identity[0],
                    identity[1],
                    records,
                    api(
                        "http://127.0.0.1:8000/api/repos/1/pipelines?perPage=50",
                        token,
                    )
                    if token and records
                    else [],
                    lambda number: api(
                        f"http://127.0.0.1:8000/api/repos/1/pipelines/{number}", token
                    ),
                    int(time.time()),
                )
            except Exception:
                branch_validation = None
        if branch_validation is None:
            head = mirror.independent_head(current)
            token = os.environ.get("POLICY_API_TOKEN", "")
            if head is not None and token:
                try:
                    independent_validation = green_branch_push(
                        {head},
                        api(
                            "http://127.0.0.1:8000/api/repos/1/pipelines?perPage=50",
                            token,
                        ),
                        lambda number: api(
                            f"http://127.0.0.1:8000/api/repos/1/pipelines/{number}",
                            token,
                        ),
                        int(time.time()),
                    )
                except Exception:
                    independent_validation = None
    source_compatible = False
    if (
        request["pipeline"].get("event") == "deployment"
        and current != request["pipeline"].get("commit")
        and mirror is not None
    ):
        changes = mirror.deployment_changes(
            request["pipeline"].get("commit", ""), current, request.get("netrc", {})
        )
        if changes is not None:
            routes = json.loads(
                (
                    Path(__file__).resolve().parents[2] / "config/ci/ship-routes.json"
                ).read_text()
            )["routes"]
            source_compatible = compatible_changes(
                changes, request["pipeline"].get("deploy_to", ""), operations, routes
            )
    if request["pipeline"].get("event") == "pull_request":
        reusable = find_reusable_validation(
            request,
            catalog=operations,
            api_token=os.environ.get("POLICY_API_TOKEN", ""),
            now=int(time.time()),
            policy_start_time=START_TIME,
        )
        if reusable is None:
            ref = request["pipeline"].get("ref", "")
            match = re.match(r"refs/pull/(\d+)/head", ref)
            if match and request.get("netrc", {}).get("password"):
                try:
                    pr_info = api(
                        f"https://git.rupan.dev/api/v1/repos/JEFF7712/homelab/pulls/{match.group(1)}",
                        request["netrc"]["password"],
                    )
                    merge_base = pr_info.get("merge_base", "")
                    if defers_to_branch_push(request["pipeline"], pr_info):
                        reusable = {"number": "the branch push"}
                except Exception:
                    pass
    return configuration(
        request,
        operations,
        parent,
        current,
        reusable=reusable,
        merge_base=merge_base,
        changed_files=changed_files,
        schedule_overlap=schedule_overlap,
        schedule_stuck=schedule_stuck_run,
        main_validation=main_validation,
        branch_files=branch_files,
        authority_changes=authority_changes,
        authority_grant=authority_grant,
        source_compatible=source_compatible,
        held_targets=held_targets,
        main_backstop=main_backstop,
        branch_validation=branch_validation,
        independent_validation=independent_validation,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--applications", type=Path, required=True)
    parser.add_argument("--projects", type=Path, required=False, default=None)
    parser.add_argument("--public-key", type=Path, required=True)
    parser.add_argument("--mirror", type=Path, default=None)
    parser.add_argument("--authority-baseline", type=Path)
    args = parser.parse_args()
    catalog = json.loads(args.catalog.read_text())
    applications = load_catalog(args.applications)
    projects_path = args.projects
    if projects_path is None:
        candidate = args.applications.with_name("projects.json")
        if candidate.is_file():
            projects_path = candidate
    development_projects = (
        load_development_projects(projects_path)
        if projects_path and projects_path.is_file()
        else ()
    )
    key = args.public_key.read_bytes()
    mirror = SourceMirror(args.mirror) if args.mirror else None
    # Without the deployed baseline, agent mutations fail closed above.
    authority_baseline = (
        json.loads(args.authority_baseline.read_text())
        if args.authority_baseline
        else None
    )

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/config":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1048576:
                    raise ValueError("Invalid request size")
                body = self.rfile.read(length)
                verify_request(self.headers, body, key, int(time.time()))
                request = json.loads(body)
                result = resolve_configuration(
                    request,
                    catalog,
                    applications,
                    development_projects,
                    mirror,
                    authority_baseline,
                )
            except HumanApprovalRequired as error:
                self.send_error(403, f"{APPROVAL_REQUIRED}: {error}")
                return
            except StaleMainPush as error:
                self.send_error(409, str(error))
                return
            except StaleDeployment as error:
                self.send_error(409, str(error))
                return
            except Exception:
                # Never include a request body, netrc, or API exception in responses or logs.
                self.send_error(403, "CI policy rejected request")
                return
            encoded = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    ThreadingHTTPServer(("127.0.0.1", 8010), Handler).serve_forever()


if __name__ == "__main__":
    main()
