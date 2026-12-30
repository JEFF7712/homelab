# Distributed training on the two lab GPUs

Use [GPU SDK](gpu-sdk.md) credentials and set TORCH_IMAGE to a trusted,
digest-pinned public image with Python and CUDA-enabled PyTorch compatible
with both lab GPUs. The example fits a line with slope 3 and intercept 2
on two interleaved shards of synthetic data.

```sh
scripts/dev python -m scripts.gpu_workspace.training --image "$TORCH_IMAGE" \
  --checkpoint ./regression.json --rounds 2
scripts/dev python -m scripts.gpu_workspace.training --image "$TORCH_IMAGE" \
  --checkpoint ./regression.json --rounds 4 --resume
```

The local coordinator submits two separate jobs per round, one pinned to
homelab-04 and one to homelab-05. They can queue independently and run in
parallel when available. Both must finish with verified results before the
coordinator combines the weights using sample counts. All communication goes
through hub artifacts. No pod ingress, direct peer links or laptop GPU are
used. This is synchronous federated averaging for small models. It does
not provide NCCL collectives, distributed autograd or gang scheduling.

For a custom training step, put a named, self-contained Python function
in a source file and import dependencies inside it. The function receives
a zero-based rank, world size, zero-based round and starting weight vector.
Return a positive integer sample count and a JSON list of updated finite
weights with the same dimensions. For example, with a module installed in
your image and a local coordinator script run from the repository:

```python
import os
from pathlib import Path

from scripts import gpu_sdk as gpu
from scripts.gpu_workspace.training import train

def train_rank(rank, world_size, step, weights):
    from my_project import load_shard, fit_epoch
    data = load_shard(rank, world_size)
    return {"samples": len(data), "weights": fit_epoch(data, step, weights).tolist()}

weights = train(train_rank, [0.0] * 32, client=gpu.Client(),
                image=os.environ["TRAIN_IMAGE"], experiment="classifier",
                checkpoint=Path("classifier.json"), rounds=5)
```

Each rank has a one-hour execution budget. The coordinator applies a
one-hour default deadline per round including queue time and attempts to
cancel outstanding jobs on exceptions or Ctrl-C. Check printed job IDs
after a network failure or process kill. Use one coordinator per checkpoint
path and keep that file private. Resume accepts a matching worker, image,
experiment and starting vector. The requested round count includes rounds
already completed. A partial round may need to run again. Up to 100 rounds
and 16,384 weights per vector are supported. SDK inputs, results and
experiment records consume hub storage and remain subject to retention.
