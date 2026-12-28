"""Provision a push-only Forgejo application publisher from an operator terminal."""

from __future__ import annotations

import argparse
import copy
import difflib
import getpass
import hashlib
import http.client
import json
import re
import secrets
import shlex
import subprocess
import time
import warnings
from pathlib import Path
from typing import Any

from scripts.ci.applications import load_catalog
from scripts.ci.fleet_deploy_key import request
from scripts.ci.node_release import Registry, publish_user
from scripts.ci.woodpecker_settings import REPOSITORY_NAME, token
from scripts.registry import provision_publisher as publisher
from scripts.registry.core import load_lock, render_access_control

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = f"/api/repos/{publisher.REPOSITORY_ID}"
HTPASSWD = f"{PLATFORM}/secrets/{publisher.HTPASSWD_SECRET}"
Policy = dict[str, Any]


class ProvisionError(Exception):
    """Operator-safe diagnostic. Never include response bodies or child output."""


def scope(policy: Policy, project: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9-]*", project):
        raise ProvisionError("Expected a lowercase application ID, e.g. residue")
    repository = f"apps/{project}"
    identity = publish_user(repository)
    grants = [
        (name, set(rule["actions"]))
        for name, entry in policy["repositories"].items()
        for rule in entry.get("policies", [])
        if identity in rule["users"]
    ]
    if (
        grants != [(repository, {"read", "create", "update"})]
        or identity in policy["adminPolicy"]["users"]
    ):
        raise ProvisionError(
            f"Reserve or record {identity} with read/create/update on {repository} only"
        )
    return identity


def review(live: Policy, desired: Policy, project: str, identity: str) -> None:
    if live == desired:
        print("Zot policy unchanged")
        return

    def rules(policy: Policy) -> list[str]:
        # Keep the repository and all of its users together on one diff line.
        other = {k: v for k, v in policy.items() if k != "repositories"}
        return [json.dumps(other, sort_keys=True)] + [
            json.dumps({name: value}, sort_keys=True)
            for name, value in sorted(policy["repositories"].items())
        ]

    for line in difflib.unified_diff(
        rules(live), rules(desired), "live", "checkout", n=0, lineterm=""
    ):
        print(line)

    # Compare without the new grant. A new exact path inherits the node
    # reader from apps/**. A recorded path may already have a publisher.
    prior = copy.deepcopy(desired)
    entries = prior["repositories"]
    target = f"apps/{project}"
    grants = entries[target]["policies"]
    for grant in grants:
        if identity in grant["users"]:
            grant["users"].remove(identity)
    entries[target]["policies"] = [g for g in grants if g["users"]]
    if target not in live["repositories"] and entries[target] == entries["apps/**"]:
        del entries[target]
    if (
        live != prior
        and input("Type APPLY to accept additional policy changes: ") != "APPLY"
    ):
        raise ProvisionError("Additional policy changes declined")


def preflight(
    project: str, repo_id: int, names: list[str], auth: str
) -> tuple[str, dict[str, Any], set[str]]:
    path = f"/api/repos/{repo_id}"
    if request("GET", "/api/user", auth).get("admin") is not True:
        raise ProvisionError("An admin Woodpecker token is required")
    repo = request("GET", path, auth)
    name = repo.get("full_name", "")
    if (
        repo.get("id") != repo_id
        or repo.get("active") is not True
        or not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", name)
        or name == REPOSITORY_NAME
    ):
        raise ProvisionError(
            f"Activate the application in Woodpecker and check repository ID {repo_id}"
        )
    print(f"Woodpecker repository {repo_id} is {name}")
    for app in load_catalog(ROOT / "config/ci/applications.json"):
        if (
            app.id == project
            or app.woodpecker_repository_id == repo_id
            or app.repository == name
        ):
            if (
                app.id != project
                or app.repository != name
                or app.woodpecker_repository_id not in (None, repo_id)
                or app.release_kind != "node"
                or app.node_test
            ):
                raise ProvisionError(
                    "Catalog mismatch or incompatible release (requires node with node_test=false)"
                )
    if request("GET", PLATFORM, auth).get("full_name") != REPOSITORY_NAME:
        raise ProvisionError("Woodpecker repository 1 must be homelab")
    meta = request("GET", HTPASSWD, auth)
    if (
        meta.get("name") != publisher.HTPASSWD_SECRET
        or meta.get("repo_id") != publisher.REPOSITORY_ID
        or not isinstance(meta.get("events"), list)
        or not meta["events"]
        or "images" not in meta
        or not isinstance(meta["images"], list | None)
    ):
        raise ProvisionError(
            "Missing registry_htpasswd_file metadata or event/image restrictions"
        )
    # Individual 404s alone cannot distinguish a new repo from denied access.
    if not isinstance(request("GET", f"{path}/secrets", auth), list):
        raise ProvisionError("Cannot list application secrets")
    existing: set[str] = set()
    for key in names:
        secret = request("GET", f"{path}/secrets/{key}", auth, missing_ok=True)
        if secret is not None:
            if secret.get("name") != key or secret.get("repo_id") != repo_id:
                raise ProvisionError(f"Unexpected Woodpecker metadata for {key}")
            existing.add(key)
    return name, meta, existing


def login(user: str, password: str, attempts: int = 1) -> bool:
    client = Registry(user, password)
    for attempt in range(attempts):
        if attempt:
            time.sleep(2)
        try:
            if client.request("GET", "/v2/")[0] == 200:
                return True
        except (OSError, RuntimeError, http.client.HTTPException):
            pass
    return False


def install(
    old: tuple[bytes, bytes], new: tuple[bytes, bytes], identity: str, password: str
) -> str:
    keep = f"application-provision-{time.time_ns()}"
    location = f"/persist/zot/{keep}"
    print(f"Rollback directory on {publisher.REGISTRY_HOST}: {location}", flush=True)
    script = Path(__file__).with_name("install_application.sh").read_text()
    command = "sudo -n bash -c " + shlex.quote("cd /persist/zot || exit 1\n" + script)
    checksums = " ".join(hashlib.sha256(data).hexdigest() for data in (*old, *new))
    with subprocess.Popen(
        ["ssh", "-T", publisher.REGISTRY_HOST, command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as process:
        assert process.stdin and process.stdout
        process.stdin.write(f"{keep} {len(new[0])} {len(new[1])}\n".encode())
        process.stdin.write(b"".join(new) + checksums.encode() + b"\n")
        process.stdin.flush()
        if process.stdout.readline() != b"ready\n":
            raise ProvisionError(
                "Install failed. Check concurrent edits, Zot and zot-credentials.path before retrying"
            )
        verified = login(identity, password, attempts=30)
        output, _ = process.communicate(b"verified\n" if verified else b"restore\n")
        if process.returncode or (not verified and output != b"restored\n"):
            raise ProvisionError(
                "Check the registry files and watcher manually using the rollback directory"
            )
        if not verified:
            raise ProvisionError(
                f"{identity} login failed. Restored both registry files and restarted Zot"
            )
    return location


def rotate(users: bytes, identity: str, password: str) -> str:
    try:
        line = subprocess.run(
            ["htpasswd", "-niB", identity],
            input=password + "\n",
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        raise ProvisionError(
            "Cannot generate bcrypt entry. Run in nix develop ./flake with htpasswd"
        ) from None
    if not re.fullmatch(identity + r":\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}", line):
        raise ProvisionError("htpasswd did not return one bcrypt entry")
    entries = publisher.replace_entry(users.decode().splitlines(), identity, line)
    return "\n".join(entries) + "\n"


def save_secret(
    auth: str, path: str, body: dict[str, Any], *, create: bool = False
) -> None:
    key = body["name"]
    endpoint = f"{path}/{key}"
    try:
        request("POST" if create else "PATCH", path if create else endpoint, auth, body)
        saved = request("GET", endpoint, auth)
        if sorted(saved["events"]) != sorted(body["events"]) or sorted(
            saved["images"] or []
        ) != sorted(body["images"]):
            raise ValueError
    except Exception:
        raise ProvisionError(
            f"Zot updated but Woodpecker could not confirm {key}. Rerun before deploying the registry or releasing"
        ) from None


def provision(project: str, repo_id: int) -> None:
    if repo_id <= publisher.REPOSITORY_ID:
        raise ProvisionError(
            "Use the application's numeric Woodpecker repository ID (> 1)"
        )
    desired = render_access_control(load_lock(ROOT / "registry/images.lock.json"))
    identity = scope(desired, project)
    names = [
        f"{project}_registry_password",
        "registry_read_password",
        "supply_read_password",
    ]
    try:
        auth = token()
        if not auth.isascii() or not auth.isprintable() or not auth:
            raise ValueError
    except (OSError, ValueError):
        raise ProvisionError(
            "Set an admin WOODPECKER_TOKEN or save it in ~/.config/woodpecker/token"
        ) from None
    try:
        name, meta, existing = preflight(project, repo_id, names, auth)
    except (RuntimeError, AttributeError, TypeError):
        raise ProvisionError(
            f"Check the Woodpecker admin token, active repo {repo_id} and secret read access on both repositories"
        ) from None
    try:
        users = publisher.remote("sudo -n cat /persist/zot/htpasswd")
        policy = publisher.remote("sudo -n cat /persist/zot/access-control.json")
    except (OSError, subprocess.SubprocessError):
        raise ProvisionError(
            f"Need SSH and noninteractive sudo on {publisher.REGISTRY_HOST} to read both Zot files"
        ) from None
    if not any(row.startswith(b"node:") for row in users.splitlines()):
        raise ProvisionError("Missing node login in the NAS htpasswd file")
    review(json.loads(policy), desired, project, identity)
    if input(f"Grant {identity} to {name}? Type the full repository name: ") != name:
        raise ProvisionError("Repository confirmation declined")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        node = getpass.getpass("Registry node password: ")
        supply = getpass.getpass("Forgejo read:package token: ")
    if not node.strip() or not supply.strip():
        raise ProvisionError("Both the node password and package token are required")
    if not login("node", node):
        raise ProvisionError(
            "Registry login failed. Check connectivity and the node password"
        )
    password = secrets.token_urlsafe(32)
    content = rotate(users, identity, password)
    rendered = (json.dumps(desired, indent=2, sort_keys=True) + "\n").encode()
    location = install(
        (users, policy), (content.encode(), rendered), identity, password
    )

    save_secret(auth, f"{PLATFORM}/secrets", publisher.htpasswd_secret(meta, content))
    for key, value in zip(names, (password, node, supply), strict=True):
        save_secret(
            auth,
            f"/api/repos/{repo_id}/secrets",
            {"name": key, "value": value, "events": ["push"], "images": []},
            create=key not in existing,
        )
    print(
        f"Verified {identity} for apps/{project} and updated {publisher.HTPASSWD_SECRET}"
    )
    print(f"Push-only secrets for {name}: {', '.join(names)}")
    print(f"Rollback files on {publisher.REGISTRY_HOST}: {location}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("woodpecker_repository_id", type=int)
    args = parser.parse_args()
    try:
        provision(args.project, args.woodpecker_repository_id)
    except ProvisionError as error:
        raise SystemExit(str(error)) from None
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        raise SystemExit(
            "Cancelled. Run from an interactive terminal with hidden input"
        ) from None
    except Exception:
        raise SystemExit(
            "Provisioning failed. Check the checkout, SSH and registry state before retrying"
        ) from None


if __name__ == "__main__":
    main()
