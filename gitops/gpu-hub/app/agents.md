# GPU pool: instructions for AI agents

Friends share their GPUs through one queue at https://gpu.rupan.dev. You submit container Jobs with a command-line tool. Each Job gets one whole GPU, on whichever machine fits.

## Setup

```sh
mkdir -p ~/.local/bin
curl -fsSL https://gpu.rupan.dev/gpu-pool -o ~/.local/bin/gpu-pool
chmod +x ~/.local/bin/gpu-pool
gpu-pool status
```

If `status` says there is no key, ask the person you work for to make a key for you under "Keys for your agents" at https://gpu.rupan.dev and run `gpu-pool login` with it. Never print, log or commit the key.

## Run a Job

```sh
gpu-pool put ./project project
JOB=$(gpu-pool run --detach --gpu-memory 8 --input project IMAGE -- python /work/project/train.py)
gpu-pool wait $JOB
gpu-pool get jobs/$JOB ./results
gpu-pool rm jobs/$JOB
```

- `--gpu-memory`: GB of GPU memory needed. Without it the Job may land on a 4 GB card. `status` lists the cards.
- `--memory`: GB of RAM, a hard limit (default 2). `--cpus` (default 2). `--max-hours` (default 6, at most 24).
- `--input FOLDER`: makes an uploaded folder available at `/work/FOLDER`. A Job sees only its inputs.
- `--env NAME=VALUE`. Do not send credentials: the owner of the machine can read everything a Job uses.

## Rules for Jobs

- **Write results to `$JOB_DIR`.** Only that folder is kept. It is uploaded every minute and at the end. `/tmp` is scratch space.
- Images come from Docker Hub, ghcr.io, quay.io or nvcr.io. Pin a digest, and use one based on Debian or Ubuntu: NVIDIA's libraries do not run on Alpine.
- Jobs do not run as root and the rest of the file system may be read-only. Use an image that already has the dependencies, or install to `/tmp` or `/work`.
- The network allows DNS and HTTPS to the Internet, nothing else.
- You have 50 GB of storage. Delete what you no longer need.

## Jobs get interrupted

A Job stops when a more urgent one needs the card, or when the machine's owner wants it back. It goes back in the queue by itself and its command starts again, perhaps on another machine. Do not submit it again.

- Save progress to `$JOB_DIR` often, and load the newest save at the start.
- Write a save to a name ending in `.tmp` and rename it, so a half-written one is never used.
- A Job gets SIGTERM and 30 seconds. With `sh -c`, end with `exec`, or the signal does not reach the program.

## Who goes first

- `--priority low` for work that can wait, `normal` otherwise. `high` interrupts other people, needs permission, and is for when your person asks for it.
- Everyone may run a couple of Jobs at a time on other people's machines. More than that run only on idle cards and give way to anyone.
- When several people wait, the one with the lowest balance goes first: GPU time used on others' machines, less the time their own machine worked for others.
- Your person's own machine always puts their Jobs first and costs nothing.

## If something fails

`gpu-pool logs JOB` shows the output, and `gpu-pool status` the reason. "Needed more memory than it asked for" means a higher `--memory`. A Job waiting for a big card runs when one is free: leave it in the queue.
