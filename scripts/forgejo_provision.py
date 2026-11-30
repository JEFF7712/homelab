"""Provision the JEFF7712 organization from config/forgejo/organization.json.

Runs as the `forgejo-provision` CI operation, so agents never need an
organization-owner credential or a UI step. Each run borrows the owner
through `forgejo-provision-token` on nas-01: `mint` returns a fresh token,
`revoke` deletes it when the run ends, successful or not.

For each declared repository it creates the repository, corrects its
visibility and default branch, adds an SSH push mirror to the declared GitHub
repository, and makes `repo-monitor` a repository administrator (Forgejo
shows push-mirror state only to administrators). It then reconciles the teams
(scripts/forgejo_org.py). Repositories absent from config, and mirrors that
already push to the declared target, are never touched.

`apply` prints each mirror's public key and requests a sync. GitHub accepts
the push only after that key is a write deploy key on the GitHub repository
(docs/runbooks/forgejo-organization.md).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
from collections.abc import Callable
from typing import Any

from scripts import forgejo_org
from scripts.forgejo_org import CONFIG, Change, Forgejo

NAS_HOST = "rupan@10.0.30.20"
MONITOR = "repo-monitor"
MIRROR_INTERVAL = "8h0m0s"
GITHUB = re.compile(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$")


def github_repository(address: str) -> str | None:
    """The owner/name a mirror address pushes to on GitHub, lowercased."""
    match = GITHUB.search(address)
    return match.group(1).lower() if match else None


def plan_repository(
    org: str,
    name: str,
    spec: dict[str, Any],
    live: dict[str, Any] | None,
    mirrors: list[dict[str, Any]],
    monitor: str | None,
) -> list[Change]:
    """Changes for one declared repository; `monitor` is repo-monitor's level."""
    path = f"/repos/{org}/{name}"
    changes: list[Change] = []
    if live is None:
        body = {
            "name": name,
            "private": spec["private"],
            "default_branch": spec["default_branch"],
            "auto_init": False,
        }
        changes.append(("POST", f"/orgs/{org}/repos", f"create {org}/{name}", body))
    elif (
        live.get("private") != spec["private"]
        or live.get("default_branch") != spec["default_branch"]
    ):
        body = {"private": spec["private"], "default_branch": spec["default_branch"]}
        changes.append(("PATCH", path, f"correct {org}/{name} settings", body))
    target = spec.get("github_mirror")
    if not target:
        return changes
    pushed = {github_repository(mirror.get("remote_address", "")) for mirror in mirrors}
    if target.lower() not in pushed:
        body = {
            "remote_address": f"git@github.com:{target}.git",
            "use_ssh": True,
            "sync_on_commit": True,
            "interval": MIRROR_INTERVAL,
        }
        changes.append(
            ("POST", f"{path}/push_mirrors", f"mirror {org}/{name} to {target}", body)
        )
    if monitor != "admin":
        changes.append(
            (
                "PUT",
                f"{path}/collaborators/{MONITOR}",
                f"make {MONITOR} admin of {org}/{name}",
                {"permission": "admin"},
            )
        )
    return changes


def observe(forgejo: Forgejo, org: str, name: str) -> tuple[Any, list[Any], Any]:
    path = f"/repos/{org}/{name}"
    live = forgejo.call("GET", path, absent=True)
    if live is None:
        return None, [], None
    mirrors = forgejo.call("GET", f"{path}/push_mirrors?limit=50") or []
    access = forgejo.call(
        "GET", f"{path}/collaborators/{MONITOR}/permission", absent=True
    )
    return live, mirrors, access and access.get("permission")


def plan(forgejo: Forgejo, config: dict[str, Any]) -> list[Change]:
    org = config["organization"]
    changes: list[Change] = []
    for name, spec in sorted(config.get("repositories", {}).items()):
        live, mirrors, monitor = observe(forgejo, org, name)
        changes += plan_repository(org, name, spec, live, mirrors, monitor)
    return changes + forgejo_org.plan(forgejo, config)


def apply(forgejo: Forgejo, config: dict[str, Any], log: Callable[[str], None]) -> None:
    changes = plan(forgejo, config)
    for _, _, summary, _ in changes:
        log(f"plan: {summary}")
    forgejo_org.apply(forgejo, changes, lambda line: log(f"done: {line}"))
    remaining = plan(forgejo, config)
    if remaining:
        raise SystemExit(
            "still drifting: " + "; ".join(change[2] for change in remaining)
        )
    org = config["organization"]
    for name, spec in sorted(config.get("repositories", {}).items()):
        target = spec.get("github_mirror")
        if not target:
            continue
        path = f"/repos/{org}/{name}"
        for mirror in forgejo.call("GET", f"{path}/push_mirrors?limit=50"):
            if github_repository(mirror["remote_address"]) != target.lower():
                continue
            log(f"mirror {org}/{name} -> {target} key: {mirror.get('public_key')}")
            if mirror.get("last_error"):
                log(f"mirror {org}/{name} last error: {mirror['last_error']}")
        if not forgejo.call("GET", path).get("empty"):
            forgejo.call("POST", f"{path}/push_mirrors-sync")
            log(f"mirror {org}/{name} sync requested")
    log("organization matches config")


def owner_token(command: str) -> str:
    """Run `forgejo-provision-token <command>` as root on nas-01."""
    options = shlex.split(os.environ.get("NIX_SSHOPTS", ""))
    result = subprocess.run(
        ["ssh", *options, NAS_HOST, f"sudo forgejo-provision-token {command}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise SystemExit(f"forgejo-provision-token {command}: {result.stderr[-300:]}")
    return result.stdout


def mint() -> str:
    lines = owner_token("mint").split()
    if not lines or not re.fullmatch(r"[0-9a-f]{40}", lines[-1]):
        raise SystemExit("forgejo-provision-token mint returned no token")
    return lines[-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["plan", "apply"])
    args = parser.parse_args(argv)
    config = json.loads(CONFIG.read_text())
    try:
        forgejo = Forgejo(mint())
        if args.mode == "apply":
            apply(forgejo, config, print)
        else:
            changes = plan(forgejo, config)
            for _, _, summary, _ in changes:
                print(f"plan: {summary}")
            if not changes:
                print("organization matches config")
    finally:
        owner_token("revoke")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
