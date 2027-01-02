---
name: gpu-pool
description: Plan, submit, monitor and fetch container jobs (training, inference, rendering, CUDA work) on a shared GPU pool with the gpu-pool command. Use when the user asks to run something on the pool or has approved using it for heavy work.
---

Read https://gpu.rupan.dev/agents.md before the first job. It always matches what the pool does.

1. Check `gpu-pool status`. If there is no key, ask the user to run `gpu-pool login` themselves. Do not look for a key elsewhere, and never print one.
2. Check the folder you will upload for credentials and private files. Machine owners can read everything a job uses.
3. Run `gpu-pool plan` with the options you will use. If no machine can run the job, say why and stop.
4. Submit with `--detach` and tell the user the job ID.
5. Make long work save to `$JOB_DIR` and resume from there. Never resubmit an interrupted job, it restarts by itself.
6. Fetch with `gpu-pool get` into a new folder, check the results, then report them.

Do not lend or pause machines, change members or keys, or use high priority unless the user asks.
