"""Terminal notebook integration with a temporary hub and simulated cluster."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
from unittest import mock

from scripts.gpu_node import gpu_notebook as notebook
from tests import test_gpu_hub as support


class NotebookTests(support.HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.root / "session.json"
        self.hub.set_cluster_machines(
            [
                {"name": node, "gpu": "T600", "gpu_gib": 4, "owner": "rupan"}
                for node in notebook.MACHINES
            ]
        )
        self.hub.db.execute("update machines set last_seen=?,memory_gib=3", (self.now,))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.book = notebook.Notebook(self.alex, self.path, "homelab-05", support.IMAGE)

    def execute(self, interrupted: bool = False) -> int:
        self.hub.schedule()
        job = self.book.current()
        row = self.hub.job(self.hub.person(self.alex.key), job)
        self.assertEqual(row["machine"], "homelab-05")
        self.assertEqual(row["state"], "starting")
        spec = self.hub.spec(row)
        api = support.cli.Api(self.url, spec["token"])
        work = self.root / f"{job}-{row['attempt']}"
        support.cli.fetch_inputs(api, job, spec["inputs"], work)
        self.hub.running(job, row["attempt"])
        folder = work / "jobs" / job
        # Only the fixed cell strings below run in this temporary directory.
        # Keep credentials and the developer environment out of the subprocess.
        result = subprocess.run(
            [sys.executable, *spec["command"][1:]],
            cwd=work,
            env={"JOB_ID": job, "JOB_DIR": str(folder)},
            capture_output=True,
            timeout=15,
        )
        self.hub.write_log(job, None, result.stdout + result.stderr)
        support.cli.upload_tree(
            api, folder, f"jobs/{job}", mirror=True, final=not interrupted
        )
        self.hub.finish(job, row["attempt"], result.returncode, interrupted=interrupted)
        return result.returncode

    def test_session_reopens_and_preserves_data_files_and_logs(self) -> None:
        first = self.book.submit('state["n"]=41\n(files/"flag").write_text("ready")')
        with self.assertRaises(support.cli.Failure):
            self.book.submit("raise Exception()")
        self.assertEqual(self.execute(), 0)
        self.book = notebook.Notebook(self.alex, self.path)
        self.book.wait()
        self.assertEqual(self.book.session["head"], first)
        second = self.book.submit(
            'assert (files/"flag").read_text()=="ready"\nstate["n"]+=1\nprint(state["n"])'
        )
        self.assertEqual(self.execute(), 0)
        self.book.wait()
        with contextlib.redirect_stdout(io.StringIO()) as log:
            self.book.logs()
        self.assertIn("42", log.getvalue())
        self.assertEqual(self.book.session["head"], second)
        self.assertNotIn(self.alex.key, self.path.read_text())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_interruption_restarts_from_explicit_checkpoint(self) -> None:
        job = self.book.submit(
            'if not resuming:\n    state["n"]=9\n    checkpoint()\n    raise SystemExit(143)\nassert state["n"]==9'
        )
        self.assertEqual(self.execute(interrupted=True), 143)
        self.assertEqual(self.state(self.alex, job), "queued")
        self.assertEqual(self.execute(), 0)
        self.book.wait()
        self.assertEqual(json.loads(self.path.read_text())["head"], job)

    def test_bad_state_and_cancellation_preserve_previous_cell(self) -> None:
        first = self.book.submit("state['saved']=True")
        self.assertEqual(self.execute(), 0)
        self.book.wait()
        self.book.submit("state['bad']=float('nan')")
        self.assertNotEqual(self.execute(), 0)
        self.book.wait()
        self.assertEqual(self.book.session["head"], first)
        with mock.patch(
            "builtins.input", side_effect=["print(42)", ":send", ":cancel", ":quit"]
        ):
            notebook.interact(self.book)
        self.assertEqual(self.state(self.alex, self.book.current()), "canceled")
        self.assertEqual(self.book.session["head"], first)

    def test_wrong_account_non_cluster_and_non_lab_are_rejected(self) -> None:
        with self.assertRaises(support.cli.Failure):
            notebook.Notebook(self.sam, self.path)
        with self.assertRaises(support.cli.Failure):
            notebook.Notebook(self.alex, self.root / "bad", "sam-pc", support.IMAGE)
        self.hub.db.execute("update machines set kind='helper'")
        with self.assertRaises(support.cli.Failure):
            self.book.submit("pass")
        self.assertEqual(self.hub.all("select * from jobs"), [])
