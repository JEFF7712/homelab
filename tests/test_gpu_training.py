"""Offline two-rank federated training against the loopback GPU hub."""

from __future__ import annotations

import json
from unittest import mock

from scripts import gpu_sdk as gpu
from scripts.gpu_workspace import training
from tests import test_gpu_hub as support
from tests import test_gpu_sdk as sdk


def increment(rank: int, world: int, step: int, weights: list[float]) -> dict:
    assert world == 2
    return {"weights": [weights[0] + rank + step], "samples": 1 + rank * 2}


class TrainingTests(support.HubCase):
    def setUp(self) -> None:
        super().setUp()
        self.hub.set_cluster_machines(
            [
                {"name": node, "owner": "alex", "gpu": "T600", "gpu_gib": 4}
                for node in gpu.LAB_NODES
            ]
        )
        self.hub.db.execute("update machines set last_seen=?,memory_gib=6", (self.now,))
        self.client = gpu.Client(self.alex)
        self.checkpoint = self.root / "state.json"

    def test_two_shards_and_resume(self) -> None:
        result = gpu.Job.result
        nodes = []

        def simulate(job: gpu.Job, timeout: float) -> object:
            sdk.SdkTests.execute(self, job)
            nodes.append(job.status()["machine"])
            return result(job, timeout=0)

        with mock.patch.object(gpu.Job, "result", simulate):
            for i, expected in enumerate((0.75, 2.5)):
                weights = training.train(
                    increment,
                    [0.0],
                    client=self.client,
                    image=support.IMAGE,
                    checkpoint=self.checkpoint,
                    rounds=i + 1,
                    resume=bool(i),
                )
                self.assertEqual(weights, [expected])
                checkpoint = json.loads(self.checkpoint.read_text())
                self.assertEqual(checkpoint["completed"], i + 1)
                self.assertEqual(len(set(checkpoint["jobs"])), 2)
        self.assertEqual(nodes, list(gpu.LAB_NODES) * 2)
        with self.assertRaises(ValueError):
            training.train(
                increment,
                [1.0],
                client=self.client,
                image=support.IMAGE,
                checkpoint=self.checkpoint,
                rounds=3,
                resume=True,
            )

    def test_timeout_releases_both_jobs(self) -> None:
        with (
            mock.patch.object(gpu.Job, "result", side_effect=TimeoutError),
            self.assertRaises(TimeoutError),
        ):
            training.train(
                increment,
                [0.0],
                client=self.client,
                image=support.IMAGE,
                checkpoint=self.checkpoint,
                rounds=1,
            )
        self.assertFalse(self.checkpoint.exists())
        self.assertEqual(
            [row["state"] for row in self.hub.db.execute("select state from jobs")],
            ["canceled"] * 2,
        )

    def test_invalid_rank_updates(self) -> None:
        good = {"samples": 1, "weights": [1.0]}
        for bad in [
            {},
            {"samples": 0, "weights": [1.0]},
            {"samples": 1, "weights": [1.0, 0.0]},
            {"samples": 1, "weights": [float("nan")]},
        ]:
            with self.assertRaises(ValueError):
                training.average([good, bad], 1)
