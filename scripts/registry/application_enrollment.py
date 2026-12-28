"""Enroll only reviewed private Forgejo repositories in Woodpecker."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts import forgejo_provision
from scripts.ci import oplock
from scripts.ci.applications import load_catalog
from scripts.ci.fleet_deploy_key import NoRedirect, request
from scripts.ci.node_release import publish_user
from scripts.registry.core import RESERVED_FORGEJO_FIRST_PARTY

ROOT = Path(__file__).resolve().parents[2]
AGENT = "homelab-agent"


class ProvisionError(Exception):
    """Safe to log. Never include credentials, response bodies or child output."""


@dataclass(frozen=True)
class Application:
    project: str
    source: str

    @property
    def identity(self) -> str:
        return publish_user(f"apps/{self.project}")


def declarations() -> list[Application]:
    org = json.loads(forgejo_provision.CONFIG.read_text())
    result: list[Application] = []
    for target, source in RESERVED_FORGEJO_FIRST_PARTY.items():
        if (
            not re.fullmatch(r"apps/[a-z][a-z0-9-]*", target)
            or not re.fullmatch(r"JEFF7712/[A-Za-z0-9_-][A-Za-z0-9_.-]*", source)
            or source.lower() == "jeff7712/homelab"
            or org["organization"] != "JEFF7712"
            or org["repositories"].get(source.split("/")[1], {}).get("private")
            is not True
            or any(app.source.lower() == source.lower() for app in result)
        ):
            raise ProvisionError(
                "Expected unique apps/<project> to private JEFF7712/<repository> mappings"
            )
        result.append(Application(target.removeprefix("apps/"), source))
    return result


def forge(
    auth: str,
    method: str,
    path: str,
    permission: str | None = None,
    *,
    absent: bool = False,
) -> Any:
    # Distinguish a direct collaborator (204) from inherited team access (404).
    call = urllib.request.Request(
        "https://git.rupan.dev/api/v1" + path,
        method=method,
        data=json.dumps({"permission": permission}).encode() if permission else None,
        headers={"Authorization": f"token {auth}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(
            call, timeout=30
        ) as response:
            payload = response.read()
            return json.loads(payload) if payload else True
    except urllib.error.HTTPError as error:
        if absent and error.code == 404:
            return None
        raise ProvisionError(
            f"Forgejo {method} {path} failed (HTTP {error.code})"
        ) from None


def private_id(auth: str, app: Application) -> int:
    live = forge(auth, "GET", f"/repos/{app.source}")
    if (
        live.get("private") is not True
        or live.get("full_name") != app.source
        or type(live.get("id")) is not int
        or live["id"] <= 0
    ):
        raise ProvisionError(
            f"{app.source} is not the expected private Forgejo repository"
        )
    return live["id"]


def lookup(auth: str, app: Application, remote: int | None = None) -> int | None:
    # Without a Forgejo ID, trust only the name and visibility Woodpecker holds.
    # The CI source token reads homelab alone and must not be widened for this.
    repo = request("GET", f"/api/repos/lookup/{app.source}", auth, missing_ok=True)
    if repo is None:
        return None
    if (
        repo.get("full_name") != app.source
        or (remote is not None and str(repo.get("forge_remote_id")) != str(remote))
        or repo.get("private") is not True
        or repo.get("visibility") != "private"
        or type(repo.get("id")) is not int
        or repo["id"] <= 1
        or type(repo.get("active")) is not bool
    ):
        raise ProvisionError(f"{app.source} has conflicting Woodpecker metadata")
    return repo["id"] if repo["active"] else None


def check_write(owner: str, path: str) -> None:
    access = forge(owner, "GET", path + "/permission")
    if (
        access.get("permission") != "write"
        or access.get("admin")
        or (access.get("permissions") or {}).get("admin")
    ):
        raise ProvisionError(f"{path} must have write and no admin permission")


def restore(owner: str, path: str, direct: bool) -> None:
    failed = False
    for _ in range(2):
        try:
            if direct:
                forge(owner, "PUT", path, "write")
            else:
                forge(owner, "DELETE", path)
            break
        except Exception:
            # Retry an ambiguous write, but still report the failed removal.
            failed = True
    try:
        check_write(owner, path)
        if (forge(owner, "GET", path, absent=True) is not None) != direct:
            raise ProvisionError
    except Exception:
        raise ProvisionError(
            f"CRITICAL: could not verify admin removal and original write access for {path}"
        ) from None
    if failed:
        raise ProvisionError(
            f"Admin removal API failed for {path}, original write access verified after retry"
        )


def activate(auth: str, app: Application) -> int:
    if app not in declarations():
        raise ProvisionError("Refusing undeclared application")
    path = f"/repos/{app.source}/collaborators/{AGENT}"

    # Both mint and revoke invalidate *all* forgejo-provision tokens.
    def lock_status(line: str) -> None:
        if line.startswith("WARNING"):
            raise ProvisionError("Cannot serialize organization owner token use")

    with oplock.held("forgejo-organization", "application-provision", log=lock_status):
        try:
            owner = forgejo_provision.mint()
            remote = private_id(owner, app)
            lookup(auth, app, remote)  # refuse a stale record before any grant
            check_write(owner, path)
            direct = forge(owner, "GET", path, absent=True) is not None
            try:
                forge(owner, "PUT", path, "admin")
                request("POST", f"/api/repos?forge_remote_id={remote}", auth)
            finally:
                restore(owner, path, direct)
        except ProvisionError as error:
            print(error, flush=True)
            raise
        except (Exception, SystemExit):
            raise ProvisionError(f"Activation failed for {app.source}") from None
        finally:
            try:
                forgejo_provision.owner_token("revoke")
            except (Exception, SystemExit):
                raise ProvisionError(
                    "CRITICAL: Forgejo owner token revocation failed"
                ) from None
    print(
        f"{app.source} activation requested, {AGENT} write access restored and owner token revoked"
    )
    return remote


def enroll(auth: str, apps: list[Application]) -> dict[Application, int]:
    if apps != declarations():
        raise ProvisionError("Unexpected application list")
    if request("GET", "/api/user", auth).get("login") != AGENT:
        raise ProvisionError("Expected the homelab-agent Woodpecker token")
    catalog = load_catalog(ROOT / "config/ci/applications.json")

    def validate(app: Application, repo_id: int | None) -> None:
        for entry in catalog:
            if entry.id == app.project or entry.repository == app.source:
                if (
                    entry.id != app.project
                    or entry.repository != app.source
                    or entry.release_kind != "node"
                    or entry.node_test
                    or (
                        repo_id is not None
                        and entry.woodpecker_repository_id not in (None, repo_id)
                    )
                ):
                    raise ProvisionError(
                        f"{app.source} conflicts with the push-only node release catalog"
                    )
            elif repo_id is not None and entry.woodpecker_repository_id == repo_id:
                raise ProvisionError(f"Woodpecker ID conflict for {app.source}")

    pending: dict[Application, int | None] = {}
    for app in apps:
        repo_id = lookup(auth, app)
        validate(app, repo_id)
        pending[app] = repo_id

    active: dict[Application, int] = {}
    for app, repo_id in pending.items():
        if repo_id is None:
            remote = activate(auth, app)
            repo_id = lookup(auth, app, remote)
            if repo_id is None:
                raise ProvisionError(f"{app.source} is still inactive")
            validate(app, repo_id)
        if repo_id in active.values():
            raise ProvisionError(f"Duplicate Woodpecker ID for {app.source}")
        print(f"{app.source} active in Woodpecker (ID {repo_id})")
        active[app] = repo_id
    return active
