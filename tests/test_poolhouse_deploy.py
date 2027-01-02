import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any

from scripts.ci import poolhouse_deploy as deploy

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40


def program(serial: int, schema: int | None = 3, text: str = "") -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        # A ZipInfo without a date has a fixed one, so equal programs have equal bytes.
        archive.writestr(zipfile.ZipInfo("compute_pool/serial"), str(serial))
        line = f"SCHEMA_VERSION = {schema}\n" if schema is not None else ""
        archive.writestr(zipfile.ZipInfo("compute_pool/state.py"), line + text)
    return data.getvalue()


def git(folder: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(folder), *args],
        capture_output=True,
        text=True,
        check=True,
    )


class FakeCheckout:
    """A real clone of a throwaway homelab."""

    def __init__(self, remote: Path, path: Path) -> None:
        self.path = path
        subprocess.run(["git", "clone", "-q", str(remote), str(path)], check=True)

    def git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=self.path,
            capture_output=True,
            text=True,
            check=check,
        )


class FakeForgejo:
    def __init__(self) -> None:
        self.pulls: list[dict[str, Any]] = []

    def call(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        if method == "GET":
            return [p for p in self.pulls if f"state={p['state']}" in path]
        assert body is not None
        if method == "PATCH":
            number = int(path.rsplit("/", 1)[1])
            self.pulls[number - 1] |= body
            return self.pulls[number - 1]
        number = len(self.pulls) + 1
        pull = {
            "number": number,
            "state": "open",
            "merged": False,
            "head": {"ref": body["head"]},
            "html_url": f"https://git/pulls/{number}",
            "body": body["body"],
        }
        self.pulls.append(pull)
        return pull


class DeployTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.remote, seed = self.work / "remote.git", self.work / "seed"
        subprocess.run(
            ["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True
        )
        subprocess.run(["git", "clone", "-q", str(self.remote), str(seed)], check=True)
        (seed / deploy.SITE).mkdir(parents=True)
        (seed / deploy.SITE / "files.yaml").write_text("old")
        (seed / deploy.PROGRAM).parent.mkdir(parents=True)
        (seed / deploy.PROGRAM).write_bytes(program(10))
        for path in deploy.CONSUMERS:
            (seed / path).write_text('  compute-pool/code: "0123456789ab"\n')
        git(seed, "checkout", "-q", "-B", "main")
        git(seed, "add", "gitops")
        git(seed, "commit", "-qm", "seed")
        git(seed, "push", "-q", "origin", "main")
        self.seed = seed
        self.site = self.work / "site"
        self.site.mkdir()
        (self.site / "index.html").write_text("one")
        self.checkout = FakeCheckout(self.remote, self.work / "homelab")
        self.forgejo = FakeForgejo()
        self.finished: list[int] = []
        original = deploy.propose.__kwdefaults__["finish"]
        deploy.propose.__kwdefaults__["finish"] = self.finish
        self.addCleanup(deploy.propose.__kwdefaults__.update, finish=original)

    def finish(self, _token: str, pull: dict[str, Any]) -> None:
        self.finished.append(pull["number"])
        pull |= {"state": "closed", "merged": True}
        git(self.seed, "fetch", "-q", "origin", "main", pull["head"]["ref"])
        git(self.seed, "checkout", "-q", "-B", "main", "origin/main")
        git(self.seed, "merge", "-q", "-m", "m", f"origin/{pull['head']['ref']}")
        git(self.seed, "push", "-q", "origin", "main")

    def run_with(self, data: bytes) -> list[str]:
        path = self.work / "new.pyz"
        path.write_bytes(data)
        return deploy.deploy(self.checkout, self.forgejo, "token", SHA, self.site, path)

    def live(self, path: str) -> bytes:
        return subprocess.check_output(
            ["git", "-C", str(self.remote), "show", f"main:{path}"]
        )

    def test_both_parts_are_merged_once(self) -> None:
        new = program(11)
        self.run_with(new)
        self.assertEqual(self.finished, [1, 2])
        self.assertEqual(self.live(deploy.PROGRAM), new)
        code = deploy.hashlib.sha256(new).hexdigest()[:12]
        for path in deploy.CONSUMERS:
            self.assertIn(code.encode(), self.live(path))
        self.assertIn(b"poolhouse-files", self.live(f"{deploy.SITE}/files.yaml"))
        self.assertEqual(self.run_with(new), ["site: current", "pool: current"])
        self.assertEqual(self.finished, [1, 2])

    def test_an_older_program_never_replaces_a_newer_one(self) -> None:
        self.assertIn("as new as", self.run_with(program(9))[1])
        self.assertIn("as new as", self.run_with(program(10, text="#"))[1])
        self.assertEqual(self.live(deploy.PROGRAM), program(10))

    def test_a_rollback_is_not_undone(self) -> None:
        self.run_with(program(11))
        git(self.seed, "checkout", "-q", "-B", "main", "origin/main")
        (self.seed / deploy.PROGRAM).write_bytes(program(10))
        git(self.seed, "commit", "-qam", "roll back")
        git(self.seed, "push", "-q", "origin", "main")
        self.assertIn("then replaced", self.run_with(program(11))[1])
        self.assertEqual(self.live(deploy.PROGRAM), program(10))

    def test_a_new_or_unknown_schema_waits_for_a_person(self) -> None:
        for schema in (4, None):
            self.finished.clear()
            done = self.run_with(program(11, schema))
            self.assertIn("waits for a person", done[1])
            self.assertIn("separate backup", self.forgejo.pulls[-1]["body"])
            self.assertEqual(self.live(deploy.PROGRAM), program(10))
        open_pulls = [p for p in self.forgejo.pulls if p["state"] == "open"]
        self.assertEqual(len(open_pulls), 1)
        count = len(self.forgejo.pulls)
        self.run_with(program(11, None))
        self.assertEqual(len(self.forgejo.pulls), count)

    def test_a_waiting_proposal_follows_main(self) -> None:
        self.run_with(program(11, 4))
        name = self.forgejo.pulls[-1]["head"]["ref"]
        count = len(self.forgejo.pulls)

        def tip(ref: str) -> str:
            return git(self.remote, "rev-parse", ref).stdout.strip()

        first = tip(name)
        self.run_with(program(11, 4))
        self.assertEqual(tip(name), first)
        git(self.seed, "fetch", "-q", "origin")
        git(self.seed, "checkout", "-q", "-B", "main", "origin/main")
        git(self.seed, "commit", "-q", "--allow-empty", "-m", "other work")
        git(self.seed, "push", "-q", "origin", "main")
        self.run_with(program(11, 4))
        self.assertEqual(tip(f"{name}^"), tip("main"))
        self.assertEqual(len(self.forgejo.pulls), count)

    def test_a_proposal_overtaken_by_main_starts_again(self) -> None:
        path = self.work / "new.pyz"
        path.write_bytes(program(11))
        refused: list[int] = []

        def finish(token: str, pull: dict[str, Any]) -> None:
            if len(refused) < moves:
                refused.append(pull["number"])
                git(self.seed, "fetch", "-q", "origin")
                git(self.seed, "checkout", "-q", "-B", "main", "origin/main")
                git(self.seed, "commit", "-q", "--allow-empty", "-m", "other work")
                git(self.seed, "push", "-q", "origin", "main")
                raise ValueError("behind main")
            if broken:
                refused.append(pull["number"])
                raise ValueError("a check failed")
            self.finish(token, pull)

        deploy.propose.__kwdefaults__["finish"] = finish
        args = (self.checkout, self.forgejo, "token", SHA, self.site, path)
        moves, broken = 1, True
        with self.assertRaisesRegex(ValueError, "a check failed"):
            deploy.deploy_to_latest(*args)
        self.assertEqual(len(refused), 2)
        moves, broken = 99, False
        refused.clear()
        with self.assertRaisesRegex(ValueError, "behind main"):
            deploy.deploy_to_latest(*args)
        self.assertEqual(len(refused), deploy.ATTEMPTS)
        moves = 1
        refused.clear()
        deploy.deploy_to_latest(*args)
        self.assertEqual(self.live(deploy.PROGRAM), program(11))
        self.assertEqual(len(self.forgejo.pulls), 2)

    def test_a_closed_proposal_stays_closed(self) -> None:
        self.run_with(program(11, 4))
        self.forgejo.pulls[-1]["state"] = "closed"
        self.assertIn("was closed", self.run_with(program(11, 4))[1])

    def test_only_a_passed_check_deploys(self) -> None:
        def run(number: int, status: str, conclusion: str | None, **other: Any) -> Any:
            return {
                "id": number,
                "name": "passed",
                "status": status,
                "conclusion": conclusion,
                "app": {"slug": "github-actions"},
            } | other

        state = deploy.check_state
        passed = run(1, "completed", "success")
        self.assertEqual(state([]), "pending")
        self.assertEqual(state([passed]), "success")
        self.assertEqual(state([run(2, "in_progress", None), passed]), "pending")
        self.assertEqual(state([passed, run(2, "completed", "failure")]), "failure")
        self.assertEqual(state([run(1, "completed", "skipped")]), "failure")
        self.assertEqual(
            state([run(1, "completed", "success", app={"slug": "other"})]), "pending"
        )

    def test_the_manifests_hold_what_it_changes(self) -> None:
        files = deploy.program_files(ROOT, ROOT / deploy.PROGRAM)
        for path, data in files.items():
            self.assertEqual(data, (ROOT / path).read_bytes(), path)
        serial, schema = deploy.facts(ROOT / deploy.PROGRAM)
        self.assertGreater(serial, 0)
        self.assertIsNotNone(schema)

    def test_the_operation(self) -> None:
        catalog = json.loads((ROOT / "config/ci/operations.json").read_text())
        operation = catalog["poolhouse-deploy"]
        self.assertTrue(operation["mutation"] and operation["agent"])
        self.assertFalse(operation["automatic"])
        self.assertEqual(
            operation["environment"]["FORGEJO_PUBLISH_TOKEN"],
            {"from_secret": "forgejo_publish_token"},
        )


if __name__ == "__main__":
    unittest.main()
