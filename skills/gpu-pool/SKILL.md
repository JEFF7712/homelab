---
name: gpu-pool
description: Run a job on the shared GPU pool (gpu.rupan.dev), which spans the homelab's GPUs and friends' PCs. Use when someone wants to run something on a GPU (training, inference, rendering, CUDA code), check which GPUs are free, or follow, cancel or fetch the results of a GPU job.
---

# GPU pool

Rupan, Sam and friends share one queue. **Read `gitops/gpu-hub/app/agents.md` in this repository first** (also at https://gpu.rupan.dev/agents.md): it covers submitting, saving progress, interruptions, priorities and who goes first.

In this repository, `just gpu-pool` is the `gpu-pool` command from those instructions:

```sh
just gpu-pool status
just gpu-pool put ./project project
just gpu-pool run --detach --gpu-memory 8 --input project IMAGE -- python /work/project/main.py
just gpu-pool wait JOB
just gpu-pool get jobs/JOB ./results
```

If it has no key, ask the person you work for to make one under "Keys for your agents" on the website and run `just gpu-pool login`. Do not use their own key.

## Which tool

- Default: `just gpu-pool`.
- `just gpu-run` (`docs/runbooks/gpu-jobs.md`) only for work that needs a claim of an app in the cluster or a private `registry.rupan.dev/apps/` image. It needs Rupan's cluster access and does not count towards anyone's balance.
- `scripts/gpu_pool.py` is the old tool for Sam's `gpu-sam` namespace. Do not start new work with it.
