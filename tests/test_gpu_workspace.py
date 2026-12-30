"""Exercise actual hub submission and persistence with offline kubectl and editor doubles."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from unittest import mock

from scripts import gpu_sdk as gpu
from scripts import gpu_workspace as workspace
from scripts.gpu_workspace import server
from tests import test_gpu_hub as support


class WorkspaceTests(support.HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.hub.set_cluster_machines(
            [{"name": "homelab-04", "owner": "alex", "gpu": "T600", "gpu_gib": 4}]
        )
        self.hub.db.execute("update machines set last_seen=?,memory_gib=6", (self.now,))
        self.client = gpu.Client(self.alex)
        self.job = workspace.launch(self.client, "code", "homelab-04", support.IMAGE)
        self.hub.schedule()
        self.spec = self.hub.spec(
            self.hub.one("select * from jobs where id=?", self.job.id)
        )
        self.hub.running(self.job.id, 1)

    def test_attach_identity_and_local_only_binding(self) -> None:
        identity = f"{self.job.id}\nhomelab-04\n{json.dumps(self.spec['command'])}"
        token = "a" * 64
        with (
            mock.patch.object(workspace, "_kubectl", side_effect=[identity, token]),
            mock.patch.object(workspace.subprocess, "Popen") as popen,
            mock.patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            tunnel = popen.return_value.__enter__.return_value
            tunnel.stdout = io.StringIO("Forwarding from 127.0.0.1:9123 -> 8888\n")
            tunnel.wait.return_value = 0
            workspace.attach(self.job, 9123)
            self.assertEqual(
                popen.call_args.args[0],
                [
                    *workspace.KUBE,
                    "port-forward",
                    "--address",
                    "127.0.0.1",
                    f"pod/gpu-run-hub-{self.job.id}-1",
                    "9123:8888",
                ],
            )
            self.assertNotIn(token, output.getvalue())
            self.assertFalse(
                Path(output.getvalue().splitlines()[0].split()[-1]).exists()
            )
        with mock.patch.object(
            workspace, "_kubectl", return_value=identity.replace("homelab-04", "other")
        ) as kube:
            with self.assertRaises(gpu.Error):
                workspace.attach(self.job, 8888)
            self.assertEqual(kube.call_count, 1)
            with self.assertRaises(support.cli.HubError):
                workspace.attach(gpu.Client(self.sam).job(self.job.id), 8888)
            self.assertEqual(kube.call_count, 1)
        with self.assertRaises(ValueError):
            workspace.launch(self.client, "jupyter", "desktop", support.IMAGE)

    def test_resume_requires_verified_output(self) -> None:
        with self.assertRaises(TimeoutError):
            workspace.launch(
                self.client, "jupyter", "homelab-04", support.IMAGE, resume=self.job.id
            )
        out = self.root / "out"
        out.mkdir()
        (out / "workspace-info.json").write_text('{"format":1}')
        api = support.cli.Api(self.url, self.spec["token"])
        support.cli.upload_tree(api, out, self.job.path, mirror=True, final=True)
        self.hub.finish(self.job.id, 1, 0)
        job = workspace.launch(
            self.client, "jupyter", "homelab-04", support.IMAGE, resume=self.job.id
        )
        row = self.hub.one("select inputs from jobs where id=?", job.id)
        self.assertEqual(json.loads(row["inputs"]), [self.job.path])

    def test_editor_credentials_outside_snapshot(self) -> None:
        for kind, key in [("jupyter", "JUPYTER_TOKEN"), ("code", "PASSWORD")]:
            root = self.root / kind
            out = root / "out"
            source = root / "jobs" / "aaaaaaaa" / "workspace"
            source.mkdir(parents=True)
            (source / "data.txt").write_text("checkpoint")
            (root / "gpu-workspace.stop").touch()

            def redirect(path: str) -> Path:
                return (
                    root / Path(path).name
                    if path.startswith("/tmp/gpu-workspace")
                    else root / path
                )

            with (
                mock.patch.object(server, "Path", side_effect=redirect),
                mock.patch.dict(os.environ, JOB_DIR=str(out)),
                mock.patch.object(server.signal, "signal"),
                mock.patch.object(server.subprocess, "Popen") as popen,
            ):
                child = popen.return_value.__enter__.return_value
                child.poll.side_effect = [None, 0]
                self.assertEqual(server.serve(kind, "aaaaaaaa"), 0)
                self.assertNotIn(os.environ[key], str(popen.call_args))
                self.assertEqual(len(os.environ[key]), 64)
                self.assertFalse((root / "gpu-workspace.token").exists())
                self.assertEqual((out / "workspace/data.txt").read_text(), "checkpoint")
                self.assertEqual(
                    [f.name for f in out.rglob("*") if f.is_file()],
                    ["workspace-info.json", "data.txt"],
                )
