import importlib
import io
import json
import sys
import tarfile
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
    snapshot = importlib.import_module("snapshot")
    compact = importlib.import_module("compact")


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


def archive(files: dict[str, bytes]) -> io.BytesIO:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo("homelab/" + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("homelab/link.txt")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    stream.seek(0)
    return stream


class Browse(unittest.TestCase):
    base = {"owner": "JEFF7712", "repo": "homelab"}

    def setUp(self) -> None:
        self.files = snapshot.load(
            archive(
                {
                    "flake/a.nix": b"one\nFind Me here\n",
                    "docs/b.md": b"find me\nfind me\n",
                    "secrets/key.yaml": b"find me\n",
                    "config/sops.yaml": b"find me\n",
                    "flake/image.bin": b"\0find me\n",
                }
            ),
            gateway.readable,
        )

    def test_secret_paths_and_links_are_never_loaded(self) -> None:
        self.assertEqual(
            self.files.paths, ["docs/b.md", "flake/a.nix", "flake/image.bin"]
        )
        self.assertEqual(set(self.files.text), {"docs/b.md", "flake/a.nix"})

    def test_search(self) -> None:
        self.assertEqual(
            snapshot.search(self.files, "find me", "", "", 2).splitlines(),
            [
                "3 matching lines in 2 files, showing 1 to 2. More: offset=2",
                "docs/b.md:1: find me",
                "docs/b.md:2: find me",
            ],
        )
        for where in (("flake", ""), ("", "*.nix")):
            self.assertIn(
                "flake/a.nix:2: Find Me here",
                snapshot.search(self.files, "find me", *where, 9),
            )
        self.assertTrue(
            snapshot.search(self.files, "f.nd", "", "", 9).startswith("0 matching")
        )

    def test_scope(self) -> None:
        good = dict(self.base, query="find me")
        gateway.check("search_code", dict(good, ref="main", path="flake", glob="*.nix"))
        gateway.check("list_files", self.base)
        for extra in (
            {"repo": "infra"},
            {"owner": "else"},
            {"ref": "other"},
            {"path": "secrets"},
            {"path": "../etc"},
            {"query": "x"},
            {"query": "a\nb"},
            {"limit": 0},
            {"limit": 201},
            {"limit": True},
            {"regex": True},
        ):
            with self.assertRaises(ValueError):
                gateway.check("search_code", {**good, **extra})

    def test_pages_cover_everything_once(self) -> None:
        rows = []
        for offset in range(3):
            text = snapshot.search(self.files, "find me", "", "", 1, offset)
            rows += text.splitlines()[1:]
        self.assertEqual(len(set(rows)), 3)
        self.assertNotIn("More", text)

    def test_long_lines_show_the_match(self) -> None:
        line = b"a" * 900 + b"needle" + b"b" * 900
        text = snapshot.excerpt(line, 900)
        self.assertIn("needle", text)
        self.assertTrue(text.startswith("[...]") and text.endswith("[...]"))
        self.assertEqual(snapshot.excerpt(b"short", 0), "short")

    def test_batch_read(self) -> None:
        text = snapshot.read_files(self.files, ["docs/b.md", "flake/image.bin", "x"])
        self.assertIn("=== docs/b.md\nfind me", text)
        self.assertIn("image.bin: binary", text)
        self.assertIn("x: not found", text)
        with patch.object(snapshot, "READ_BYTES", 3):
            self.assertIn("left out", snapshot.read_files(self.files, ["docs/b.md"]))
        gateway.check("get_files", dict(self.base, paths=["README.md"]))
        for paths in ([], ["a"] * 21, "README.md", ["secrets/key.yaml"], [1]):
            with self.assertRaises((ValueError, TypeError)):
                gateway.check("get_files", dict(self.base, paths=paths))

    def test_refusals_are_named(self) -> None:
        for extra, code in (
            ({"path": "secrets"}, "POLICY_DENIED"),
            ({"repo": "infra"}, "POLICY_DENIED"),
            ({"ref": "268df88565f7"}, "INVALID_REF"),
            ({"limit": 0}, "INVALID_ARGUMENT"),
        ):
            with self.assertRaisesRegex(gateway.Denied, code):
                gateway.check("list_files", {**self.base, **extra})
        self.assertIn("NOT_FOUND", gateway.explain("The target couldn't be found."))
        self.assertIn("LINE_RANGE", gateway.explain("start_line (9) is after"))

    def test_commit_status_of_a_pr(self) -> None:
        sha = "a" * 40
        check = {"context": "ci", "status": "failure", "creator": {"login": "x"}}
        replies = [
            (200, {"head": {"sha": sha}}),
            (200, {"state": "failure", "statuses": [check]}),
        ]
        args = dict(self.base, index=7)
        gateway.check("get_commit_status", args)
        with patch.object(gateway, "api", side_effect=replies) as api:
            ok, text = gateway.commit_status(args)
        self.assertTrue(ok)
        self.assertEqual(json.loads(text)["state"], "failure")
        self.assertIn(sha, api.call_args.args[1])

    def test_commit_is_downloaded_once(self) -> None:
        sha = "a" * 40
        with (
            patch.object(gateway, "snapshots", snapshot.Cache()),
            patch.object(gateway, "api", return_value=(200, [{"sha": sha}])),
            patch.object(gateway, "fetch_snapshot", return_value=self.files) as fetch,
        ):
            for _ in range(2):
                ok, text = gateway.browse("list_files", dict(self.base))
                self.assertTrue(ok)
                self.assertIn("flake/a.nix", text)
        fetch.assert_called_once_with("homelab", sha)

    def test_failures_are_reported(self) -> None:
        with patch.object(gateway, "api", return_value=(404, None)):
            self.assertFalse(gateway.browse("list_files", dict(self.base))[0])
        with self.assertRaises(OSError):
            snapshot.load(io.BytesIO(b"not an archive"), gateway.readable)

    def test_reads_are_marked(self) -> None:
        for name in gateway.ALLOWED | set(gateway.LOCAL):
            hints = gateway.describe({"name": name})["annotations"]
            writes = ("create_", "update_", "change_", "merge_", "close_")
            self.assertEqual(hints["readOnlyHint"], not name.startswith(writes), name)


class Compact(unittest.TestCase):
    def run_tool(self, tool: str, text: str) -> str:
        result = {"content": [{"type": "text", "text": text}]}
        return compact.compact(tool, result)["content"][0]["text"]

    def test_pull_request_keeps_what_matters(self) -> None:
        side = {"label": "x", "ref": "main", "sha": "b" * 40, "repo": {"id": 1}}
        pr = {
            "number": 7,
            "url": "u",
            "html_url": "h",
            "title": "t",
            "body": "b" * 900,
            "user": {"login": "claude", "avatar_url": "a"},
            "merged": False,
            "milestone": None,
            "labels": [{"name": "bug", "color": "f00"}],
            "head": side,
            "base": side,
        }
        text = json.dumps({"Result": [pr]})
        (got,) = json.loads(self.run_tool("list_repo_pull_requests", text))
        self.assertTrue(got.pop("body").endswith("[cut, get it by index]"))
        ref = {"ref": "main", "sha": "b" * 40}
        self.assertEqual(
            got,
            {
                "number": 7,
                "html_url": "h",
                "title": "t",
                "user": "claude",
                "merged": False,
                "labels": ["bug"],
                "head": ref,
                "base": ref,
            },
        )
        one = json.dumps({"Result": pr})
        full = json.loads(self.run_tool("get_pull_request_by_index", one))
        self.assertEqual(full["body"], "b" * 900)

    def test_written_commit_keeps_its_sha(self) -> None:
        text = json.dumps(
            {"Result": {"commit": {"sha": "c" * 40, "message": "m\n\nb"}}}
        )
        self.assertEqual(
            json.loads(self.run_tool("change_files", text)),
            {"commit": {"sha": "c" * 40, "message": "m"}},
        )

    def test_content_and_plain_text_pass_unchanged(self) -> None:
        text = json.dumps({"Result": {"url": "u", "content": ""}})
        self.assertEqual(self.run_tool("get_file_content", text), text)
        text = json.dumps({"Result": '{"a": null}\n'})
        self.assertEqual(self.run_tool("get_file_content", text), '{"a": null}\n')
        self.assertEqual(self.run_tool("list_branches", "plain"), "plain")
