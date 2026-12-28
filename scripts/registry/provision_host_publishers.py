"""Provision builder-held service-release publishers from CI.

`provision` runs as the `registry-provision-publishers` operation. For every
service release in scripts/ci/service_release.py it checks that the live zot policy grants
that release's publisher identity, and does nothing when the builder already
holds a credential that authenticates. Otherwise it generates a password,
swaps the htpasswd entry on the registry host with one zot restart (guarded by
the checksum it read, keeping the previous file for rollback), verifies the
credential and installs the OCI auth file for the builder's `service-release`
account. Passwords are never printed.

The registry_htpasswd_file Woodpecker secret does not learn these entries, so
deploy-registry-platform runs `merge` to keep the live entries of builder-held
identities and application-provision logins in place of whatever the secret holds for them.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import shlex
import subprocess
import time
from typing import Any

from scripts.ci.service_release import RELEASES, Release, host_credential
from scripts.registry.core import RESERVED_FORGEJO_FIRST_PARTY
from scripts.registry.provision_publisher import (
    auth_file,
    publisher_identity,
    replace_entry,
    verify,
)

REGISTRY_HOST = "rupan@10.0.30.20"
BUILDER_HOST = "rupan@10.0.30.14"
BUILDER_ACCOUNT = "service-release"


def host_identities() -> set[str]:
    return {release.identity for release in RELEASES.values()} | {
        "forgejo-" + name.removeprefix("apps/") for name in RESERVED_FORGEJO_FIRST_PARTY
    }


def merge(secret: str, live: str, identities: set[str]) -> str:
    """The secret's htpasswd with the live entries for `identities`.

    The provisioner owns those identities on the registry host, so an entry
    the secret still holds for one (from before it moved to the builder) is
    stale. Without a live entry the secret's is kept.
    """

    def user(line: str) -> str:
        return line.split(":", 1)[0]

    held = [
        line for line in live.splitlines() if ":" in line and user(line) in identities
    ]
    replaced = {user(line) for line in held}
    kept = [line for line in secret.splitlines() if user(line) not in replaced]
    return "\n".join([*kept, *held]) + "\n"


def held_login(raw: bytes) -> tuple[str, str] | None:
    """The user and password of a builder-held auth file, or None if unusable."""
    try:
        token = json.loads(raw)["auths"]["registry.rupan.dev"]["auth"]
        user, password = base64.b64decode(token, validate=True).decode().split(":", 1)
    except (KeyError, TypeError, ValueError):
        return None
    return (user, password) if password else None


def authenticates(identity: str, password: str) -> bool:
    try:
        verify(identity, password, attempts=1)
    except RuntimeError:
        return False
    return True


def provision() -> None:
    options = shlex.split(os.environ["NIX_SSHOPTS"])

    def remote(host: str, command: str, data: bytes | None = None) -> bytes:
        return subprocess.run(
            ["ssh", *options, host, command],
            input=data,
            capture_output=True,
            check=True,
        ).stdout

    policy: dict[str, Any] = json.loads(
        remote(REGISTRY_HOST, "sudo cat /persist/zot/access-control.json")
    )
    users = remote(REGISTRY_HOST, "sudo cat /persist/zot/htpasswd")
    entries = users.decode().splitlines()
    issued: list[tuple[Release, str]] = []
    for release in RELEASES.values():
        if publisher_identity(policy, release.repository) != release.identity:
            raise ValueError(
                f"{release.repository} policy grants another publisher than "
                f"{release.identity}"
            )
        path = host_credential(release)
        held = held_login(
            remote(BUILDER_HOST, f"sudo test ! -e {path} || sudo cat {path}")
        )
        if (
            held is not None
            and held[0] == release.identity
            and any(line.startswith(release.identity + ":") for line in entries)
            and authenticates(*held)
        ):
            print(f"{release.identity}: builder credential verified; unchanged")
            continue
        password = secrets.token_urlsafe(32)
        hashed = subprocess.run(
            ["htpasswd", "-niB", release.identity],
            input=password + "\n",
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        entries = replace_entry(entries, release.identity, hashed)
        issued.append((release, password))
    if not issued:
        return
    directory = f"/persist/zot/publisher-provision-{time.time_ns()}"
    remote(REGISTRY_HOST, f"sudo install -d -m 0700 {directory}")
    remote(
        REGISTRY_HOST,
        f"sudo install -m 0640 -o root -g zot /dev/stdin {directory}/htpasswd",
        ("\n".join(entries) + "\n").encode(),
    )
    digest = hashlib.sha256(users).hexdigest()
    remote(
        REGISTRY_HOST,
        f"test $(sudo sha256sum /persist/zot/htpasswd | cut -d' ' -f1) = {digest}"
        f" && sudo cp -p /persist/zot/htpasswd {directory}/previous-htpasswd"
        f" && sudo mv {directory}/htpasswd /persist/zot/htpasswd"
        " && sudo systemctl restart zot",
    )
    owner = f"-o {BUILDER_ACCOUNT} -g {BUILDER_ACCOUNT}"
    for release, password in issued:
        verify(release.identity, password)
        path = host_credential(release)
        remote(
            BUILDER_HOST,
            f"sudo install -d -m 0700 {owner} {path.parent}"
            f" && sudo install -m 0600 {owner} /dev/stdin {path}",
            auth_file(release.identity, password).encode(),
        )
        print(f"{release.identity}: credential verified and installed on the builder")
    print("Rollback input: " + directory + "/previous-htpasswd")


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("provision")
    merging = commands.add_parser("merge")
    merging.add_argument("--secret", required=True)
    merging.add_argument("--live", required=True)
    args = parser.parse_args()
    if args.command == "provision":
        provision()
        return
    with open(args.secret) as secret, open(args.live) as live:
        print(merge(secret.read(), live.read(), host_identities()), end="")


if __name__ == "__main__":
    main()
