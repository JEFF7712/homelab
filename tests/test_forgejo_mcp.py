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
            "close_pull_request",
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


CLOSE = {"owner": "JEFF7712", "repo": "homelab", "index": 7}


class Close(unittest.TestCase):
    close = CLOSE

    def test_scope(self) -> None:
        gateway.check("close_pull_request", self.close)
        for extra in (
            {"index": 0},
            {"index": "7"},
            {"index": 7.0},
            {"index": True},
            {"repo": "infra"},
            {"owner": "else"},
            {"state": "open"},
            {"title": "t"},
            {"body": "b"},
            {"base": "other"},
        ):
            with self.assertRaises(ValueError):
                gateway.check("close_pull_request", {**self.close, **extra})

    def test_listed(self) -> None:
        self.assertIn("close_pull_request", gateway.LOCAL)
        self.assertNotIn("close_pull_request", gateway.ALLOWED)
        self.assertNotIn("edit_pull_request", gateway.ALLOWED)

    def test_closes_open_pr_only(self) -> None:
        calls = []

        def api(method, route, body=None):
            calls.append((method, route, body))
            if method == "GET":
                return 200, {"number": 7, "state": "open", "merged": False}
            return 201, {"number": 7, "state": "closed", "merged": False}

        with patch.object(gateway, "api", api):
            ok, _ = gateway.close_pull_request(self.close)
        self.assertTrue(ok)
        self.assertEqual(
            calls,
            [
                ("GET", "/repos/JEFF7712/homelab/pulls/7", None),
                ("PATCH", "/repos/JEFF7712/homelab/pulls/7", {"state": "closed"}),
            ],
        )

    def test_leaves_closed_or_merged_pr(self) -> None:
        for pr in (
            {"number": 7, "state": "closed", "merged": False},
            {"number": 7, "state": "closed", "merged": True},
        ):
            calls = []

            def api(method, route, body=None, pr=pr, calls=calls):
                calls.append(method)
                return 200, pr

            with patch.object(gateway, "api", api):
                ok, _ = gateway.close_pull_request(self.close)
            self.assertFalse(ok)
            self.assertEqual(calls, ["GET"])

    def test_tool_result_shape(self) -> None:
        msg = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "close_pull_request", "arguments": self.close},
        }
        with patch.object(gateway, "close_pull_request", lambda a: (True, "{}")):
            status, body, session = gateway.local(msg, "abc-1")
        self.assertEqual((status, session), (200, "abc-1"))
        self.assertEqual(body["id"], 3)
        self.assertFalse(body["result"]["isError"])
        with self.assertRaises(ValueError):
            gateway.local(msg, "bad session")
