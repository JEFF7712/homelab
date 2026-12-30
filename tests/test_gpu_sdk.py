"""SDK integration with an isolated key, a loopback GPU hub and a simulated job."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

from scripts import gpu_sdk as gpu
from scripts.gpu_sdk import mcp, snapshot
from tests import test_gpu_hub as support


class SdkTests(support.HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.hub.set_cluster_machines(
            [{"name": "homelab-04", "owner": "alex", "gpu": "T600", "gpu_gib": 4}]
        )
        self.hub.db.execute("update machines set last_seen=?,memory_gib=6", (self.now,))
        key = self.alex.call("POST", "keys", {"label": "sdk", "scope": "isolated"})[
            "key"
        ]
        self.client = gpu.Client(support.cli.Api(self.url, key))

    def execute(self, job: gpu.Job) -> None:
        self.hub.schedule()
        row = self.hub.one("select * from jobs where id=?", job.id)
        self.assertEqual(row["state"], "starting")
        spec = self.hub.spec(row)
        api = support.cli.Api(self.url, spec["token"])
        work = self.root / job.id
        support.cli.fetch_inputs(api, job.id, spec["inputs"], work)
        self.hub.running(job.id, 1)
        out = work / "jobs" / job.id
        name = Path(spec["command"][-1]).relative_to("/work")
        # Execute only the fixed fixture code in this module.
        result = subprocess.run(
            [sys.executable, "-u", str(work / name)],
            cwd=work,
            env={"JOB_DIR": str(out)},
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.hub.write_log(job.id, None, result.stdout)
        support.cli.upload_tree(api, out, job.path, mirror=True, final=True)
        self.hub.finish(job.id, 1, result.returncode)

    def test_remote_roundtrip_and_experiment_scope(self) -> None:
        @gpu.remote(client=self.client, experiment="squares", gpu_gib=4)
        def squares(values, *, scale):
            import os
            from pathlib import Path

            (Path(os.environ["JOB_DIR"]) / "metrics.json").write_text('{"score": 42}')
            print("finished")
            return [n * n * scale for n in values]

        job = squares.submit([2, 3], scale=2)
        with self.assertRaises(TimeoutError):
            job.wait(timeout=0)
        self.execute(job)
        self.assertEqual(job.result(), [8, 18])
        self.assertEqual(job.logs()["text"], "finished\n")
        self.assertEqual(job.attempts()[0]["machine"], "homelab-04")
        (run,) = self.client.runs("squares")
        self.assertTrue(run["options"]["inputs"][0].startswith("agents/"))
        self.assertEqual(run["job"], job.id)
        self.assertEqual(self.client.compare("squares")[0]["metrics"], {"score": 42})
        self.assertEqual(
            job.read("sdk-run.json")["source_sha256"], run["source_sha256"]
        )
        self.assertEqual(gpu.Client(self.sam).runs("squares"), [])

    def test_lender_cannot_be_selected_for_a_lab_experiment(self) -> None:
        self.lend(self.sam, "laptop")
        with self.assertRaises(ValueError):
            self.client.submit("python", ["python"], machine="laptop")
        self.hub.db.execute("update machines set kind='helper' where name='homelab-04'")
        with self.assertRaises(gpu.Error):
            self.client.submit("python", ["python"])
        self.assertEqual(self.hub.all("select * from jobs"), [])

    def test_git_revision_and_versioned_model(self) -> None:
        repo = self.root / "repo"
        repo.mkdir()

        def git(*args: str) -> str:
            return subprocess.run(
                [
                    "git",
                    "-c",
                    "user.email=fixture@example.org",
                    "-c",
                    "user.name=Fixture",
                    *args,
                ],
                cwd=repo,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init", "-q")
        (repo / "train.py").write_text(
            'import os,sys\nfrom pathlib import Path\n(Path(os.environ["JOB_DIR"])/"model.bin").write_bytes(Path("inputs.txt").read_bytes()+sys.argv[1].encode())\n'
        )
        (repo / "inputs.txt").write_text("committed")
        git("add", "train.py", "inputs.txt")
        git("commit", "-m", "fixture")
        (repo / "inputs.txt").write_text("local")
        (repo / ".env").write_text("private")
        job = self.client.project(repo, "train.py", files=["inputs.txt"], argv=["42"])
        self.execute(job)
        self.assertEqual(job.read("sdk-run.json")["revision"], git("rev-parse", "HEAD"))
        self.assertFalse(
            any(".env" in item["path"] for item in self.client.files(self.client.root))
        )
        model = self.client.register_model("demo", job.id, "model.bin")
        self.assertEqual(self.client.models("demo"), [model])
        self.client.fetch_model("demo", model["version"], self.root / "weights")
        self.assertEqual((self.root / "weights").read_bytes(), b"committed42")
        cached = self.root / "weights"
        with mock.patch.object(
            self.client.api, "open", wraps=self.client.api.open
        ) as requests:
            self.client.fetch_model("demo", model["version"], cached)
            self.assertFalse(
                any(
                    call.kwargs.get("query", {}).get("path") == model["path"]
                    and "files/content" in call.args
                    for call in requests.call_args_list
                )
            )
        link = self.root / "linked"
        link.symlink_to(cached)
        with self.assertRaises(FileExistsError):
            self.client.fetch_model("demo", model["version"], link)
        cached.write_bytes(b"committed41")
        with self.assertRaises(FileExistsError):
            self.client.fetch_model("demo", model["version"], cached)
        self.assertEqual(cached.read_bytes(), b"committed41")
        self.write(self.alex, job.path + "/model.bin", b"changed")
        with self.assertRaises(gpu.Error):
            self.client.fetch_model("demo", model["version"], self.root / "replacement")
        self.assertFalse((self.root / "replacement").exists())

    def test_bad_dependencies_and_unsafe_project_paths_do_not_upload(self) -> None:
        (self.root / "train.py").write_text("pass")
        (self.root / "link").symlink_to(self.root / "train.py")
        for name in (
            "link",
            ".git/config",
            ".env",
            "../data",
            "credentials.json",
            "id_rsa",
        ):
            with self.assertRaises(ValueError):
                self.client.project(self.root, "train.py", files=[name], revision=None)
        for requirement in (
            "numpy>=1",
            "-e git+https://example.org",
            "x==2;true",
            "numpy",
        ):
            with self.assertRaises(ValueError):
                self.client.project(
                    self.root, "train.py", requirements=[requirement], revision=None
                )
        self.assertEqual(snapshot.pins(["numpy==2.2.4"]), ["numpy==2.2.4"])
        self.assertEqual(self.client.files(self.client.root), [])

    def test_mcp_stdio_server_uses_hub_and_limits_tool_surface(self) -> None:
        requests = [
            {
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": mcp.VERSION},
            },
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/list"},
            {"id": 3, "method": "tools/call", "params": {"name": "gpu_status"}},
            {
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "gpu_submit",
                    "arguments": {"image": "python", "command": ["python", "-V"]},
                },
            },
            {
                "id": 5,
                "method": "tools/call",
                "params": {"name": "gpu_cancel", "arguments": {"job": "../people/me"}},
            },
            {
                "id": 6,
                "method": "tools/call",
                "params": {"name": "gpu_upload", "arguments": {"path": ".env"}},
            },
        ]
        src = io.StringIO(
            "".join(json.dumps({"jsonrpc": "2.0", **item}) + "\n" for item in requests)
        )
        dst = io.StringIO()
        with mock.patch.object(
            subprocess, "run", side_effect=AssertionError("no local commands")
        ):
            mcp.serve(mcp.Server(self.client), src, dst)
        replies = [json.loads(line) for line in dst.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4, 5, 6])
        self.assertNotIn(self.client.api.key, dst.getvalue())
        self.assertNotIn("keys", dst.getvalue())
        self.assertTrue(replies[4]["result"]["isError"])
        self.assertEqual(replies[5]["error"]["code"], -32602)
        job = json.loads(replies[3]["result"]["content"][0]["text"])["id"]
        self.assertEqual(
            mcp.invoke(self.client, "gpu_job", {"job": job})["state"], "queued"
        )
        mcp.invoke(self.client, "gpu_cancel", {"job": job})
        self.assertEqual(self.client.job(job).status()["state"], "canceled")
