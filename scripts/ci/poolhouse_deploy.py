"""Deploy JEFF7712/poolhouse main from GitHub.

Poolhouse lives on GitHub, where its checks run strangers' pull requests away
from the homelab. This polls instead of being called, so GitHub holds no
homelab credential. Once GitHub's checks passed on the tip of main, it builds
the landing page and the pool's program here, opens a PR for whatever changed
and merges it on homelab's own required checks; Flux rolls it out.

The repository's scripts run as `nobody` with a bare environment, because this
process holds a token that can write to every Forgejo repository.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.ci.nixos_deploy import Checkout, Forgejo
from scripts.ci.operation import _fetch
from scripts.ci.promote_commit import merge_when_validated
from scripts.websites.bundle import bundle

SOURCE = "JEFF7712/poolhouse"
HOMELAB = "JEFF7712/homelab"
CHECK = "passed"
SITE = "gitops/websites/poolhouse"
PROGRAM = "gitops/compute-pool/pool.pyz"
CONSUMERS = (
    "gitops/compute-pool/coordinator.yaml",
    "gitops/compute-pool/controller.yaml",
)
ANNOTATION = re.compile(r'(compute-pool/code: ")[0-9a-f]{12}(")')
SCHEMA = re.compile(r"^SCHEMA_VERSION = (\d+)$", re.MULTILINE)
NOBODY = 65534
START_SECONDS = 30
ATTEMPTS = 3


def check_state(runs: list[dict[str, Any]]) -> str:
    """The newest result of the check main requires: success, failure or pending."""
    latest = max(
        (
            run
            for run in runs
            if run["name"] == CHECK and run["app"]["slug"] == "github-actions"
        ),
        key=lambda run: run["id"],
        default=None,
    )
    if latest is None or latest["status"] != "completed":
        return "pending"
    return "success" if latest["conclusion"] == "success" else "failure"


def github_check(sha: str) -> str:
    request = urllib.request.Request(
        f"https://api.github.com/repos/{SOURCE}/commits/{sha}/check-runs"
        f"?check_name={CHECK}&per_page=100",
        headers={"Accept": "application/vnd.github+json"},
    )
    return check_state(json.loads(_fetch(request))["check_runs"])


class Source:
    """A clone of Poolhouse whose scripts run without access to this process."""

    def __init__(self, work: Path) -> None:
        self.path = work / "poolhouse"
        # The build reads the history for the time of its last source commit.
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--single-branch",
                "--branch",
                "main",
                f"https://github.com/{SOURCE}.git",
                str(self.path),
            ],
            check=True,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        self.sha = subprocess.check_output(
            ["git", "-C", str(self.path), "rev-parse", "HEAD"], text=True
        ).strip()
        tools = [shutil.which(name) for name in ("bash", "git", "python3", "cp")]
        self.options: dict[str, Any] = {
            "cwd": self.path,
            "env": {
                "HOME": str(self.path),
                "PATH": os.pathsep.join(
                    str(Path(tool).resolve().parent) for tool in tools if tool
                ),
            },
        }
        if os.geteuid() == 0:
            self.options |= {"user": NOBODY, "group": NOBODY, "extra_groups": []}
            os.chown(work, NOBODY, NOBODY)
            for folder, names, files in os.walk(self.path):
                for name in (".", *names, *files):
                    os.chown(Path(folder, name), NOBODY, NOBODY, follow_symlinks=False)

    def build(self) -> tuple[Path, Path]:
        """The landing page's folder and the program, which has answered once."""
        for command in (
            ["deploy/build.sh", "out/pool.pyz"],
            ["site/build.sh", "out/site"],
        ):
            subprocess.run(["bash", *command], check=True, **self.options)
        site, program = self.path / "out/site", self.path / "out/pool.pyz"
        for path in (program, *site.iterdir()):
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"{path.name} is not a regular file")
        self.start(program)
        return site, program

    def start(self, program: Path) -> None:
        """A program that cannot start would stop running jobs, so start it here first."""
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = subprocess.Popen(
            ["python3", program, "serve", "--data=out/data", f"--port={port}"],
            **self.options,
        )
        try:
            deadline = time.monotonic() + START_SECONDS
            while server.poll() is None and time.monotonic() < deadline:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/healthz", timeout=5
                    ):
                        return
                except (urllib.error.URLError, OSError):
                    time.sleep(0.5)
            raise ValueError("The new program does not start")
        finally:
            server.terminate()
            server.wait(timeout=30)


def facts(program: Path) -> tuple[int, int | None]:
    """The serial and database schema of a build."""
    with zipfile.ZipFile(program) as archive:
        names = archive.namelist()
        serial = (
            int(archive.read("compute_pool/serial"))
            if "compute_pool/serial" in names
            else 0
        )
        found = SCHEMA.search(archive.read("compute_pool/state.py").decode())
    return serial, int(found[1]) if found else None


def site_files(folder: Path) -> dict[str, bytes]:
    return {
        f"{SITE}/{name}": manifest.encode()
        for name, manifest in bundle(
            "poolhouse", folder, f"site/ in github.com/{SOURCE}"
        ).items()
    }


def program_files(root: Path, program: Path) -> dict[str, bytes]:
    data = program.read_bytes()
    code = hashlib.sha256(data).hexdigest()[:12]
    files = {PROGRAM: data}
    for path in CONSUMERS:
        text, count = ANNOTATION.subn(rf"\g<1>{code}\g<2>", (root / path).read_text())
        if count != 1:
            raise ValueError(f"{path} must name the program once")
        files[path] = text.encode()
    return files


def propose(
    checkout: Any,
    forgejo: Any,
    token: str,
    kind: str,
    files: dict[str, bytes],
    title: str,
    body: str,
    *,
    merge: bool = True,
    finish: Callable[[str, dict[str, Any]], None] = merge_when_validated,
) -> str:
    """Bring one part of homelab to these files with a PR of its own."""
    for path, data in files.items():
        (checkout.path / path).write_bytes(data)
    checkout.git("add", "--", *files)
    if checkout.git("diff", "--cached", "--quiet", check=False).returncode == 0:
        return f"{kind}: current"
    content = b"".join(
        path.encode() + b"\0" + data for path, data in sorted(files.items())
    )
    prefix = f"poolhouse/{kind}-"
    name = prefix + hashlib.sha256(content).hexdigest()[:12]
    pull = None
    for other in forgejo.call("GET", "/pulls?state=open&limit=50"):
        if other["head"]["ref"] == name:
            pull = other
        elif other["head"]["ref"].startswith(prefix):
            forgejo.call("PATCH", f"/pulls/{other['number']}", {"state": "closed"})
    if pull is None:
        for other in forgejo.call(
            "GET", "/pulls?state=closed&sort=recentupdate&limit=50"
        ):
            if other["head"]["ref"] == name and not other["merged"]:
                return f"{kind}: {other['html_url']} was closed; not proposing it again"
    # A proposal from an older main starts again from this one: its checks rerun.
    main = checkout.git("rev-parse", "HEAD").stdout
    if pull is not None:
        checkout.git("fetch", "origin", f"refs/heads/{name}")
    if pull is None or checkout.git("rev-parse", "FETCH_HEAD^").stdout != main:
        checkout.git("commit", "-m", title)
        checkout.git("push", "--force", "origin", f"HEAD:refs/heads/{name}")
    if pull is None:
        pull = forgejo.call(
            "POST",
            "/pulls",
            {"base": "main", "head": name, "title": title, "body": body},
        )
    if not merge:
        return f"{kind}: {pull['html_url']} waits for a person"
    finish(token, pull)
    return f"{kind}: {pull['html_url']}"


def deploy(
    checkout: Any, forgejo: Any, token: str, sha: str, site: Path, program: Path
) -> list[str]:
    short = sha[:7]
    source = f"https://github.com/{SOURCE}/commit/{sha}"

    def fresh() -> None:
        checkout.git("fetch", "origin", "main")
        checkout.git("checkout", "--force", "--detach", "FETCH_HEAD")

    fresh()
    done = [
        propose(
            checkout,
            forgejo,
            token,
            "site",
            site_files(site),
            f"websites: Poolhouse landing page at {short}",
            f"Built by `poolhouse-deploy` from {source}.",
        )
    ]
    fresh()
    live = checkout.path / PROGRAM
    if live.read_bytes() == program.read_bytes():
        return [*done, "pool: current"]
    (old_serial, old_schema), (serial, schema) = facts(live), facts(program)
    if serial <= old_serial:
        return [*done, "pool: the deployed program is as new as main's"]
    blob = checkout.git("hash-object", "-w", str(program)).stdout.strip()
    if checkout.git(
        "log", "--format=%h", f"--find-object={blob}", "--", PROGRAM
    ).stdout:
        return [*done, "pool: main's program was deployed before and then replaced"]
    safe = schema is not None and schema == old_schema
    body = f"Built by `poolhouse-deploy` from {source}."
    if not safe:
        body += (
            f"\n\nThe database schema goes from {old_schema} to {schema}, which the "
            "deployed program cannot read afterwards. Take the separate backup in "
            "`docs/runbooks/compute-pool.md` before merging."
        )
    done.append(
        propose(
            checkout,
            forgejo,
            token,
            "pool",
            program_files(checkout.path, program),
            f"compute-pool: Poolhouse program at {short}",
            body,
            merge=safe,
        )
    )
    return done


def deploy_to_latest(
    checkout: Any, forgejo: Any, token: str, sha: str, site: Path, program: Path
) -> list[str]:
    """Start again when main moved under a proposal, whose checks fail on overlap."""
    for left in reversed(range(ATTEMPTS)):
        try:
            return deploy(checkout, forgejo, token, sha, site, program)
        except ValueError as error:
            checkout.git("fetch", "origin", "main")
            unmoved = checkout.git(
                "merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD", check=False
            )
            if not left or unmoved.returncode == 0:
                raise
            print(f"{error}; main moved, so proposing again from there")
    raise AssertionError("unreachable")


def main(
    clone: Callable[..., Any] = Checkout,
    fetch: Callable[[Path], Any] = Source,
    check: Callable[[str], str] = github_check,
) -> int:
    token = os.environ["FORGEJO_PUBLISH_TOKEN"]
    with (
        # The development shell's own TMPDIR is closed to other users.
        tempfile.TemporaryDirectory(prefix="poolhouse-source-", dir="/tmp") as outside,
        tempfile.TemporaryDirectory(prefix="poolhouse-deploy-") as own,
    ):
        source = fetch(Path(outside))
        state = check(source.sha)
        if state != "success":
            print(f"{SOURCE} {source.sha}: checks are {state}; not deploying it")
            return 0
        site, program = source.build()
        checkout = clone(token, Path(own), HOMELAB)
        for line in deploy_to_latest(
            checkout, Forgejo(token, HOMELAB), token, source.sha, site, program
        ):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
