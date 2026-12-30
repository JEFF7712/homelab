"""Two-lab-node synchronous federated averaging through verified SDK artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts import gpu_sdk as gpu
from scripts.gpu_sdk import snapshot


def _vector(value: Any) -> list[float]:
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= 16384
        or not all(type(x) in (int, float) and -1e100 <= x <= 1e100 for x in value)
    ):
        raise ValueError("expected 1 to 16384 finite weights of magnitude <= 1e100")
    return [float(x) for x in value]


def average(reports: list[dict[str, Any]], dimension: int) -> list[float]:
    if len(reports) != len(gpu.LAB_NODES):
        raise ValueError("one update required per rank")
    total = 0
    sums = [0.0] * dimension
    for report in reports:
        if not isinstance(report, dict):
            raise TypeError("invalid rank result")
        values = _vector(report.get("weights"))
        n = report.get("samples")
        if len(values) != dimension or type(n) is not int or not 1 <= n <= 2**53:
            raise ValueError("inconsistent dimensions or invalid sample count")
        total += n
        for i, value in enumerate(values):
            sums[i] += value * n
    return _vector([v / total for v in sums])


def train(
    worker: Callable[..., Any],
    initial: list[float],
    *,
    client: gpu.Client,
    image: str,
    checkpoint: Path,
    rounds: int,
    resume: bool = False,
    experiment: str = "fedavg",
    timeout: int = 3600,
) -> list[float]:
    """Run up to a total number of rounds, saving each complete update locally."""
    weights = _vector(initial)
    if not 1 <= rounds <= 100 or not 1 <= timeout <= 86400:
        raise ValueError("choose 1–100 rounds and 1–86400 seconds per round")
    signature = {
        "image": image,
        "experiment": experiment,
        "initial": weights,
        "nodes": list(gpu.LAB_NODES),
        "source": hashlib.sha256(snapshot.source(worker).encode()).hexdigest(),
    }
    start = 0
    if resume:
        saved = json.loads(checkpoint.read_text())
        if saved["configuration"] != signature:
            raise ValueError("checkpoint configuration differs")
        start = saved["completed"]
        restored = _vector(saved["weights"])
        if (
            type(start) is not int
            or not 1 <= start <= rounds
            or len(weights) != len(restored)
        ):
            raise ValueError("invalid checkpoint")
        weights = restored
    elif checkpoint.exists():
        raise FileExistsError("choose a new checkpoint path or use --resume")
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    for node in gpu.LAB_NODES:
        client.plan(machine=node)
    for step in range(start, rounds):
        pending: list[gpu.Job] = []
        ids = []
        reports = []
        deadline = time.monotonic() + timeout
        try:
            for rank, node in enumerate(gpu.LAB_NODES):
                remote = gpu.remote(
                    worker,
                    client=client,
                    image=image,
                    machine=node,
                    experiment=experiment,
                    max_hours=1,
                )
                job = remote.submit(rank, len(gpu.LAB_NODES), step, weights)
                pending.append(job)
                ids.append(job.id)
                print(
                    f"Round {step + 1} rank {rank} on {node} job {job.id}", flush=True
                )
            while pending:
                reports.append(
                    pending[0].result(timeout=max(0, deadline - time.monotonic()))
                )
                pending.pop(0)
        finally:
            for job in pending:
                try:
                    if job.status()["state"] not in ("done", "failed", "canceled"):
                        job.cancel()
                except (gpu.Error, OSError) as exc:
                    print(
                        f"Check {job.id} manually after cancellation error {exc}",
                        file=sys.stderr,
                    )
        weights = average(reports, len(weights))
        record = {
            "configuration": signature,
            "weights": weights,
            "completed": step + 1,
            "jobs": ids,
        }
        with tempfile.TemporaryDirectory(dir=checkpoint.parent) as folder:
            tmp = Path(folder) / "checkpoint"
            tmp.write_text(json.dumps(record, allow_nan=False))
            tmp.chmod(0o600)
            tmp.replace(checkpoint)
    return weights


def regression(
    rank: int, world_size: int, step: int, weights: list[float]
) -> dict[str, Any]:
    """One local epoch of synthetic CUDA linear regression for the CLI demo."""
    import torch  # pyright: ignore[reportMissingImports]

    x = torch.linspace(-1, 1, 4096, device="cuda")[rank::world_size]
    y = 3 * x + 2
    model = torch.tensor(weights, device="cuda", requires_grad=True)
    for _ in range(10):
        loss = (model[0] * x + model[1] - y).square().mean()
        loss.backward()
        with torch.no_grad():
            assert model.grad is not None
            model -= 0.1 * model.grad
            model.grad = None
    return {"weights": model.detach().tolist(), "samples": len(x)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Two-node CUDA linear regression demo")
    parser.add_argument("--image", required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    print(train(regression, [0.0, 0.0], client=gpu.Client(), **vars(args)))
