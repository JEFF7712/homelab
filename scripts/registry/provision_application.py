"""Provision push-only Forgejo node publishers in the application-provision CI operation."""

from __future__ import annotations

import copy
import hashlib
import http.client
import json
import os
import re
import secrets
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from scripts.ci.fleet_deploy_key import request
from scripts.ci.node_release import Registry, publish_user
from scripts.registry import provision_publisher as publisher
from scripts.registry.application_enrollment import (
    Application,
    ProvisionError,
    declarations,
    enroll,
)
from scripts.registry.core import load_lock, parse_htpasswd, render_access_control

ROOT = Path(__file__).resolve().parents[2]
Policy = dict[str, Any]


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


def review(live: Policy, desired: Policy, apps: list[Application]) -> None:
    # Reconstruct the only acceptable prior policy by removing just the
    # missing declared writers. Preserve legacy writers and the node reader.
    prior = copy.deepcopy(desired)
    entries = prior["repositories"]
    before = live["repositories"]
    for app in apps:
        identity = scope(desired, app.project)
        target = f"apps/{app.project}"
        if before.get(target) == entries[target]:
            continue
        grants = entries[target]["policies"]
        for grant in grants:
            if identity in grant["users"]:
                grant["users"].remove(identity)
        entries[target]["policies"] = [g for g in grants if g["users"]]
        if target not in before and entries[target] == entries["apps/**"]:
            del entries[target]
    if live == prior:
        return

    # Report only names, never dump arbitrary live configuration into CI logs.
    def changed(old: Policy, new: Policy) -> list[str]:
        result = []
        for key in sorted(old.keys() | new.keys()):
            if key in old and key in new and old[key] == new[key]:
                continue
            action = (
                "add" if key not in old else "remove" if key not in new else "change"
            )
            result.append(f"{action} {key}")
        return result

    changes = changed(before, entries)
    changes += changed(
        {k: v for k, v in live.items() if k != "repositories"},
        {k: v for k, v in prior.items() if k != "repositories"},
    )
    raise ProvisionError("Unexpected Zot policy changes: " + ", ".join(changes))


def ssh(command: str) -> list[str]:
    return [
        "ssh",
        *shlex.split(os.environ["NIX_SSHOPTS"]),
        "-T",
        publisher.REGISTRY_HOST,
        command,
    ]


def read_remote(name: str) -> bytes:
    return subprocess.run(
        ssh(f"sudo -n cat /persist/zot/{name}"), capture_output=True, check=True
    ).stdout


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
    old: tuple[bytes, bytes], new: tuple[bytes, bytes], logins: dict[str, str]
) -> None:
    keep = f"application-provision-{time.time_ns()}"
    script = Path(__file__).with_name("install_application.sh").read_text()
    command = "sudo -n bash -c " + shlex.quote("cd /persist/zot || exit 1\n" + script)
    checksums = " ".join(hashlib.sha256(data).hexdigest() for data in (*old, *new))
    with subprocess.Popen(
        ssh(command),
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
        verified = all(
            login(user, password, attempts=30) for user, password in logins.items()
        )
        output, _ = process.communicate(b"verified\n" if verified else b"restore\n")
        if process.returncode or (not verified and output != b"restored\n"):
            raise ProvisionError(
                "Registry installation or rollback unconfirmed. Check Zot and the credential watcher"
            )
        if not verified:
            raise ProvisionError(
                "Login failed. Restored both registry files and restarted Zot"
            )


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
        raise ProvisionError("Cannot generate bcrypt entry") from None
    if not re.fullmatch(identity + r":\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}", line):
        raise ProvisionError("htpasswd did not return one bcrypt entry")
    entries = publisher.replace_entry(users.decode().splitlines(), identity, line)
    return "\n".join(entries) + "\n"


def save_secret(auth: str, repo_id: int, key: str, value: str, *, create: bool) -> None:
    path = f"/api/repos/{repo_id}/secrets"
    body = {"name": key, "value": value, "events": ["push"], "images": []}
    endpoint = f"{path}/{key}"
    try:
        request("POST" if create else "PATCH", path if create else endpoint, auth, body)
        saved = request("GET", endpoint, auth)
        if (
            saved["name"] != key
            or saved["repo_id"] != repo_id
            or saved["events"] != ["push"]
            or (saved["images"] or []) != []
        ):
            raise ValueError
    except Exception:
        raise ProvisionError(
            f"Woodpecker could not confirm {key} metadata for repository {repo_id}"
        ) from None


def secret_names(auth: str, repo_id: int, publisher_key: str) -> set[str]:
    path = f"/api/repos/{repo_id}/secrets"
    if not isinstance(request("GET", path, auth), list):
        raise ProvisionError(f"Cannot list secrets for Woodpecker repository {repo_id}")
    existing: set[str] = set()
    for key in (publisher_key, "registry_read_password", "supply_read_password"):
        secret = request("GET", f"{path}/{key}", auth, missing_ok=True)
        if secret is None:
            continue
        if secret.get("name") != key or secret.get("repo_id") != repo_id:
            raise ProvisionError(f"Unexpected Woodpecker metadata for {key}")
        if key == publisher_key and (
            secret.get("events") != ["push"] or secret.get("images")
        ):
            raise ProvisionError(f"Unsafe event or image filters on {key}")
        existing.add(key)
    return existing


def provision(auth: str, node: str, supply: str) -> None:
    if not all(
        (
            auth.strip(),
            node.strip(),
            supply.strip(),
            os.environ.get("FORGEJO_SOURCE_READ_TOKEN"),
        )
    ):
        raise ProvisionError("Missing CI credentials")
    apps = declarations()
    desired = render_access_control(load_lock(ROOT / "registry/images.lock.json"))
    policy = read_remote("access-control.json")
    live = json.loads(policy)
    review(live, desired, apps)
    users = read_remote("htpasswd")
    held = parse_htpasswd(users.decode())
    if not held.get("node") or not login("node", node):
        raise ProvisionError("Registry node login failed")
    active = enroll(auth, apps)
    existing: dict[Application, set[str]] = {}
    issued: dict[str, str] = {}
    content = users
    for app, repo_id in active.items():
        key = f"{app.project}_registry_password"
        existing[app] = secret_names(auth, repo_id, key)
        if key not in existing[app] or not held.get(app.identity):
            password = secrets.token_urlsafe(32)
            content = rotate(content, app.identity, password).encode()
            issued[app.identity] = password

    # Verify the entire batch before the first Woodpecker secret write.
    if issued or live != desired:
        rendered = (json.dumps(desired, indent=2, sort_keys=True) + "\n").encode()
        install((users, policy), (content, rendered), issued or {"node": node})
        print("Zot policy and logins installed")
    else:
        print("Zot policy and logins unchanged")

    for app, repo_id in active.items():
        values = {}
        if app.identity in issued:
            values[f"{app.project}_registry_password"] = issued[app.identity]
        else:
            print(f"{app.identity} retained")
        values.update(registry_read_password=node, supply_read_password=supply)
        for key, value in values.items():
            save_secret(
                auth,
                repo_id,
                key,
                value,
                create=key not in existing[app],
            )
            print(f"{app.source} {key} set for push")


def main() -> None:
    try:
        provision(
            os.environ["WOODPECKER_TOKEN"].strip(),
            os.environ["REGISTRY_READ_PASSWORD"].strip(),
            os.environ["SUPPLY_READ_PASSWORD"].strip(),
        )
    except ProvisionError as error:
        raise SystemExit(str(error)) from None
    except Exception:
        raise SystemExit(
            "Application provisioning failed. Check CI inputs, API access and registry state"
        ) from None


if __name__ == "__main__":
    main()
