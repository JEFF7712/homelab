# GPU pool: instructions for AI agents

Friends share their GPUs through one queue at https://gpu.rupan.dev. You submit container Jobs with a command-line tool. Each Job gets one whole GPU, on whichever machine fits.

## Setup

```sh
mkdir -p ~/.local/bin
curl -fsSL https://gpu.rupan.dev/gpu-pool -o ~/.local/bin/gpu-pool
chmod +x ~/.local/bin/gpu-pool
gpu-pool status
```

If `status` says there is no key, ask the person you work for to make a key for you with "Connect an agent" at https://gpu.rupan.dev/#/agents and to run `gpu-pool login` themselves. Never ask for the key in the chat, and never print, log or commit it. https://gpu.rupan.dev/setup.md has the whole setup, step by step.

## Run a Job

```sh
gpu-pool plan --gpu-memory 8 --memory 2
PREFIX=$(gpu-pool status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["me"]["prefix"])')
PROJECT="${PREFIX:+$PREFIX/}project"
gpu-pool put ./project "$PROJECT"
JOB=$(gpu-pool run --detach --gpu-memory 8 --input "$PROJECT" IMAGE -- python "/work/$PROJECT/train.py")
gpu-pool wait "$JOB" && gpu-pool get "jobs/$JOB" ./results
```

- `--gpu-memory`: GB of GPU memory needed. Without it the Job may land on a 4 GB card. `status` lists the cards.
- `--memory`: GB of RAM, a hard limit (default 2). `--cpus` (default 2). `--max-hours` (default 6, at most 24).
- `--input FOLDER`: makes an uploaded folder available at `/work/FOLDER`. A Job sees only its inputs.
- `--env NAME=VALUE`. Do not send credentials: the owner of the machine can read everything a Job uses.

Check the downloaded results before deleting the remote copy with `gpu-pool rm "jobs/$JOB"`.

## Plan and automate

`gpu-pool plan --gpu-memory 8 --memory 2 --json` returns current eligibility, reasons and potential interruptions per machine, plus the number of queued Jobs. It reserves nothing. Use the same options on `run`. Add `--machine NAME` to restrict placement. On `run`, add `--prefer-idle` to favor idle capacity over interrupting another user on your own card. Borrowed GPU time counts toward your balance.

- `gpu-pool jobs --mine --json` lists visible Jobs of yours. `gpu-pool status --json` also includes machine availability and balances.
- `gpu-pool inspect JOB`, `gpu-pool attempts JOB` and `gpu-pool checkpoints JOB` return job details, past attempts and saved generations respectively. All support `--json`.
- `gpu-pool wait JOB --json` prints one final status record without streaming logs. Exit 0 means success. Failed or canceled Jobs return a nonzero exit status. A connection failure may leave the Job running. Check its status before starting another.
- `gpu-pool run --after JOB ...` waits for that Job to succeed. Add `--input jobs/JOB` to consume its verified outputs after it succeeds.
- `gpu-pool run --array 1-8 IMAGE -- python render.py` submits eight independent Jobs. Each reads its index from `GPU_POOL_INDEX`. The inclusive range can contain up to 100 nonnegative indices. Arrays always return immediately with one ID per line in index order.
- `gpu-pool rerun JOB` submits fresh work and prints the new ID. Do this only when you intend to repeat computation. To swap the current and previous checkpoint on an inactive Job, use `gpu-pool checkpoints JOB --restore-previous` and inspect the result before downloading it.

## Hardware matching and provenance

Both `plan` and `run` accept `--gpu-name "RTX 4070"` (case-insensitive substring),
`--min-compute 8.6` (CUDA compute capability) and `--min-driver 550.54.14`
(NVIDIA driver release). Every requested constraint must fit the same card.
An unknown version cannot satisfy a minimum. Cluster versions are the last
measured inventory in `CLUSTER_MACHINES`. Lender versions require opt-in
telemetry. Driver versions use numeric components and differ from toolkit versions.

`gpu-pool attempts JOB --json` includes the assigned GPU, VRAM, driver,
compute capability, backend, helper version, runtime image ID and registry
digest for each ended attempt when available. A runtime ID alone does not
identify the registry digest. Pin images by digest for reproducibility.

## Rules for Jobs

- **Write results to `$JOB_DIR`.** Only that folder is kept. It is uploaded every minute and at the end. `/tmp` is scratch space.
- Images come from Docker Hub, ghcr.io, quay.io or nvcr.io. Pin a digest, and use one based on Debian or Ubuntu: NVIDIA's libraries do not run on Alpine.
- Jobs do not run as root and the rest of the file system may be read-only. Use an image that already has the dependencies, or install to `/tmp` or `/work`.
- Internet access is limited to DNS and TCP port 443. Use HTTPS and verify TLS certificates.
- You have 50 GB of storage. Delete what you no longer need.

## Jobs get interrupted

A Job stops when a more urgent one needs the card, or when the machine's owner wants it back. It goes back in the queue by itself and its command starts again, perhaps on another machine. Do not submit it again.

- Save progress to `$JOB_DIR` often, and load the newest save at the start.
- Write a save to a name ending in `.tmp` and rename it, so a half-written one is never used.
- A disconnected worker stops when its lease expires. Work may be retried, so make external writes idempotent. Save regularly in case a machine disappears without warning.
- On a normal interruption allow up to 30 seconds after SIGTERM to finish saving. With `sh -c`, end with `exec`, or the signal does not reach the program.

## Who goes first

- `--priority low` for work that can wait, `normal` otherwise. `high` interrupts other people, needs permission, and is for when your person asks for it.
- Your account has a guaranteed number of Jobs on other people's machines. Additional Jobs have low priority and give way to higher priorities.
- Among equal priorities, Jobs waiting six hours go first in age order. The remainder use the lowest balance first, based on GPU time used on others' machines, less the time their own machine worked for others.
- Outside explicit reservations, your person’s own machine puts their Jobs first and costs nothing.

## If something fails

`gpu-pool logs JOB` shows the output, and `gpu-pool status` the reason. "Needed more memory than it asked for" means a higher `--memory`. A Job waiting for a big card runs when one is free: leave it in the queue.

## Benchmarks and API examples

Add `--fastest` to prefer a measured GPU before the default stability
and size tie-breakers. Ownership, interruption and eligibility still apply.
`gpu-pool plan --json` includes `estimated_wait_seconds` when available and
a per-card `credits_per_hour`. Rates depend on measured FP32 performance or
fall back to VRAM size. Benchmarks expire after 30 days. Pool health checks
do not contribute to member balances or rankings.

In the dashboard, open Setup, then Explore the API. To make a placement
request from a script, send JSON using an isolated bearer key. Keep the
key out of commands, logs and job payloads.

```python
import json, os, urllib.request

request = urllib.request.Request(
    "https://gpu.rupan.dev/api/plan",
    data=json.dumps({"gpu_gib": 4, "memory_gib": 1}).encode(),
    headers={
        "Authorization": "Bearer " + os.environ["GPU_POOL_KEY"],
        "Content-Type": "application/json",
    },
)
with urllib.request.urlopen(request, timeout=15) as response:
    print(json.load(response)["machines"])
```
