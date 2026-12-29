---
name: gpu-pool
description: Run a job on the shared homelab GPU pool as Sam. Use when Sam or Sam's agent wants to run something on a GPU (training, inference, rendering, CUDA code), check which GPUs are free, or follow, cancel or fetch the results of a GPU job.
---

# GPU pool

The pool runs container Jobs, each with one whole GPU. A Job waits in the queue until a GPU is free. The tool is one Python script that needs `kubectl` and Sam's cluster login; run it from the root of this repository.

```sh
python3 scripts/gpu_pool.py status                     # GPUs and Sam's Jobs
python3 scripts/gpu_pool.py put ./project project      # upload to /work/project
python3 scripts/gpu_pool.py run --detach --memory 2Gi IMAGE -- python /work/project/main.py
python3 scripts/gpu_pool.py wait JOB                   # follow; exits with the Job's status
python3 scripts/gpu_pool.py get project/out ./out      # download results
python3 scripts/gpu_pool.py rm project                 # clean up
```

`logs JOB` prints the output so far, `cancel JOB` stops a Job, `ls [DIR]` lists files.

## Procedure

1. Run `status`. Check that the work fits the cards listed in `docs/runbooks/gpu-jobs.md`; GPU memory is the usual limit.
2. Upload code and data with `put`. Do not upload credentials.
3. Submit with `run --detach` and keep the Job name it prints. Options go before the image: `--gpu-memory 8` (wait for a GPU with at least 8 GB, which means Sam's 12 GB card), `--memory` (default 2Gi, system RAM, a hard limit), `--priority low|normal|high` (default normal), `--cpu`, `--max-hours` (default 6), `--env NAME=VALUE`.
4. Run `wait JOB`. A waiting Job prints the reason. Do not submit it again.
5. Fetch results with `get`, then `rm` what is no longer needed.

## Rules for Jobs

- Write results to `/work`. Everything else is lost when the Job ends.
- Jobs run as uid 1000, not root, so `apt install` fails. Use an image that already has the dependencies, or `pip install --user`.
- Images come from public registries: Docker Hub, `ghcr.io`, `quay.io`, `nvcr.io`. Pin a digest (`name@sha256:...`). Use a Debian or Ubuntu based one: NVIDIA's libraries and `nvidia-smi` do not run on Alpine. The registry keeps every image it fetches, so reuse one rather than trying many.
- The network allows DNS and public HTTPS only.
- Keep model caches between Jobs with `--env HF_HOME=/work/cache/huggingface`.
- Sam's PC (`sam-pc`) takes Jobs only while it is on and Sam is not gaming.
- Ask for no more `--memory` than needed. A node must have that much free or the Job keeps waiting.

## Priority

Use `low` for work that can wait, such as batches, and `normal` otherwise. Use `high` only when Sam or Rupan asks for it: it interrupts the other person's Jobs and the lab's AI server.

## Interruptions

A higher priority or a pause on Sam's PC can stop a Job at any time. It gets SIGTERM and 30 seconds, then goes back in the queue by itself and starts its command again. Do not resubmit it. For anything longer than a few minutes:

- Save progress to `$JOB_DIR` regularly, and load the newest save at the start. The folder is `/work/jobs/JOB` and is the same for every attempt. Write to a temporary name and rename, so an interrupted save is never loaded.
- If the program handles SIGTERM, exit with an error status such as 143 after saving. Exit 0 means the Job is finished.
- With `sh -c`, end with `exec`, for example `sh -c 'cd /work/project && exec python train.py'`, or the signal does not reach the program.
- Delete `jobs/JOB` with `rm` once the results are fetched.
