"""Deliver the current branch end to end: push, PR, required CI, merge,
routed deployment operations, promotion follow-ups, and Flux convergence.

Every wait blocks on the Forgejo and Woodpecker APIs with bounded polling and
prints only state transitions, so agents never hand-roll sleep loops. Pure
selection logic is separate from I/O for testing.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scripts.ci.deployment_risk import APPROVAL_REQUIRED, authority_digest
from scripts.verifier.freshness import OUTDATED, narrowed, overlap

ROOT = Path(__file__).resolve().parents[2]
OWNER_REPO = "JEFF7712/homelab"
REQUIRED_CONTEXT = "ci/woodpecker/validation-v2"
POLICY_CONTEXT = "policy/merge"
POLICY_OPERATOR = "rupan"
POLICY_REPAIRS = 3
POLICY_SETTLE_SECONDS = 120
WOODPECKER = "http://ci.internal:8000"
WOODPECKER_REPO = 1
APPROVALS = "http://ci.internal:8020"
AGENT_REMOTE = "git-agent:JEFF7712/homelab.git"
PATCH_BEGIN = "----- BEGIN PROMOTION PATCH"
PATCH_END = "----- END PROMOTION PATCH -----"
POLL_SECONDS = 5
# Outage, log-storage, and mergeability retries keep their original window.
RETRY_SECONDS = 15
# A PR head that has no Woodpecker pipeline at all after this long lost its
# forge webhook; reopening the PR resends the event, at most this many times.
LOST_EVENT_SECONDS = 240
LOST_EVENT_NUDGES = 2
SUPERSEDED = "Operation source must be the current main commit"
TERMINAL_FAILURES = {"failure", "error", "killed", "declined"}
GRANT_PATTERN = re.compile(r"\(grant ([0-9a-f]{64})\): ([^<\n]*)")
ALREADY_COMPLETED = "Operation already completed for this validation"
NETWORK_RETRIES = 20
UNAUTHORIZED_RETRIES = 3
# One ship at a time holds the merge lease from its final freshness check to
# its merge, so main cannot move under a revalidation. The lease is a branch
# holding one parentless commit that names the holder and its expiry; pushes
# compare and swap its commit, so creating, renewing, taking over an expired
# lease and releasing are atomic on the server.
LEASE_BRANCH = "ship/merge-lease"
LEASE_REF = f"refs/heads/{LEASE_BRANCH}"
LEASE_TTL_SECONDS = 300
LEASE_RENEW_SECONDS = 60
LEASE_POLL_SECONDS = 10


class ShipError(RuntimeError):
    pass


class LeaseLost(ShipError):
    pass


def lease_message(holder: str, expires: float) -> str:
    # [skip ci]: the lease branch is not source and must not start pipelines.
    return (
        "just ship merge lease [skip ci]\n\n"
        + json.dumps({"holder": holder, "expires": int(expires)})
        + "\n"
    )


def parse_lease(message: str) -> tuple[str, int] | None:
    """(holder, expiry) of a lease message; None when no line carries one."""
    for line in reversed(message.splitlines()):
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if isinstance(payload, dict) and isinstance(payload.get("expires"), int):
            return str(payload.get("holder", "unknown")), payload["expires"]
    return None


def lease_holder(message: str, now: float) -> str | None:
    """Who holds an unexpired lease; None once it expired or is unreadable."""
    lease = parse_lease(message)
    return lease[0] if lease and lease[1] > now else None


@dataclass(frozen=True)
class Route:
    name: str
    paths: tuple[str, ...]
    operations: tuple[str, ...]
    auto: bool


@dataclass
class Plan:
    run: list[str] = field(default_factory=list)
    held: dict[str, list[str]] = field(default_factory=dict)


def load_routes(path: Path = ROOT / "config/ci/ship-routes.json") -> list[Route]:
    data = json.loads(path.read_text())
    return [
        Route(
            item["name"],
            tuple(item["paths"]),
            tuple(item["operations"]),
            bool(item["auto"]),
        )
        for item in data["routes"]
    ]


def plan_operations(
    changed: list[str], routes: list[Route], deploy: str, catalog: dict[str, Any]
) -> Plan:
    """Select deployment operations for changed paths.

    `auto` runs routes marked auto and holds the rest. `none` runs nothing.
    Anything else is an explicit comma-separated operation list, which runs
    exactly those operations (plus catalog prerequisites) in order.
    """
    plan = Plan()

    def add(operation: str) -> None:
        if operation not in catalog:
            raise ShipError(f"Unknown operation {operation!r}")
        prerequisite = catalog[operation].get("prerequisite")
        if prerequisite and prerequisite not in plan.run:
            add(prerequisite)
        if operation not in plan.run:
            plan.run.append(operation)

    if deploy == "none":
        return plan
    if deploy != "auto":
        for operation in filter(None, (item.strip() for item in deploy.split(","))):
            add(operation)
        return plan
    matched = [
        route
        for route in routes
        if any(path.startswith(route.paths) for path in changed)
    ]
    fleet = next((route for route in matched if route.name == "fleet"), None)
    ci_host = next((route for route in matched if route.name == "ci-host"), None)
    if fleet is not None and ci_host is not None:
        fleet_paths = [path for path in changed if path.startswith(fleet.paths)]
        redundant = (
            fleet
            if all(path.startswith(ci_host.paths) for path in fleet_paths)
            else ci_host
        )
        matched.remove(redundant)
    for route in matched:
        if route.auto:
            for operation in route.operations:
                add(operation)
        else:
            plan.held[route.name] = list(route.operations)
    return plan


def kustomizations_for(
    changed: list[str], kustomizations: list[dict[str, Any]]
) -> list[str]:
    """Flux Kustomizations whose path contains a changed file."""
    names = []
    for item in kustomizations:
        path = item.get("spec", {}).get("path", "").removeprefix("./").rstrip("/")
        if path and any(name.startswith(path + "/") for name in changed):
            names.append(item["metadata"]["name"])
    return sorted(names)


def applied_revision(item: dict[str, Any]) -> str:
    revision = item.get("status", {}).get("lastAppliedRevision", "")
    match = re.search(r"[0-9a-f]{40}", revision)
    return match[0] if match else ""


def kustomization_state(
    item: dict[str, Any], includes: Callable[[str], bool]
) -> tuple[bool, str]:
    """Ready once the applied revision includes the shipped commit."""
    status = item.get("status", {})
    ready = next(
        (c for c in status.get("conditions", []) if c.get("type") == "Ready"), {}
    )
    revision = applied_revision(item)
    if revision and includes(revision) and ready.get("status") == "True":
        return True, "ready"
    return False, ready.get("message", "waiting for reconciliation")[:300]


def latest_status(
    statuses: list[dict[str, Any]], context: str = REQUIRED_CONTEXT
) -> dict[str, Any]:
    matches = [s for s in statuses if s.get("context") == context]
    if not matches:
        return {}
    return max(matches, key=lambda s: (s.get("updated_at", ""), s.get("id", 0)))


def required_status(
    statuses: list[dict[str, Any]], context: str = REQUIRED_CONTEXT
) -> str:
    return str(latest_status(statuses, context).get("status", "missing"))


VALIDATION_EVENTS = frozenset({"push", "pull_request", "manual"})


KILLED_STATES = frozenset({"killed", "canceled"})


def killed_run(pipeline: dict[str, Any], workflows: list[dict[str, Any]]) -> bool:
    """Whether the run stopped only because it was cancelled from outside.

    Woodpecker can mark a run "failure" when its steps were killed, so a
    failed run counts as a kill when every step that did not pass was killed.
    """
    status = pipeline.get("status")
    if status in KILLED_STATES:
        return True
    if status not in {"failure", "error"}:
        return False
    unfinished = [
        step
        for workflow in workflows
        for step in workflow.get("children") or []
        if step.get("state") not in {"success", "skipped"}
    ]
    return bool(unfinished) and all(
        step.get("state") in KILLED_STATES for step in unfinished
    )


# The CI policy's non-gating validation of a merged tree whose validation-v2
# reused an independent branch head (scripts/ci/policy.py BACKSTOP).
BACKSTOP = "main-backstop"
VALIDATIONS = {"validation-v2", "validation-v2.yaml"}


def workflow_state(workflow: dict[str, Any]) -> str:
    return str(workflow.get("state", workflow.get("status", "")))


def backstop_failed(workflows: list[dict[str, Any]]) -> bool:
    return any(
        w.get("name") in {BACKSTOP, BACKSTOP + ".yaml"}
        and workflow_state(w) in {"failure", "error", "killed"}
        for w in workflows
    )


def deployable_before_backstop(workflows: list[dict[str, Any]]) -> bool:
    """Whether only the non-gating backstop is still running.

    The deployment policy accepts a running parent whose validation-v2
    passed; every other workflow must have finished, because operations
    unpack their plans' artifacts from the parent.
    """
    names = {w.get("name") for w in workflows}
    return (
        bool(names & {BACKSTOP, BACKSTOP + ".yaml"})
        and any(
            w.get("name") in VALIDATIONS and workflow_state(w) == "success"
            for w in workflows
        )
        and all(
            workflow_state(w) not in {"pending", "running"}
            for w in workflows
            if w.get("name") not in {BACKSTOP, BACKSTOP + ".yaml"}
        )
    )


def posts_required(workflows: list[dict[str, Any]]) -> bool:
    """Whether the run reports REQUIRED_CONTEXT; unknown workflows may."""
    names = {workflow.get("name") for workflow in workflows}
    return not names or REQUIRED_CONTEXT.rsplit("/", 1)[-1] in names


def killed_validation(
    pipelines: list[dict[str, Any]],
    detail: Callable[[dict[str, Any]], dict[str, Any]] = lambda p: p,
) -> dict[str, Any] | None:
    """The validation run to restart when the head's only problem is a kill.

    A run cancelled from outside (a Woodpecker or agent restart, runner
    pressure) is not a verdict on the change. Any failed run is, and a newer
    run for the same event already replaced the killed one. Only the run that
    reports REQUIRED_CONTEXT is restarted: restarting another leaves the
    required status on the kill.
    """
    runs = [p for p in pipelines if p.get("event") in VALIDATION_EVENTS]
    workflows = {
        p["number"]: detail(p).get("workflows") or []
        for p in runs
        if p.get("status") in {"failure", "error"}
    }
    if any(
        p.get("status") in {"failure", "error"}
        and not killed_run(p, workflows[p["number"]])
        for p in runs
    ):
        return None
    killed = max(
        (
            p
            for p in runs
            if killed_run(p, workflows.get(p["number"], []))
            and posts_required(workflows.get(p["number"], []))
        ),
        key=lambda p: p["number"],
        default=None,
    )
    if killed is None or any(
        p["number"] > killed["number"] and p.get("event") == killed.get("event")
        for p in runs
    ):
        return None
    return killed


def replacement_in_flight(pipelines: list[dict[str, Any]]) -> bool:
    """A newer run replaces a stopped validation run and has not reported.

    After a restart from an earlier ship run, the required status keeps the
    kill until the replacement reports.
    """
    runs = [p for p in pipelines if p.get("event") in VALIDATION_EVENTS]
    stopped = [
        p for p in runs if p.get("status") in {"failure", "error"} | KILLED_STATES
    ]
    return any(
        p.get("status") in {"pending", "running"}
        and any(
            p["number"] > q["number"] and p.get("event") == q.get("event")
            for q in stopped
        )
        for p in runs
    )


def extract_patch(log: str) -> str | None:
    if PATCH_BEGIN not in log:
        return None
    header, _, rest = log.split(PATCH_BEGIN, 1)[1].partition("\n")
    body = rest.split(PATCH_END, 1)[0]
    if "(base64)" in header:
        encoded = "".join(line.strip() for line in body.splitlines())
        return base64.b64decode(encoded, validate=True).decode()
    return body.strip("\n") + "\n"


def pipeline_timings(pipeline: dict[str, Any]) -> dict[str, float]:
    """API timestamps separate pipeline wait from execution, not its cause."""
    result = {}
    created, started, finished = (
        pipeline.get(key) for key in ("created", "started", "finished")
    )
    if (
        isinstance(created, (int, float))
        and isinstance(started, (int, float))
        and 0 < created <= started
    ):
        result["queue_seconds"] = round(started - created, 2)
    if (
        isinstance(started, (int, float))
        and isinstance(finished, (int, float))
        and 0 < started <= finished
    ):
        result["execution_seconds"] = round(finished - started, 2)
    return result


def http(
    method: str, url: str, headers: dict[str, str], body: Any = None
) -> tuple[int, Any]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={**headers, "Content-Type": "application/json"},
    )
    # Forgejo and Woodpecker restart during deploys; a refused or dropped
    # connection is retried for a few minutes instead of aborting a ship
    # that may already have merged.
    for attempt in range(NETWORK_RETRIES):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = response.read()
                return response.status, json.loads(payload) if payload else None
        except urllib.error.HTTPError as error:
            if error.code in {502, 503, 504} and attempt + 1 < NETWORK_RETRIES:
                time.sleep(RETRY_SECONDS)
                continue
            # Woodpecker answers a valid token with a bare 401 for a moment
            # while main's pipeline starts (twice on 2026-11-09, stranding
            # merged ships). A few retries of a read let it pass; a token
            # that is really invalid still fails within a minute.
            if error.code == 401 and method == "GET" and attempt < UNAUTHORIZED_RETRIES:
                time.sleep(RETRY_SECONDS)
                continue
            text = error.read().decode(errors="replace")
            try:
                return error.code, json.loads(text)
            except ValueError:
                return error.code, {"message": text}
        except (urllib.error.URLError, ConnectionError, TimeoutError) as error:
            if attempt + 1 == NETWORK_RETRIES:
                raise ShipError(f"{method} {url} unreachable: {error}") from None
            time.sleep(RETRY_SECONDS)
    raise ShipError(f"{method} {url} unreachable")


def policy_required(root: Path) -> bool:
    protection = json.loads((root / "config/ci/forgejo-protection.json").read_text())
    return POLICY_CONTEXT in protection.get("status_check_contexts", [])


def policy_verdicts(comments: list[dict[str, Any]]) -> dict[str, str]:
    """Outcome the merge policy recorded for each head it rejected."""
    verdicts = {}
    for comment in comments:
        match = re.search(
            r"<!-- merge-policy head=([0-9a-f]{40}) outcome=(\w+) -->",
            comment.get("body") or "",
        )
        if match:
            verdicts[match.group(1)] = match.group(2)
    return verdicts


def awaiting_review(pull: dict[str, Any], reviews: list[dict[str, Any]]) -> str | None:
    """Explain an open official review request, which protection merges behind.

    CODEOWNERS requests the owner's review when a PR touches a protected
    interface (the website renderer, its tests and gates). The agent cannot
    approve its own PR, so ship stops and leaves the PR open for the owner.
    Forgejo keeps approved reviewers in the PR's requested_reviewers, so the
    open requests are read from the reviews list, where they stay in the
    REQUEST_REVIEW state until that reviewer answers.
    """
    reviewers = sorted(
        review["user"]["login"]
        for review in reviews
        if review.get("state") == "REQUEST_REVIEW"
        and review.get("official")
        and review.get("user")
    )
    if not reviewers:
        return None
    return (
        f"PR #{pull['number']} awaits review from {', '.join(reviewers)}: "
        f"{pull['html_url']}. After approval, rerun `just ship` on this branch."
    )


class Forgejo:
    def __init__(self) -> None:
        config = yaml.safe_load((Path.home() / ".config/tea/config.yml").read_text())
        logins = config.get("logins") or []
        login = next((item for item in logins if item.get("default")), None) or (
            logins[0] if logins else None
        )
        if not login:
            raise ShipError("No tea login; see docs/runbooks/ci-pipelines.md")
        self.base = login["url"].rstrip("/") + f"/api/v1/repos/{OWNER_REPO}"
        self.headers = {"Authorization": "token " + login["token"]}

    def call(self, method: str, path: str, body: Any = None) -> Any:
        code, payload = http(method, self.base + path, self.headers, body)
        if code >= 400:
            raise ShipError(f"Forgejo {method} {path}: HTTP {code} {payload}")
        return payload

    def try_call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        return http(method, self.base + path, self.headers, body)


class Woodpecker:
    def __init__(self, token: str | None = None) -> None:
        token = (
            token
            or os.environ.get("WOODPECKER_TOKEN")
            or (Path.home() / ".config/woodpecker/token").read_text()
        )
        self.headers = {"Authorization": "Bearer " + token.strip()}

    def call(self, method: str, path: str) -> Any:
        code, payload = http(method, f"{WOODPECKER}/api{path}", self.headers)
        if code >= 400:
            raise ShipError(f"Woodpecker {method} {path}: HTTP {code} {payload}")
        return payload

    def pipelines_for(self, sha: str) -> list[dict[str, Any]]:
        found = []
        for page in (1, 2, 3):
            batch = self.call(
                "GET", f"/repos/{WOODPECKER_REPO}/pipelines?perPage=50&page={page}"
            )
            found.extend(item for item in batch or [] if item.get("commit") == sha)
            if not batch:
                break
        return found

    def pipeline(self, number: int) -> dict[str, Any]:
        return self.call("GET", f"/repos/{WOODPECKER_REPO}/pipelines/{number}")

    def step_log(self, number: int, step_id: int) -> str:
        entries = self.call("GET", f"/repos/{WOODPECKER_REPO}/logs/{number}/{step_id}")
        lines = []
        for entry in entries or []:
            try:
                lines.append(
                    base64.b64decode(entry.get("data") or "").decode(errors="replace")
                )
            except ValueError:
                continue
        return "\n".join(line for line in lines if "copying path" not in line)

    def failure_report(self, pipeline: dict[str, Any], tail: int = 40) -> str:
        sections = []
        for workflow in pipeline.get("workflows") or []:
            for step in workflow.get("children") or []:
                if step.get("state") in {"failure", "error", "killed"}:
                    log = self.step_log(pipeline["number"], step["id"])
                    excerpt = "\n".join(log.splitlines()[-tail:])
                    sections.append(f"--- {step['name']} ({step['state']})\n{excerpt}")
        return "\n".join(sections) or "no failing step log available"

    def restart(self, number: int) -> dict[str, Any]:
        return self.call("POST", f"/repos/{WOODPECKER_REPO}/pipelines/{number}")

    def inflight(self, parent: int, operation: str) -> int | None:
        """A deployment of operation for parent that is pending or running."""
        for item in (
            self.call("GET", f"/repos/{WOODPECKER_REPO}/pipelines?perPage=50") or []
        ):
            if (
                item.get("event") == "deployment"
                and item.get("parent") == parent
                and item.get("deploy_to") == operation
                and item.get("status") in {"pending", "running"}
            ):
                return int(item["number"])
        return None

    def deploy(self, parent: int, operation: str) -> dict[str, Any]:
        query = urllib.parse.urlencode({"event": "deployment", "deploy_to": operation})
        return self.call("POST", f"/repos/{WOODPECKER_REPO}/pipelines/{parent}?{query}")


class MergeLease:
    """The server-side merge lease, held through the agent remote."""

    def __init__(
        self,
        shipper: Shipper,
        holder: str,
        remote: str = AGENT_REMOTE,
        cwd: Path = ROOT,
    ) -> None:
        self.shipper = shipper
        self.holder = holder
        self.remote = remote
        self.cwd = cwd
        self.sha = ""
        self.renewed = 0.0

    def git(
        self, *command: str, stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *command],
            cwd=self.cwd,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )

    def current(self) -> str:
        result = self.git("ls-remote", self.remote, LEASE_REF)
        if result.returncode:
            raise ShipError(f"Reading the merge lease failed: {result.stderr.strip()}")
        return result.stdout.split()[0] if result.stdout.strip() else ""

    def read(self, sha: str) -> str:
        self.git("fetch", "--quiet", "--no-write-fetch-head", self.remote, LEASE_REF)
        return self.git("log", "-1", "--format=%B", sha).stdout

    def committed(self, sha: str) -> int | None:
        stamp = self.git("log", "-1", "--format=%ct", sha).stdout.strip()
        return int(stamp) if stamp.isdigit() else None

    def swap(self, expected: str, new: str) -> bool:
        """Point the lease at new (or delete it) only if it still is expected."""
        result = self.git(
            "push",
            "--quiet",
            f"--force-with-lease={LEASE_REF}:{expected}",
            self.remote,
            f"{new}:{LEASE_REF}",
        )
        return result.returncode == 0

    def commit(self) -> str:
        tree = self.git("mktree", stdin="").stdout.strip()
        expires = time.time() + LEASE_TTL_SECONDS
        identity = {
            "GIT_AUTHOR_NAME": "just ship",
            "GIT_AUTHOR_EMAIL": "ship@localhost",
        }
        return subprocess.run(
            ["git", "commit-tree", tree, "-F", "-"],
            cwd=self.cwd,
            input=lease_message(self.holder, expires),
            capture_output=True,
            text=True,
            check=True,
            env={
                **os.environ,
                **identity,
                "GIT_COMMITTER_NAME": identity["GIT_AUTHOR_NAME"],
                "GIT_COMMITTER_EMAIL": identity["GIT_AUTHOR_EMAIL"],
            },
        ).stdout.strip()

    def acquire(self) -> None:
        waiting = ""
        while True:
            self.shipper.remaining()
            try:
                expected = self.current()
            except ShipError as error:
                self.shipper.say(f"{error}; retrying")
                time.sleep(RETRY_SECONDS)
                continue
            if expected:
                message = self.read(expected)
                holder = lease_holder(message, time.time())
                if holder:
                    if holder != waiting:
                        self.shipper.say(
                            f"waiting for the merge lease held by {holder}"
                        )
                        waiting = holder
                    time.sleep(LEASE_POLL_SECONDS + random.uniform(0, 5))
                    continue
                if not parse_lease(message):
                    # Unreadable is not expired; never take a lease blind. It
                    # still lapses a TTL after its commit so a crashed ship
                    # cannot block the queue forever.
                    committed = self.committed(expected) if message else None
                    if committed is None or time.time() < committed + LEASE_TTL_SECONDS:
                        time.sleep(LEASE_POLL_SECONDS)
                        continue
                self.shipper.say("taking over an expired merge lease")
            new = self.commit()
            if self.swap(expected, new):
                self.sha, self.renewed = new, time.monotonic()
                self.shipper.say("holding the merge lease")
                return
            # Another ship won the race, or the push failed; look again.
            time.sleep(random.uniform(1, 3))

    def renew(self) -> None:
        if time.monotonic() - self.renewed < LEASE_RENEW_SECONDS:
            return
        new = self.commit()
        if self.swap(self.sha, new):
            self.sha, self.renewed = new, time.monotonic()
            return
        # A failed push may be transient; retry on the next poll unless the
        # lease already moved to another ship.
        try:
            current = self.current()
        except ShipError:
            return
        if current != self.sha:
            raise LeaseLost("The merge lease expired and another ship took it")

    def ensure(self) -> None:
        if self.current() != self.sha:
            raise LeaseLost("The merge lease expired and another ship took it")

    def release(self) -> None:
        if self.sha and not self.swap(self.sha, ""):
            self.shipper.say("could not release the merge lease; it expires on its own")
        self.sha = ""


class Shipper:
    lease: MergeLease | None = None

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.forgejo = Forgejo()
        self.woodpecker = Woodpecker()
        self.deadline = time.monotonic() + args.timeout * 60
        self.summary: dict[str, Any] = {"operations": [], "promotions": []}
        self.reported: dict[str, str] = {}
        # Head -> validation pipeline restarted once after an external kill.
        self.restarted: dict[str, int] = {}
        # Head -> times its PR was reopened to resend a lost webhook.
        self.nudged: dict[str, int] = {}

    def say(self, message: str) -> None:
        print(f"[ship {time.strftime('%H:%M:%S')}] {message}", flush=True)

    def remaining(self) -> float:
        """Time left before the deadline; every wait polls it, so it renews the lease."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise ShipError(f"Timed out after {self.args.timeout} minutes")
        if self.lease is not None:
            self.lease.renew()
        return left

    def git(self, *command: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", *command],
            cwd=cwd or ROOT,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def has_commit(self, commit: str) -> bool:
        return (
            subprocess.run(
                ["git", "cat-file", "-e", f"{commit}^{{commit}}"],
                cwd=ROOT,
                capture_output=True,
            ).returncode
            == 0
        )

    def fetch(self, cwd: Path | None = None) -> None:
        # Workspaces may configure origin to fetch main only. An explicit
        # wildcard refspec also prunes stale tracking refs from earlier fetches.
        self.git(
            "fetch",
            "--quiet",
            "--prune",
            "origin",
            "+refs/heads/*:refs/remotes/origin/*",
            cwd=cwd,
        )

    # Source side -----------------------------------------------------------

    def preflight(self, cwd: Path) -> tuple[str, str]:
        branch = self.git("branch", "--show-current", cwd=cwd)
        if not branch or branch == "main":
            raise ShipError("Ship from a feature branch, not main or a detached HEAD")
        if self.git("status", "--porcelain", "--untracked-files=no", cwd=cwd):
            raise ShipError("Commit or discard tracked changes before shipping")
        self.fetch(cwd)
        if not self.git("rev-list", "origin/main..HEAD", cwd=cwd):
            raise ShipError("Branch has no commits beyond origin/main")
        return branch, self.git("rev-parse", "HEAD", cwd=cwd)

    def local_checks(self, cwd: Path) -> None:
        self.say("running just check-changed")
        result = subprocess.run(["just", "check-changed", "origin/main"], cwd=cwd)
        if result.returncode:
            raise ShipError("just check-changed failed; fix before shipping")

    def push(self, branch: str, cwd: Path) -> None:
        probe = subprocess.run(
            ["ssh", "-G", "git-agent"], capture_output=True, text=True, check=False
        )
        if "hostname git-agent" in probe.stdout:
            raise ShipError(
                "The git-agent SSH alias is not configured; agent branches must be "
                "owned by homelab-agent (see docs/runbooks/ci-pipelines.md)"
            )
        self.say(f"pushing {branch} as homelab-agent")
        subprocess.run(
            ["git", "push", AGENT_REMOTE, f"HEAD:refs/heads/{branch}"],
            cwd=cwd,
            check=True,
        )

    def pull_request(self, branch: str, cwd: Path) -> dict[str, Any]:
        for pull in self.forgejo.call("GET", "/pulls?state=open&limit=50"):
            if pull["head"]["ref"] == branch:
                self.say(f"reusing PR #{pull['number']} {pull['html_url']}")
                return pull
        subjects = self.git(
            "log", "--format=%s", "origin/main..HEAD", cwd=cwd
        ).splitlines()
        title = self.args.title or subjects[-1]
        body = self.args.body or "\n".join(f"- {line}" for line in reversed(subjects))
        pull = self.forgejo.call(
            "POST",
            "/pulls",
            {"base": "main", "head": branch, "title": title, "body": body},
        )
        self.say(f"opened PR #{pull['number']} {pull['html_url']}")
        return pull

    # CI side ---------------------------------------------------------------

    def wait_status(self, sha: str, label: str, pull: int | None = None) -> None:
        last = self.reported.get(sha, "")
        quiet_since = time.monotonic()
        while True:
            self.remaining()
            status = self.forgejo.call("GET", f"/commits/{sha}/status")
            state = required_status(status.get("statuses") or [])
            if state != last:
                self.say(f"{label} {sha[:12]}: {REQUIRED_CONTEXT} {state}")
                last = self.reported[sha] = state
            if state == "success":
                return
            if state in {"failure", "error"}:
                pipelines = self.woodpecker.pipelines_for(sha)
                restarted = self.restarted.get(sha)
                if restarted is not None:
                    # The status still shows the kill until the restarted
                    # run reports.
                    if self.woodpecker.pipeline(restarted).get("status") in {
                        "pending",
                        "running",
                        "success",
                    }:
                        time.sleep(POLL_SECONDS)
                        continue
                else:
                    killed = killed_validation(
                        pipelines, lambda p: self.woodpecker.pipeline(int(p["number"]))
                    )
                    if killed is None and replacement_in_flight(pipelines):
                        time.sleep(POLL_SECONDS)
                        continue
                    if killed is not None:
                        created = self.woodpecker.restart(int(killed["number"]))
                        self.restarted[sha] = int(created["number"])
                        self.say(
                            f"{label} {sha[:12]}: validation pipeline "
                            f"#{killed['number']} was killed, not failed; "
                            f"restarted as #{created['number']}"
                        )
                        time.sleep(POLL_SECONDS)
                        continue
                failed = [
                    p
                    for p in pipelines
                    if p.get("status") in {"failure", "error", "killed"}
                ]
                if restarted is not None:
                    failed.sort(key=lambda p: p["number"] != restarted)
                report = (
                    self.woodpecker.failure_report(
                        self.woodpecker.pipeline(failed[0]["number"])
                    )
                    if failed
                    else "no failing Woodpecker pipeline found"
                )
                again = (
                    f" (restarted pipeline #{restarted} did not pass; check who "
                    "cancels validation)"
                    if restarted is not None
                    else ""
                )
                raise ShipError(
                    f"Required validation failed for {sha[:12]}{again}\n{report}"
                )
            if (
                pull is not None
                and time.monotonic() - quiet_since >= LOST_EVENT_SECONDS
            ):
                quiet_since = time.monotonic()
                if not self.woodpecker.pipelines_for(sha):
                    self.nudge(pull, sha, label)
            time.sleep(POLL_SECONDS)

    def nudge(self, pull: int, sha: str, label: str) -> None:
        """Resend a lost forge webhook by closing and reopening the PR, which
        Woodpecker treats as a new pull request event for the same head."""
        count = self.nudged.get(sha, 0)
        if count >= LOST_EVENT_NUDGES:
            raise ShipError(
                f"{label} {sha[:12]}: Woodpecker never started validation, even "
                f"after reopening the PR {count} times; the forge webhook is not "
                "arriving. Push a new head (rebase onto main) and resume."
            )
        self.nudged[sha] = count + 1
        self.say(
            f"{label} {sha[:12]}: no validation pipeline after {LOST_EVENT_SECONDS}s; "
            "reopening the PR to resend the lost webhook"
        )
        self.forgejo.call("PATCH", f"/pulls/{pull}", {"state": "closed"})
        self.forgejo.call("PATCH", f"/pulls/{pull}", {"state": "open"})

    def wait_policy(self, pull: dict[str, Any]) -> bool:
        """Wait for the merge policy's verdict on this exact head.

        Returns False when the head is behind main with overlapping changes,
        which a branch update fixes. Repairable rejections go back to the
        agent. The operator is notified only when the change needs authority
        the policy cannot grant, or when POLICY_REPAIRS rejected heads on this
        PR exhaust the bounded recovery.
        """
        number, sha = pull["number"], pull["head"]["sha"]
        last = ""
        waiting = ""
        settle = None
        while True:
            self.remaining()
            status = self.forgejo.call("GET", f"/commits/{sha}/status")
            latest = latest_status(status.get("statuses") or [], POLICY_CONTEXT)
            state = str(latest.get("status", "missing"))
            if state != last:
                self.say(f"PR #{number} {sha[:12]}: {POLICY_CONTEXT} {state}")
                last = state
            if state == "success":
                return True
            if state == "failure" and str(latest.get("description", "")).startswith(
                OUTDATED
            ):
                return False
            if state in {"failure", "error"}:
                # An escalated head waits for the operator on the approvals
                # dashboard. The policy polls on an interval, so an approval
                # can be newer than the failure it overrides: give the policy
                # time to re-judge instead of reporting the escalation.
                request = self.merge_request(number, sha)
                if request is None:
                    break
                if request["state"] in {"pending", "approving"}:
                    if waiting != request["url"]:
                        self.say(
                            f"PR #{number} {sha[:12]}: needs operator approval at "
                            f"{request['url']}"
                        )
                        waiting = request["url"]
                elif request["state"] == "approved":
                    settle = settle or time.monotonic() + POLICY_SETTLE_SECONDS
                    if time.monotonic() > settle:
                        raise ShipError(
                            f"{POLICY_OPERATOR} approved {sha[:12]} on PR #{number} but "
                            f"{POLICY_CONTEXT} still fails; check journalctl -u "
                            "merge-policy on homelab-04"
                        )
                else:
                    raise ShipError(
                        f"PR #{number} {sha[:12]}: merge approval {request['state']} "
                        f"on the approvals dashboard: {request['url']}"
                    )
            time.sleep(POLL_SECONDS)
        comments = self.forgejo.call("GET", f"/issues/{number}/comments") or []
        verdicts = policy_verdicts(comments)
        findings = next(
            (
                c["body"]
                for c in reversed(comments)
                if f"head={sha}" in (c.get("body") or "")
            ),
            "no policy comment found",
        )
        rejected = sum(outcome == "rejected" for outcome in verdicts.values())
        if verdicts.get(sha) == "escalated":
            raise ShipError(
                f"PR #{number} escalated to {POLICY_OPERATOR}, but the approvals "
                f"dashboard has no request for {sha[:12]}; check journalctl -u "
                f"merge-policy on homelab-04\n{findings}"
            )
        if rejected >= POLICY_REPAIRS:
            self.forgejo.call(
                "POST",
                f"/issues/{number}/comments",
                {
                    "body": f"@{POLICY_OPERATOR}: {rejected} repair attempts on this PR "
                    f"were rejected by `{POLICY_CONTEXT}`; the agent has stopped. "
                    "Latest findings are in the comment above."
                },
            )
            raise ShipError(
                f"PR #{number} escalated to {POLICY_OPERATOR} after {rejected} "
                f"rejected heads: {pull['html_url']}\n{findings}"
            )
        raise ShipError(
            f"{POLICY_CONTEXT} rejected PR #{number} ({rejected} rejected heads). "
            f"Fix these, commit, and rerun just ship:\n{findings}"
        )

    def merge_request(self, number: int, sha: str) -> dict[str, Any] | None:
        """The approvals dashboard's merge request for this head, if any.

        The merge policy files it when it escalates; None means the head was
        not escalated, or the dashboard cannot be asked.
        """
        try:
            code, found = http("GET", f"{APPROVALS}/api/merges/{number}", {})
        except ShipError:
            return None
        if code >= 400 or not isinstance(found, dict):
            return None
        return next(
            (r for r in found.get("requests") or [] if r.get("commit_sha") == sha),
            None,
        )

    def outdated(self, head: str) -> list[str]:
        """Why main's changes since the head's merge base need a revalidation."""
        self.fetch()
        main = self.git("rev-parse", "origin/main")
        try:
            base = self.git("merge-base", main, head)
        except subprocess.CalledProcessError:
            raise ShipError(f"PR head {head[:12]} is not fetched from origin") from None
        if base == main:
            return []

        def changed(target: str) -> list[str]:
            return self.git(
                "diff", "--name-only", "--no-renames", base, target
            ).splitlines()

        def reader(commit: str) -> Callable[[str], str | None]:
            def read(path: str) -> str | None:
                try:
                    return self.git("show", f"{commit}:{path}")
                except subprocess.CalledProcessError:
                    return None

            return read

        branch, moved = changed(head), changed(main)
        return overlap(
            branch,
            moved,
            narrowed(branch, reader(base), reader(head)),
            narrowed(moved, reader(base), reader(main)),
        )

    def update_branch(self, number: int, reason: str) -> None:
        self.say(f"{reason}; updating the PR branch and revalidating")
        self.forgejo.call("POST", f"/pulls/{number}/update?style=merge")
        time.sleep(POLL_SECONDS)

    def merge(self, pull: dict[str, Any]) -> str:
        """Validate, then merge under the merge lease.

        The head is validated before queueing, so a failing change never
        holds the lease. Under the lease the head is updated and revalidated
        only when main's newer changes overlap it.
        """
        number = pull["number"]
        current = self.forgejo.call("GET", f"/pulls/{number}")
        if current.get("merged"):
            return current["merge_commit_sha"]
        self.wait_status(current["head"]["sha"], f"PR #{number}", number)
        self.await_operator(number)
        while True:
            lease = MergeLease(self, f"{current['head']['ref']} (PR #{number})")
            lease.acquire()
            self.lease = lease
            try:
                return self.merge_locked(number)
            except LeaseLost as error:
                self.say(f"{error}; queueing again")
            finally:
                self.lease = None
                lease.release()

    def await_operator(self, number: int) -> None:
        """Wait off the lease while the head waits for the operator's passkey.

        Under the lease an escalated head waits for the operator while every
        other ship waits for the lease, so one approval held all merges for
        58 minutes on 2026-11-21. The approval carries over to a branch update
        whose operator-gated diff is unchanged, so the update the lease may
        still make does not need a second passkey. Anything other than a
        pending approval request returns and is judged under the lease.
        """
        if not policy_required(ROOT):
            return
        waiting = ""
        while True:
            self.remaining()
            current = self.forgejo.call("GET", f"/pulls/{number}")
            if current.get("merged"):
                return
            sha = current["head"]["sha"]
            status = self.forgejo.call("GET", f"/commits/{sha}/status")
            latest = latest_status(status.get("statuses") or [], POLICY_CONTEXT)
            state = str(latest.get("status", "missing"))
            if state in {"missing", "pending"}:
                time.sleep(POLL_SECONDS)
                continue
            if state not in {"failure", "error"}:
                return
            request = self.merge_request(number, sha)
            if request is None or request["state"] not in {"pending", "approving"}:
                return
            if waiting != request["url"]:
                self.say(
                    f"PR #{number} {sha[:12]}: needs operator approval at "
                    f"{request['url']}; waiting before queueing for the merge lease"
                )
                waiting = request["url"]
            time.sleep(POLL_SECONDS)

    def merge_locked(self, number: int) -> str:
        transient = 0
        while True:
            self.remaining()
            current = self.forgejo.call("GET", f"/pulls/{number}")
            if current.get("merged"):
                return current["merge_commit_sha"]
            head = current["head"]["sha"]
            self.wait_status(head, f"PR #{number}", number)
            if policy_required(ROOT) and not self.wait_policy(current):
                self.update_branch(number, f"{POLICY_CONTEXT}: {OUTDATED}")
                continue
            waiting = awaiting_review(
                current, self.forgejo.call("GET", f"/pulls/{number}/reviews")
            )
            if waiting:
                raise ShipError(waiting)
            reasons = self.outdated(head)
            if reasons:
                self.update_branch(number, f"{OUTDATED} ({reasons[0]})")
                continue
            if self.lease is not None:
                self.lease.ensure()
            code, payload = self.forgejo.try_call(
                "POST",
                f"/pulls/{number}/merge",
                {"Do": self.args.merge_style, "delete_branch_after_merge": True},
            )
            if code < 300:
                merged = self.forgejo.call("GET", f"/pulls/{number}")
                self.say(f"merged PR #{number} as {merged['merge_commit_sha'][:12]}")
                return merged["merge_commit_sha"]
            message = json.dumps(payload)
            if code in {405, 409} and "behind" in message:
                self.update_branch(number, "branch protection requires a current head")
                continue
            if code == 405 and "try again later" in message.lower():
                # Forgejo answers this while it recomputes mergeability, and
                # keeps answering it when the PR conflicts with main.
                transient += 1
                refreshed = self.forgejo.call("GET", f"/pulls/{number}")
                if transient >= 8 and refreshed.get("mergeable") is False:
                    raise ShipError(
                        f"PR #{number} conflicts with main; merge origin/main into "
                        "the branch, resolve, commit, and rerun just ship"
                    )
                time.sleep(RETRY_SECONDS)
                continue
            raise ShipError(f"Merge of PR #{number} rejected: HTTP {code} {message}")

    def contains(self, ancestor: str, descendant: str) -> bool:
        if ancestor == descendant:
            return True
        self.fetch()
        return (
            subprocess.run(
                ["git", "merge-base", "--is-ancestor", ancestor, descendant],
                cwd=ROOT,
                capture_output=True,
            ).returncode
            == 0
        )

    def main_pipeline(self, sha: str) -> tuple[str, int]:
        """Wait for a successful main push pipeline covering sha.

        Deployment policy requires the whole parent pipeline to succeed, and
        Woodpecker reports validation-v2 as running until the pipeline ends,
        so this waits for the pipeline's terminal state. When main advances
        past sha, the superseded pipeline is cancelled and the newer tip,
        which contains sha, becomes the target. A pipeline killed while sha
        is still the tip was cancelled by a restart of an older main
        pipeline, which nothing else recovers, so it is restarted once.
        """
        last = ""
        restarted = False
        while True:
            self.remaining()
            tip = self.forgejo.call("GET", "/branches/main")["commit"]["id"]
            if tip != sha and self.contains(sha, tip):
                self.say(f"main advanced to {tip[:12]}, which contains {sha[:12]}")
                sha, last = tip, ""
            candidates = [
                p
                for p in self.woodpecker.pipelines_for(sha)
                if p.get("event") in {"push", "manual"} and p.get("branch") == "main"
            ]
            pipeline = max(candidates, key=lambda p: p["number"], default=None)
            state = pipeline.get("status", "") if pipeline else "missing"
            if state != last:
                number = f" #{pipeline['number']}" if pipeline else ""
                self.say(f"main {sha[:12]} pipeline{number}: {state}")
                last = state
            if pipeline and state == "success":
                return sha, int(pipeline["number"])
            if pipeline and state in {"running", "failure"}:
                workflows = self.woodpecker.pipeline(pipeline["number"]).get(
                    "workflows", []
                )
                if backstop_failed(workflows):
                    raise ShipError(
                        f"{BACKSTOP} failed on main {sha[:12]}: the merged tree fails "
                        "validation although its branch passed; fix main before "
                        f"deploying (pipeline #{pipeline['number']})"
                    )
                if state == "running" and deployable_before_backstop(workflows):
                    self.say(
                        f"main {sha[:12]} validated from its independent branch head; "
                        f"deploying while {BACKSTOP} runs"
                    )
                    return sha, int(pipeline["number"])
            if pipeline and state == "killed" and tip == sha:
                if restarted:
                    raise ShipError(
                        f"Main pipeline #{pipeline['number']} for {sha[:12]} was "
                        "killed again after a restart; check who cancels it"
                    )
                created = self.woodpecker.restart(int(pipeline["number"]))
                self.say(
                    f"main {sha[:12]} pipeline #{pipeline['number']} was killed; "
                    f"restarted as #{created['number']}"
                )
                restarted, last = True, ""
                continue
            if pipeline and state in {"failure", "error"}:
                details = self.woodpecker.pipeline(pipeline["number"])
                if state == "failure" and any(
                    w.get("name") in {"validation-v2", "validation-v2.yaml"}
                    and w.get("state", w.get("status")) == "success"
                    for w in details.get("workflows", [])
                ):
                    self.say(
                        "source validation passed; unrelated main operations do not block deployment"
                    )
                    return sha, int(pipeline["number"])
                raise ShipError(
                    f"Main pipeline #{pipeline['number']} failed; deployment operations "
                    "need a successful parent\n"
                    + self.woodpecker.failure_report(
                        self.woodpecker.pipeline(pipeline["number"])
                    )
                )
            time.sleep(POLL_SECONDS)

    def run_plan(
        self, operations: list[str], merged: str, catalog: dict[str, Any]
    ) -> None:
        """Run operations against the newest main pipeline containing merged.

        Main moves often here, and an operation started against a pipeline
        that main has already left is rejected by its current-main guard.
        That case re-resolves the main pipeline and resumes from the failed
        operation, or from its prerequisite when the prerequisite's receipt
        is bound to the old parent.
        """
        main_sha, parent = self.main_pipeline(merged)
        index = 0
        while index < len(operations):
            self.remaining()
            operation = operations[index]
            if operation in self.completed_operations(parent):
                self.say(f"{operation}: already succeeded in main pipeline #{parent}")
                self.summary.update(main=main_sha, validation_pipeline=parent)
                self.summary["operations"].append(
                    {"operation": operation, "pipeline": parent}
                )
                index += 1
                continue
            try:
                result = self.run_operation(parent, operation)
            except ShipError as error:
                if ALREADY_COMPLETED in str(error):
                    # Another agent ran it against the same validation first.
                    self.say(
                        f"{operation}: already completed for main pipeline #{parent}"
                    )
                    self.summary.update(main=main_sha, validation_pipeline=parent)
                    self.summary["operations"].append(
                        {"operation": operation, "pipeline": parent}
                    )
                    index += 1
                    continue
                if SUPERSEDED not in str(error):
                    raise
                prerequisite = catalog[operation].get("prerequisite")
                if prerequisite in operations[:index]:
                    index = operations.index(prerequisite)
                self.say(
                    f"main moved during {operation}; retrying on the new main. "
                    "Main movement does not invalidate exact-content grants; "
                    "a retry alone does not mean another passkey is needed."
                )
                main_sha, parent = self.main_pipeline(merged)
                continue
            self.summary.update(main=main_sha, validation_pipeline=parent)
            self.summary["operations"].append(
                {
                    "operation": operation,
                    "pipeline": result["pipeline"],
                    **result.get("timings", {}),
                }
            )
            patch = extract_patch(result["log"])
            if patch:
                self.promote(patch, operation.removesuffix("-publish"))
            index += 1

    def completed_operations(self, parent: int) -> set[str]:
        """Operations already run for the main pipeline's validation.

        Push pipelines run plan operations for routed paths themselves, and
        other agents deploy against the same parent, and CI refuses a second
        run for the same validation, so these count as done for any later
        operation that needs their receipt.
        """
        pipeline = self.woodpecker.pipeline(parent)
        done = {
            workflow["name"]
            for workflow in pipeline.get("workflows") or []
            if workflow.get("state") == "success"
        }
        for item in self.woodpecker.pipelines_for(pipeline.get("commit", "")):
            if (
                item.get("event") == "deployment"
                and item.get("parent") == parent
                and item.get("status") == "success"
                and item.get("deploy_to")
            ):
                done.add(item["deploy_to"])
        return done

    def operator_token(self) -> str | None:
        token = os.environ.get("WOODPECKER_OPERATOR_TOKEN")
        path = Path.home() / ".config/woodpecker/operator-token"
        if not token and path.is_file():
            token = path.read_text()
        return token or None

    def request_approval(
        self, parent: int, operation: str, extra: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """File an approvals request and wait until the operator decides it."""
        code, filed = http(
            "POST",
            f"{APPROVALS}/api/requests",
            self.woodpecker.headers,
            {
                "operation": operation,
                "parent": parent,
                "reason": f"just ship {self.summary.get('branch', '')}: "
                f"{self.summary.get('pull_request', 'no pull request')}",
                "evidence": [item["pipeline"] for item in self.summary["operations"]],
                **(extra or {}),
            },
        )
        if code >= 400:
            raise ShipError(f"Approvals refused {operation}: HTTP {code} {filed}")
        if filed.get("state") == "approved":
            self.say(f"{operation}: approved by {filed.get('decided_by')}")
        else:
            self.say(f"{operation}: waiting for approval at {filed['url']}")
        while True:
            self.remaining()
            code, request = http("GET", f"{APPROVALS}/api/requests/{filed['id']}", {})
            if code >= 400:
                raise ShipError(
                    f"Approvals lookup for {operation}: HTTP {code} {request}"
                )
            if request["state"] == "approved":
                return request
            if request["state"] == "superseded":
                raise ShipError(
                    f"{SUPERSEDED}: {operation} approval request superseded"
                )
            if request["state"] in {"declined", "expired", "failed"}:
                detail = f": {request['error']}" if request.get("error") else ""
                raise ShipError(
                    f"{operation} {request['state']} on the approvals dashboard{detail}"
                )
            time.sleep(POLL_SECONDS)

    def approved(self, parent: int, operation: str) -> int:
        """Deployment pipeline of a held operation once the operator approves it.

        CI accepts held operations only from a human operator, so without an
        operator token the request goes to the approvals dashboard, where the
        operator confirms it with a passkey and the dashboard triggers it.
        """
        return int(self.request_approval(parent, operation)["pipeline"])

    def deploy_as_agent(self, parent: int, operation: str) -> tuple[int, bool]:
        """Start an agent deployment, asking for approval when policy requires it.

        A rejection naming a grant digest approves exact protected file
        versions; once granted, the agent deploys normally, so main moving
        in between does not invalidate the approval. Any other required
        approval is an operator-triggered deployment. Returns the pipeline
        number and whether the operator triggered it.
        """
        granted: set[str] = set()
        while True:
            try:
                return int(self.woodpecker.deploy(parent, operation)["number"]), False
            except ShipError as error:
                text = str(error)
                if APPROVAL_REQUIRED not in text:
                    raise
                grant = GRANT_PATTERN.search(text)
                if grant is None:
                    self.say(f"{operation}: {text}")
                    return self.approved(parent, operation), True
                digest = grant[1]
                if digest in granted:
                    raise ShipError(
                        f"{operation}: policy still rejects approved grant {digest[:12]}; "
                        "check that the CI policy can reach the approvals service"
                    ) from None
                paths = [
                    item.strip()
                    for item in grant[2].strip().rstrip(".").split(",")
                    if item.strip()
                ]
                self.say(
                    f"{operation}: protected changes need approval: {', '.join(paths)}"
                )
                grant_request: dict[str, Any] = {"digest": digest, "paths": paths}
                files = self.tree_identities(parent, paths)
                # Sent only when they reproduce the policy's digest; the
                # service refuses any others.
                if files and authority_digest(list(files), files) == digest:
                    grant_request["files"] = files
                self.request_approval(parent, operation, grant_request)
                granted.add(digest)

    def tree_identities(self, parent: int, paths: list[str]) -> dict[str, str]:
        """The deployed commit's identity of each protected path.

        The approvals service checks them against the grant digest and
        approves the grant itself when approved merges already cover these
        exact versions. Any failure sends none, which only means the operator
        is asked again.
        """
        try:
            commit = str(self.woodpecker.pipeline(parent)["commit"])
            # The server-side merge commit is often not fetched yet; without it
            # no identities go out and an approved merge cannot cover the grant.
            if not self.has_commit(commit):
                self.fetch()
            tree = self.git("ls-tree", "-r", "-z", commit, "--", *paths)
        except (ShipError, subprocess.CalledProcessError, KeyError, TypeError):
            return {}
        files = dict.fromkeys(paths, "absent")
        for entry in tree.split("\0"):
            if "\t" not in entry:
                continue
            metadata, name = entry.split("\t", 1)
            mode, _, blob = metadata.split()
            if name in files:
                files[name] = f"{mode} {blob}"
        return files

    def run_operation(self, parent: int, operation: str) -> dict[str, Any]:
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        spec = catalog.get(operation, {})
        operator = bool(spec.get("mutation") and not spec.get("agent"))
        # Agents shipping at once each deploy the same validation; following
        # the run already in flight saves a duplicate that CI would refuse.
        joined = self.woodpecker.inflight(parent, operation)
        if joined is not None:
            number = joined
            self.say(
                f"{operation}: following pipeline #{number}, already deploying "
                f"main pipeline #{parent}"
            )
        elif operator:
            token = self.operator_token()
            number = (
                int(Woodpecker(token).deploy(parent, operation)["number"])
                if token
                else self.approved(parent, operation)
            )
        else:
            number, operator = self.deploy_as_agent(parent, operation)
        self.say(
            f"{operation}: pipeline #{number} {WOODPECKER}/repos/{WOODPECKER_REPO}/pipeline/{number}"
        )
        last = ""
        while True:
            self.remaining()
            pipeline = self.woodpecker.pipeline(number)
            state = pipeline.get("status", "")
            # A failed state is reported once its log is read: a duplicate or
            # superseded run is not a failure, and run_plan says what it was.
            if state != last and state not in TERMINAL_FAILURES:
                self.say(f"{operation}: {state}")
                last = state
            if state == "success":
                # Woodpecker can report success before the step log is fully
                # stored, so an empty or unterminated log is fetched again.
                logs = ""
                for _ in range(8):
                    logs = "\n".join(
                        self.woodpecker.step_log(number, step["id"])
                        for workflow in pipeline.get("workflows") or []
                        for step in workflow.get("children") or []
                        if step.get("name") == operation
                    )
                    if logs and (PATCH_BEGIN not in logs or PATCH_END in logs):
                        break
                    time.sleep(RETRY_SECONDS)
                timings = pipeline_timings(pipeline)
                if timings:
                    self.say(
                        f"{operation}: "
                        + ", ".join(
                            f"{key}={value:.1f}" for key, value in timings.items()
                        )
                    )
                return {
                    "operation": operation,
                    "pipeline": number,
                    "log": logs,
                    "timings": timings,
                }
            if state in TERMINAL_FAILURES:
                report = self.woodpecker.failure_report(pipeline)
                if ALREADY_COMPLETED not in report and SUPERSEDED not in report:
                    self.say(f"{operation}: {state}")
                if not operator and APPROVAL_REQUIRED in report:
                    self.say(f"{operation}: saved plan requires human approval")
                    operator = True
                    number = self.approved(parent, operation)
                    last = ""
                    continue
                raise ShipError(f"{operation} failed in pipeline #{number}\n" + report)
            time.sleep(POLL_SECONDS)

    # Rollout side ----------------------------------------------------------

    def wait_flux(self, sha: str, changed: list[str]) -> None:
        def kubectl(*command: str) -> str:
            return subprocess.run(
                ["kubectl", *command], check=True, capture_output=True, text=True
            ).stdout

        kubectl(
            "-n",
            "flux-system",
            "annotate",
            "--overwrite",
            "gitrepository/flux-system",
            f"reconcile.fluxcd.io/requestedAt={time.time_ns()}",
        )
        items = json.loads(kubectl("get", "kustomizations", "-A", "-o", "json"))[
            "items"
        ]
        targets = kustomizations_for(changed, items) or ["flux-system"]
        self.say(f"waiting for Flux {', '.join(targets)} at {sha[:12]}")
        pending = dict.fromkeys(targets, "")
        while pending:
            self.remaining()
            items = json.loads(kubectl("get", "kustomizations", "-A", "-o", "json"))[
                "items"
            ]
            by_name = {item["metadata"]["name"]: item for item in items}
            for name in list(pending):
                ready, message = kustomization_state(
                    by_name.get(name, {}),
                    lambda revision: self.contains(sha, revision),
                )
                if ready:
                    self.say(f"Flux {name}: ready")
                    del pending[name]
                elif message != pending[name]:
                    self.say(f"Flux {name}: {message}")
                    pending[name] = message
            if pending:
                time.sleep(POLL_SECONDS)

    def promote(self, patch: str, source: str) -> None:
        """Ship a promotion patch emitted by an operation as its own PR."""
        self.fetch()
        digest = re.search(r"sha256:([0-9a-f]{12})", patch)
        branch = f"ship/promote-{source}-{digest[1] if digest else int(time.time())}-{uuid.uuid4().hex[:8]}"
        merged = False
        with tempfile.TemporaryDirectory(prefix="ship-promote-") as directory:
            worktree = Path(directory) / "tree"
            self.git(
                "worktree", "add", "--quiet", "-b", branch, str(worktree), "origin/main"
            )
            try:
                subprocess.run(
                    ["git", "apply", "--index", "-"],
                    input=patch,
                    text=True,
                    cwd=worktree,
                    check=True,
                )
                self.git(
                    "commit",
                    "--quiet",
                    "-m",
                    f"{source}: promote published image",
                    cwd=worktree,
                )
                self.say(f"shipping promotion from {source} on {branch}")
                child = argparse.Namespace(
                    **{
                        **vars(self.args),
                        "title": f"{source}: promote published image",
                        "body": f"Automatic promotion emitted by the {source} operation.",
                        "deploy": "auto",
                        "full_checks": False,
                        "verify": [],
                    }
                )
                nested = Shipper(child)
                nested.deadline = self.deadline
                result = nested.ship(worktree)
                self.summary["promotions"].append(result)
                merged = bool(result.get("merged"))
            finally:
                self.git("worktree", "remove", "--force", str(worktree))
                if merged:
                    # Squash merges do not preserve ancestry, so -d would
                    # reject a successful promotion. Only this invocation's
                    # unique branch is removed, after confirmed merge.
                    self.git("branch", "-D", branch)

    def verify_live(self, cwd: Path) -> None:
        """Run task-specific acceptance checks inside the delivery deadline."""
        checks = getattr(self.args, "verify", []) or []
        for index, command in enumerate(checks, 1):
            if not command.strip():
                raise ShipError("Live verification command must not be empty")
            self.say(f"live verification {index}/{len(checks)}")
            try:
                result = subprocess.run(
                    ["bash", "-euo", "pipefail", "-c", command],
                    cwd=cwd,
                    timeout=self.remaining(),
                )
            except subprocess.TimeoutExpired:
                raise ShipError(
                    f"Live verification {index} exceeded the delivery deadline"
                ) from None
            self.summary.setdefault("verification", []).append(
                {"check": index, "exit_code": result.returncode}
            )
            if result.returncode:
                raise ShipError(
                    f"Live verification {index} failed with exit code {result.returncode}; fix or recover and resume delivery"
                )
        if checks:
            self.summary["state"] = "verified"

    # Orchestration ---------------------------------------------------------

    def resume(self, cwd: Path, revision: str) -> dict[str, Any]:
        if self.git("status", "--porcelain", "--untracked-files=no", cwd=cwd):
            raise ShipError("Commit or discard tracked changes before resuming")
        self.fetch(cwd)
        merged = self.git("rev-parse", "--verify", f"{revision}^{{commit}}", cwd=cwd)
        if not self.contains(merged, self.git("rev-parse", "origin/main", cwd=cwd)):
            raise ShipError("Resume requires a commit already merged into main")
        changed = self.git(
            "diff", "--name-only", f"{merged}^", merged, cwd=cwd
        ).splitlines()
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        plan = plan_operations(changed, load_routes(), self.args.deploy, catalog)
        self.summary.update(
            merged=merged, changed=changed, planned=plan.run, held=plan.held
        )
        if plan.run:
            self.run_plan(plan.run, merged, catalog)
        gitops = [p for p in changed if p.startswith("gitops/")]
        if gitops or any(p.startswith("registry/") for p in changed):
            self.wait_flux(merged, gitops)
        self.summary["state"] = "deployed"
        self.verify_live(cwd)
        self.say("done")
        return self.summary

    def ship(self, cwd: Path) -> dict[str, Any]:
        branch, head = self.preflight(cwd)
        changed = self.git(
            "diff", "--name-only", "origin/main...HEAD", cwd=cwd
        ).splitlines()
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        plan = plan_operations(changed, load_routes(), self.args.deploy, catalog)
        self.summary.update(
            branch=branch, head=head, changed=changed, planned=plan.run, held=plan.held
        )
        if plan.held:
            for route, operations in plan.held.items():
                self.say(
                    f"holding {route} ({', '.join(operations)}): infrastructure route; "
                    f"rerun with --deploy {','.join(operations)} to request approval"
                )
        # CI runs the same checks, formatting included, on the pushed head.
        if self.args.full_checks:
            self.local_checks(cwd)
        self.push(branch, cwd)
        pull = self.pull_request(branch, cwd)
        self.summary["pull_request"] = pull["html_url"]
        if self.args.no_merge:
            self.wait_status(head, f"PR #{pull['number']}", pull["number"])
            self.summary["state"] = "validated"
            return self.summary
        merged = self.merge(pull)
        self.summary["merged"] = merged
        if plan.run:
            self.run_plan(plan.run, merged, catalog)
        gitops = [p for p in changed if p.startswith("gitops/")]
        if gitops or any(p.startswith("registry/") for p in changed):
            self.wait_flux(merged, gitops)
        self.summary["state"] = "deployed"
        self.verify_live(cwd)
        self.say("done")
        return self.summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="just ship", description=__doc__)
    parser.add_argument("--title", help="PR title (default: oldest commit subject)")
    parser.add_argument("--body", help="PR body (default: commit list)")
    parser.add_argument(
        "--resume",
        metavar="MERGED_COMMIT",
        help="resume deployment of an already merged commit without creating a PR",
    )
    parser.add_argument(
        "--deploy",
        default="auto",
        help="auto (default: run routed operations), none, or a comma-separated operation list",
    )
    parser.add_argument(
        "--verify",
        action="append",
        default=[],
        metavar="COMMAND",
        help="task-specific live acceptance command; repeatable, runs after deployment",
    )
    parser.add_argument(
        "--full-checks",
        action="store_true",
        help="run just check-changed locally before pushing",
    )
    parser.add_argument(
        "--no-merge", action="store_true", help="stop once the PR is green"
    )
    parser.add_argument(
        "--merge-style", default="merge", choices=("merge", "rebase", "squash")
    )
    parser.add_argument("--timeout", type=int, default=90, help="overall minutes")
    parser.add_argument("--json", action="store_true", help="print a JSON summary")
    args = parser.parse_args(argv)
    shipper = Shipper(args)
    try:
        summary = (
            shipper.resume(Path.cwd(), args.resume)
            if args.resume
            else shipper.ship(Path.cwd())
        )
    except ShipError as error:
        print(f"[ship] FAILED: {error}", file=sys.stderr)
        if args.json:
            print(
                json.dumps(
                    {**shipper.summary, "state": "failed", "error": str(error)},
                    indent=2,
                )
            )
        return 1
    if args.json:
        print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
