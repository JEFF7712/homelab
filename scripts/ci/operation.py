from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from scripts.ci import oplock
from scripts.ci.deployment_risk import require_plan_approval
from scripts.ci.deployment_source import compatible_changes

ROOT = Path(__file__).resolve().parents[2]


class SupersededSource(ValueError):
    """Main moved past the validated commit while the operation was queued."""


def _fetch(request: urllib.request.Request, attempts: int = 6) -> bytes:
    """Read a Forgejo API response, riding out its brief proxy and restart gaps.

    A Forgejo restart or deployment makes the reverse proxy answer 502 for a
    while; an operation that lands there should wait, not fail before doing
    any work.
    """
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code not in (502, 503, 504) or attempt == attempts - 1:
                raise
        except urllib.error.URLError:
            if attempt == attempts - 1:
                raise
        time.sleep(15)
    raise AssertionError("unreachable")


def current_source(
    environment: dict[str, str],
    operation: str = "",
    catalog: dict[str, Any] | None = None,
) -> None:
    sha = environment["CI_COMMIT_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("Invalid source SHA")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if head != sha:
        raise ValueError("Operation source must be the current main commit")
    request = urllib.request.Request(
        "https://git.rupan.dev/api/v1/repos/JEFF7712/homelab/branches/main",
        headers={"Authorization": "token " + environment["FORGEJO_SOURCE_READ_TOKEN"]},
    )
    current = json.loads(_fetch(request))["commit"]["id"]
    if current != sha:
        if operation and catalog is not None:
            # The job clone is shallow and tree-filtered, so ancestry and diff
            # fetch missing commits and trees lazily from the private origin:
            # every git command here needs the read identity, not only fetch.
            git_env = _source_git_env(environment["FORGEJO_SOURCE_READ_TOKEN"])
            try:
                subprocess.run(
                    ["git", "fetch", "--quiet", "--no-tags", "origin", current],
                    env=git_env,
                    check=True,
                    capture_output=True,
                    timeout=60,
                )
                subprocess.run(
                    ["git", "merge-base", "--is-ancestor", sha, current],
                    env=git_env,
                    check=True,
                    capture_output=True,
                    timeout=60,
                )
                changed = (
                    subprocess.check_output(
                        [
                            "git",
                            "diff",
                            "--name-only",
                            "--no-renames",
                            "-z",
                            sha,
                            current,
                        ],
                        env=git_env,
                        stderr=subprocess.PIPE,
                        timeout=60,
                    )
                    .decode()
                    .split("\0")
                )
                routes = json.loads((ROOT / "config/ci/ship-routes.json").read_text())[
                    "routes"
                ]
                if compatible_changes(
                    [path for path in changed if path], operation, catalog, routes
                ):
                    return
            except (OSError, subprocess.SubprocessError) as error:
                # Still superseded, but say why: a git failure here once
                # rejected every operation whose source main had moved past.
                detail = getattr(error, "stderr", b"") or b""
                if isinstance(detail, bytes):
                    detail = detail.decode(errors="replace")
                print(
                    f"Source compatibility check failed: {error} {detail.strip()}",
                    file=sys.stderr,
                )
        raise SupersededSource("Operation source must be the current main commit")


def _source_git_env(token: str) -> dict[str, str]:
    auth = base64.b64encode(f"homelab-ci-source:{token}".encode()).decode()
    return {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic " + auth,
    }


def artifact_url(environment: dict[str, str], operation: str) -> str:
    parent = environment["CI_OPERATION_PARENT"]
    if not re.fullmatch(r"[1-9][0-9]*", parent) or not re.fullmatch(
        r"[a-z0-9-]+", operation
    ):
        raise ValueError("Invalid artifact identity")
    return f"https://s3.internal:3902/artifacts/{environment['CI_COMMIT_SHA']}/{parent}/{operation}"


def transfer(
    environment: dict[str, str], operation: str, body: bytes | None = None
) -> bytes:
    authorization = base64.b64encode(
        f"{environment['TF_HTTP_USERNAME']}:{environment['TF_HTTP_PASSWORD']}".encode()
    ).decode()
    request = urllib.request.Request(
        artifact_url(environment, operation),
        data=body,
        headers={"Authorization": f"Basic {authorization}"},
    )
    context = ssl.create_default_context(cafile=environment["STATE_CA_FILE"])
    with urllib.request.urlopen(request, context=context, timeout=60) as response:
        return response.read(33554433)


def pack(root: Path, outputs: list[str], sha: str, operation: str) -> bytes:
    files: dict[str, str] = {}
    for output in outputs:
        path = root / output
        paths = path.rglob("*") if path.is_dir() else [path]
        for candidate in paths:
            if candidate.is_symlink():
                raise ValueError("Artifact symlinks are prohibited")
            if candidate.is_file():
                files[candidate.relative_to(root).as_posix()] = base64.b64encode(
                    candidate.read_bytes()
                ).decode()
    body = json.dumps({"sha": sha, "operation": operation, "files": files}).encode()
    if len(body) > 33554432:
        raise ValueError("Artifact exceeds size limit")
    return body


def unpack(
    root: Path, body: bytes, sha: str, operation: str, outputs: list[str]
) -> None:
    manifest = json.loads(body)
    if manifest["sha"] != sha or manifest["operation"] != operation:
        raise ValueError("Artifact source does not match")
    files = manifest["files"]
    if not files and outputs:
        raise ValueError("Artifact contains no files")
    pending: list[tuple[Path, bytes]] = []
    for name, encoded in files.items():
        path = Path(name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or not any(
                name == item or item.endswith("/") and name.startswith(item)
                for item in outputs
            )
        ):
            raise ValueError("Artifact path is not allowed")
        destination = root / path
        if not destination.resolve().is_relative_to(root.resolve()):
            raise ValueError("Artifact escapes workspace")
        pending.append((destination, base64.b64decode(encoded, validate=True)))
    for destination, content in pending:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        destination.chmod(0o600)


def group_lock(
    name: str, operation: dict[str, Any]
) -> contextlib.AbstractContextManager[None]:
    """The catalog group's lock for a mutation; read-only work runs freely.

    It is taken before the source and completion checks, so a duplicate run
    that waited behind the first finds the work done or main moved on.
    """
    if not operation["mutation"]:
        return contextlib.nullcontext()
    holder = f"{name} pipeline {os.environ.get('CI_PIPELINE_NUMBER', 'local')}"
    return oplock.held(operation["group"], holder)


def run(name: str, catalog: dict[str, Any]) -> None:
    with group_lock(name, catalog[name]):
        run_operation(name, catalog)


def run_operation(name: str, catalog: dict[str, Any]) -> None:
    operation = catalog[name]
    environment = dict(os.environ)
    current_source(environment, name, catalog)
    environment["CI_DEFAULT_BRANCH"] = "main"
    with tempfile.TemporaryDirectory(prefix="ci-secrets-") as temporary:
        for variable in operation["file_secrets"]:
            value = environment[variable]
            if environment.get("CI_FILE_SECRET_MODE") == "paths":
                value = Path(value).read_text()
            secret = Path(temporary) / variable
            secret.write_text(value)
            secret.chmod(0o600)
            environment[variable] = str(secret)
        for variable, value in operation["environment"].items():
            if isinstance(value, str):
                environment[variable] = re.sub(
                    r"\$([A-Za-z_][A-Za-z0-9_]*)",
                    lambda match: environment[match[1]],
                    value,
                )
        if "STATE_CA_FILE" in environment:
            environment["TF_HTTP_CLIENT_CA_CERTIFICATE_PEM"] = Path(
                environment["STATE_CA_FILE"]
            ).read_text()
        context = ssl.create_default_context(cafile=environment["STATE_CA_FILE"])
        authorization = base64.b64encode(
            f"{environment['TF_HTTP_USERNAME']}:{environment['TF_HTTP_PASSWORD']}".encode()
        ).decode()
        permit = urllib.request.Request(
            "https://s3.internal:3902/permit",
            data=b"",
            headers={"Authorization": "Basic " + authorization},
        )
        with urllib.request.urlopen(permit, context=context, timeout=10) as response:
            response.read()
        try:
            transfer(environment, name)
        except urllib.error.HTTPError as error:
            if error.code not in {404, 410}:
                raise
            if error.code == 410:
                raise ValueError(
                    "Operation receipt expired; run new validation"
                ) from error
        else:
            if environment.get("CI_PIPELINE_EVENT") == "cron":
                # A restarted schedule workflow finds its own receipt: the
                # work is done and the replay still does not run, but the
                # schedule is not red for it. Deployments keep the error.
                print(f"{name} already completed for this validation; skipping")
                return
            raise ValueError("Operation already completed for this validation")
        prerequisites = list(operation["needs"])
        if operation["prerequisite"] and operation["prerequisite"] not in prerequisites:
            prerequisites.append(operation["prerequisite"])
        for prerequisite in prerequisites:
            outputs = catalog[prerequisite]["outputs"]
            unpack(
                ROOT,
                transfer(environment, prerequisite),
                environment["CI_COMMIT_SHA"],
                prerequisite,
                outputs,
            )
        require_plan_approval(
            ROOT, name, environment.get("CI_OPERATION_OPERATOR") == "1", environment
        )
        subprocess.run(
            [
                "nix",
                "develop",
                "./flake#ops",
                "-c",
                "bash",
                "-euo",
                "pipefail",
                "-c",
                "umask 077\n" + "\n".join(operation["commands"]),
            ],
            cwd=ROOT,
            env=environment,
            check=True,
        )
        transfer(
            environment,
            name,
            pack(ROOT, operation["outputs"], environment["CI_COMMIT_SHA"], name),
        )


def main() -> None:
    catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=sorted(catalog))
    args = parser.parse_args()
    try:
        run(args.operation, catalog)
    except SupersededSource:
        # An operator-requested deployment must fail loudly. Automatic push
        # and cron work for an older main is redundant: the newer main runs
        # the same operations, so reporting failure only paints main red.
        if os.environ.get("CI_PIPELINE_EVENT") == "deployment":
            raise
        print(
            f"Skipping {args.operation}: main moved past "
            f"{os.environ.get('CI_COMMIT_SHA', '')[:12]}; the newer commit runs it"
        )


if __name__ == "__main__":
    main()
