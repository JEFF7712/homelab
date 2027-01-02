"""The session-start packet: only what a client cannot already see.

Instructions live in AGENTS.md, which every client loads itself, so nothing
here repeats them. Local observations only: never authenticate, probe
networks or read secrets.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

from .git_state import collect_git_state

MAX_PATHS = 12


def environment_payload(root: Path) -> dict[str, Any]:
    home = Path.home()
    tools = {
        name: shutil.which(name) is not None
        for name in ("nix", "ssh", "kubectl", "flux", "sops", "tea", "tofu", "curl")
    }
    credentials = {
        "kubernetes": bool(os.environ.get("KUBECONFIG"))
        or (home / ".kube/config").is_file(),
        "forgejo": (home / ".config/tea/config.yml").is_file(),
        "woodpecker": bool(os.environ.get("WOODPECKER_TOKEN"))
        or (home / ".config/woodpecker/token").is_file(),
        "sops-age": bool(os.environ.get("SOPS_AGE_KEY"))
        or Path(
            os.environ.get("SOPS_AGE_KEY_FILE") or home / ".config/sops/age/keys.txt"
        ).is_file(),
        "home-assistant": bool(os.environ.get("HASS_TOKEN"))
        or bool(
            os.environ.get("HASS_TOKEN_FILE")
            and Path(os.environ["HASS_TOKEN_FILE"]).is_file()
        )
        or (root / ".agent-state/home-assistant/token").is_file(),
    }
    return {
        "hostname": socket.gethostname(),
        "tools": tools,
        "credential_hints": credentials,
    }


def behind_main(root: Path) -> int | None:
    """Commits on the last fetched origin/main that this checkout lacks."""
    result = subprocess.run(
        ["git", "rev-list", "--count", "HEAD..origin/main"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return int(result.stdout) if result.returncode == 0 else None


def context_payload(cwd: Path | None = None) -> dict[str, Any]:
    state = collect_git_state(cwd)
    return {
        "schema_version": 1,
        "command": "context",
        "environment": environment_payload(state.root),
        "repository": {
            "root": str(state.root),
            "branch": state.branch,
            "detached": state.detached,
            "head": state.head,
            "behind_main": behind_main(state.root),
            "dirty": state.dirty,
            "dirty_summary": {
                "staged": state.counts.staged,
                "unstaged": state.counts.unstaged,
                "untracked": state.counts.untracked,
                "files": list(state.affected_paths),
            },
        },
    }


def _missing(items: dict[str, bool]) -> str:
    return ", ".join(name for name, present in items.items() if not present) or "none"


def render_context(payload: dict[str, Any]) -> str:
    environment = payload["environment"]
    repository = payload["repository"]
    summary = repository["dirty_summary"]
    behind = repository["behind_main"]
    lines = [
        f"host: {environment['hostname']}",
        f"not on PATH (use scripts/dev): {_missing(environment['tools'])}",
        "no local credential found for: "
        f"{_missing(environment['credential_hints'])} "
        "(routes: docs/runbooks/agent-environment.md)",
        f"checkout: {repository['root']}",
        f"branch: {repository['branch'] or 'detached HEAD'} at "
        f"{str(repository['head'])[:12]}, "
        + (
            "origin/main unavailable"
            if behind is None
            else f"{behind} behind origin/main as last fetched"
        ),
        f"changes: {summary['staged']} staged, {summary['unstaged']} unstaged, "
        f"{summary['untracked']} untracked",
    ]
    lines.extend(f"  {path[:256]}" for path in summary["files"][:MAX_PATHS])
    if len(summary["files"]) > MAX_PATHS:
        lines.append(f"  [{len(summary['files']) - MAX_PATHS} more]")
    return "\n".join(lines) + "\n"
