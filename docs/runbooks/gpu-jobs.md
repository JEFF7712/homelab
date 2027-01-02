# GPU jobs

> People's Jobs go through the [GPU hub](gpu-hub.md): `just gpu-pool`. This page
> is about Jobs run directly in the cluster, which can use an app's claim or a
> first-party image, and about the priorities both share.

Three NVIDIA cards serve the cluster and are never shared: homelab-04's T1000
and homelab-05's T600 with 4 GB each, and the RTX 4070 with 12 GB in
[Sam's PC](sams-pc.md) while Sam is not using it. A pod that requests `nvidia.com/gpu: 1` gets a
whole card, and one that finds none free stays `Pending` until it can start.
That is the queue; there is no Kueue or other queue controller.

```sh
just gpu-run IMAGE -- COMMAND ARGS...
just gpu-run --memory 1Gi --env NAME=VALUE --pvc models:/models IMAGE -- COMMAND
just gpu-run --detach IMAGE -- COMMAND     # submit and return
kubectl get jobs -A -l app=gpu-run         # what is queued or running
```

Options go before the image. The command prints why the Job is waiting, then
its logs, and exits with the Job's status. Ctrl-C stops following and leaves the
Job in the queue. Finished Jobs and their logs are removed after a day.

- Jobs run in `inference` by default: DNS and public HTTPS out, nothing in the
  cluster or on the LAN. `--pvc` mounts a claim of the Job's namespace, so use
  `--namespace` to reach another app's data. Files outside a claim are lost.
- The container runs as uid 1000 with no capabilities. An image that insists on
  root fails.
- `--memory` (default 2Gi) is both the reservation and the limit. A node needs
  the card and that much unreserved memory, or the Job waits.
- `--gpu-memory 8` waits for a GPU with at least that many GB. Without it a Job
  prefers homelab-05, then homelab-04, then the 4070. Jobs with an app's claim or
  a first-party image cannot run on Sam's PC.
- `--max-hours` (default 6) counts from each start, not from submission.

## Priorities

`--priority low`, `normal` (default) or `high`. A waiting Job interrupts one of
lower priority when that frees a card it can use, and never one of its own.
Higher ones are tried first; equal ones roughly in order of submission.

| Class | Value | Used by |
| --- | --- | --- |
| `gpu-high` | -10 | urgent Jobs |
| `gpu-normal` | -50 | Jobs by default, the [inference server](inference.md) |
| `gpu-low` | -100 | song-timeline; reel renders (`reels-background`, the same value) |

All are below 0, the priority of ordinary services, because the scheduler also
evicts lower pods to free memory. The other side of that: a service that needs
the memory can interrupt any GPU Job. Never give a Job `homelab-critical`.

## Interrupted Jobs

A higher priority, a pause on Sam's PC, its shutdown or a node drain sends the
Job SIGTERM, then SIGKILL after 30 seconds. The Job then goes back in the queue
and its command starts again from the beginning. To continue instead:

- Save to `$JOB_DIR` as you go and load the newest save at the start. It is
  `/work/jobs/<job>`, the same for every attempt. Only Jobs submitted with
  `gpu_pool.py` have it.
- Exit with an error status after SIGTERM. A program that saves and exits 0
  counts as finished and does not start again.
- `sh -c 'a; b'` does not pass SIGTERM on. End it with `exec python train.py`.

A Job that fails or runs out of memory by itself is not retried. One on a PC
that loses power stays stuck until the PC is back.

For a schedule, commit a CronJob to the owning app with the same GPU request,
`runtimeClassName: nvidia` and `nvidia.com/gpu.present` node selector.
`song-timeline` creates its Jobs from its own server
([song-timeline.md](song-timeline.md)). LLM requests need no Job: call the
[inference server](inference.md).

## The shared pool space

Being retired in favour of the [GPU hub](gpu-hub.md) since 2026-12-29. Remove
`gitops/gpu-sam/` and `scripts/gpu_pool.py` once Sam's agents use the hub.

Sam and Sam's agents submit from the `gpu-sam` namespace (`gitops/gpu-sam/`) with
`scripts/gpu_pool.py`, which needs only Python and a kubeconfig:

```sh
python3 scripts/gpu_pool.py status
python3 scripts/gpu_pool.py put ./project project
python3 scripts/gpu_pool.py run --detach IMAGE -- python /work/project/train.py
python3 scripts/gpu_pool.py wait JOB
python3 scripts/gpu_pool.py get project/out ./out
```

- Access is the `gpu-submitter` Role, bound to the read-only `sam-reader` login
  that Sam's workspace VM already uses. It can run Jobs and exec into pods in
  this namespace only. Remove `rbac.yaml`'s RoleBinding to revoke it.
- There is no limit per person beyond 50 Jobs. Sam and Rupan balance the cards
  with priorities, and both may use all three.
- `/work` is the `pool` claim: `tank/gpu-pool` on nas-01, with a 100 GB quota.
  Nothing cleans it.
- Agent instructions: `skills/gpu-pool/SKILL.md`.

## A Job that never starts

`gpu-run` prints the scheduler's reason. `Insufficient nvidia.com/gpu` means a
card is held, `Insufficient memory` that a node's pods have reserved it:

```sh
kubectl describe node homelab-05 | sed -n '/^Allocated/,$p'
```

Jobs prefer homelab-05. They use homelab-04 when that card is taken, unless
the [inference server](inference.md) is running there: it holds the T1000 and
most of homelab-04's 7.5 GiB until ten minutes after its last request.

Keep at least 2 GiB of homelab-05 unreserved: song-timeline's worker asks for
that much and waited 13 hours on 2026-12-25 beside an idle card. Pods that need nothing from homelab-05 belong elsewhere.
`KubePodStuckPending` skips `gpu-run-*` pods; `KubeJobNotCompleted` still
reports one that has not finished after 12 hours.
