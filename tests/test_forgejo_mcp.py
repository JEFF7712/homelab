import importlib
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

with (
    patch.dict(sys.modules),
    patch.object(
        sys,
        "path",
        [
            str(Path(__file__).resolve().parents[1] / "gitops/forgejo-mcp/app"),
            *sys.path,
        ],
    ),
):
    gateway = importlib.import_module("gateway")


class Scope(unittest.TestCase):
    def test_boundaries(self) -> None:
        base = {"owner": "JEFF7712", "repo": "homelab"}
        args = dict(
            base,
            branch_name="claude/fix",
            files=[{"operation": "update", "path": "flake/test.nix"}],
        )
        gateway.check("change_files", args)
        for extra in (
            {"branch_name": "main"},
            {"new_branch_name": "release/v1"},
            {"owner": "else"},
            {"repo": "infra"},
            {"files": [{"operation": "delete", "path": "README.md"}]},
            {"files": [{"operation": "update", "path": "secrets/key"}]},
        ):
            with self.assertRaises(ValueError):
                gateway.check("change_files", {**args, **extra})
        for op in (
            "merge_pull_request",
            "delete_branch",
            "edit_branch_protection",
            "create_repo_hook",
        ):
            with self.assertRaises(ValueError):
                gateway.check(op, base)
        for repo in gateway.REPOS:
            gateway.check(
                "create_pull_request",
                dict(base, repo=repo, head="claude/test", base="main"),
            )

    def test_merge(self) -> None:
        merge = {"owner": "JEFF7712", "repo": "homelab", "index": 1, "style": "merge"}
        gateway.check("merge_pull_request", merge)
        gateway.check("merge_pull_request", dict(merge, title="t", message="m"))
        for extra in (
            {"style": "squash"},
            {"style": "rebase"},
            {"index": 0},
            {"index": "1"},
            {"index": True},
            {"repo": "infra"},
            {"force_merge": True},
            {"force_merge": False},
            {"merge_when_checks_succeed": True},
            {"delete_branch_after_merge": True},
            {"title": 1},
        ):
            with self.assertRaises(ValueError):
                gateway.check("merge_pull_request", {**merge, **extra})
