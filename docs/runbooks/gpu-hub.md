# GPU hub

`https://gpu.rupan.dev` is one Job queue over the lab's GPU nodes, Sam's PC and
the PCs of friends who lend theirs. People use a personal key, never a cluster
login. Instructions for their agents: `https://gpu.rupan.dev/agents.md`
(`gitops/gpu-hub/app/agents.md`), and a skill at `/skill.md` that points to them.

| Part | Where |
| --- | --- |
| Server, one replica | `gpu-hub` in `gpu-hub`; `app/hub.py` |
| Who runs next | `app/scheduler.py`, pure and tested |
| Lab nodes and Sam's PC | `app/cluster.py` creates one pod per attempt; `CLUSTER_MACHINES` in `workload.yaml` lists nodes and owners |
| Friends' tool and helper | `app/gpu_pool_cli.py`, served at `/gpu-pool` |
| State | SQLite and files on homelab-05, `/persist/gpu-hub`, with hourly NAS snapshots |

## Public demo

`https://poolhouse-demo.rupan.dev` serves the same dashboard files with
`app/demo.js` loaded first, which answers every API request inside the page from
a simulated pool. Visitors sign in with the key shown on the page. It is a
static site (`demo.yaml`) with no egress and cannot reach the hub.
`gpu-demo.rupan.dev`, the first address, redirects there. A new
dashboard file must be listed under both `gpu-hub-code` and `gpu-demo-site` in
`kustomization.yaml`; a test checks this.

## People

The first admin, or a lost admin key:

```sh
kubectl -n gpu-hub exec deploy/gpu-hub -- python /app/hub.py invite rupan --admin
```

It prints a link that works once, for a week. After that, invite people on the
website. Inviting a name again and using the link replaces all of that person's
keys. **Remove** revokes their keys and machines at once and cancels their Jobs.
Each person makes further keys for agents and other computers on the website.
Agent keys cannot manage people, keys, machines, schedules or shared projects.
They expire after 1–365 days (90 by default). The dashboard defaults to
isolated keys. Use the prefix in `gpu-pool status --json` under `me.prefix`
for uploads. Isolated keys access their own jobs and that prefix. Personal
scope gives an agent the account's files and jobs. The old API default remains
personal scope for callers that omit `scope`. Revocation stops future API
access. Cancel any submitted jobs separately.

Settings per person, through the API with an admin key:

```sh
curl -X PATCH -H "Authorization: Bearer $KEY" https://gpu.rupan.dev/api/people/NAME \
  -d '{"weight": 2, "guaranteed": 2, "can_high": false}'
```

- `weight`: 2 means GPU time counts half against that person.
- `guaranteed`: Jobs at a time on others' machines that nobody of equal priority
  can interrupt. More run on idle cards only and give way.
- `can_high`: may use `--priority high`.

## Dashboard

Plain ES modules with no build step, developed in `web/` of
`JEFF7712/cooperative-compute-pool`, which has a server that runs this hub with
a synthetic pool. Change them there and copy them here. A new module needs an
entry in `MODULES` in `hub.py` and in `kustomization.yaml`. The content security
policy allows only same-origin scripts and inline styles.

Overview refreshes every five seconds. Free VRAM sums the free cards, though
each job must fit one card. The two leaderboards use raw GB-hours for running
attempts and attempts that ended in the last seven days, including interrupted
work. Each attempt counts in full. Usage includes work on your own machines.
Lending only counts work for someone else. Machine owners can earn credit
before they sign in. Only authenticated members can see the rankings.

The hub averages shared sensor readings into 30 second steps and keeps them for
7 days in `sensor_history`. Machine and job pages chart them through
`GET /api/machines/NAME/sensors`. Lab nodes report no sensors, so theirs stay
empty. `GET /api/queue` estimates when each waiting Job starts, from the last
week's runtimes. It changes nothing about scheduling.

## Fairness

Balance is GB-hours (card size times hours) used on others' machines divided by
weight, less GB-hours the person's machines worked for others, with a one-week
half-life. It decides who goes first among equal priorities. After six hours the oldest jobs within each rank take precedence. A person's own
machine costs nothing and puts their Jobs first.

Work outside the hub (`just gpu-run`, `gpu_pool.py`, reels, the LLM server) does
not count. It shares the lab's cards through the `gpu-*` priority classes: the hub
sees it, never displaces work of equal or higher class, and queues a Job again
when such work evicts it.

## Machine profiles

Set `profile` in CLUSTER_MACHINES or use `lend --profile laptop` on Linux.
Cluster entries default to server and helpers default to desktop. Within
equivalent ownership and interruption choices, the scheduler prefers servers,
then desktops, then laptops, then the smallest fitting GPU within a profile.
A profile does not guarantee uptime. Save progress regularly.

Laptops require external power, a non-discharging system battery, and an
idle active seat0 session reported by logind. After those checks pass continuously
for one minute between 22:00 and 07:00 local time or three minutes otherwise,
the helper offers the GPU. Crossing into daytime alone keeps an active loan.
Activity, AC loss, or missing readings interrupt work. The default laptop GPU
temperature ceiling is 80 C. Only a running attempt takes a logind idle
inhibitor. Manual sleep and lid actions remain available. A desktop that never
reports IdleHint=yes will keep the laptop paused.

## Machines of friends

`gpu-pool lend` installs a systemd service that polls the hub, so the PC needs no
open port and gets no access to the lab. The helper, not the hub, decides the
sandbox: registries, memory, CPU, a user that exists nowhere else, no
capabilities, a read-only root and a network that allows public HTTPS and two
resolvers. `flake/tests/gpu-pool-helper.nix` tests that with a real Docker.

What remains: a container is not a perfect wall, least of all around a GPU
driver, and the owner of a PC can read the Jobs on it. Invite people you would
trust with both.

Use the current client and a personal key to enroll. Version 1 helpers cannot
take new assignments. Stop lending with the old client before enrolling with
version 2. To update version 2, use `gpu-pool drain`, wait for the current job
to end, run `gpu-pool upgrade` from the new download, then `gpu-pool resume`.
A failed remote removal can be retried with `gpu-pool unlend --name NAME`.

- `lend --hours 22:00-07:00 --gpu 0` selects local hours and one GPU index.
- `pause --minutes 60` requests a stop and resumes after an hour. Drain lets current work finish.
- `lend --max-temp 80 --max-power 150 --pause-on-battery` pauses on the configured limits or unavailable required readings. Power is a stop threshold in watts. It does not change hardware settings.
- `lend --telemetry` publishes available device readings, driver and compute capability to members. It is off by default.
- `lend --cache-gib 20` opts into retaining verified inputs locally across jobs by account. A lender can read those files. Unlend removes the local cache.
- [Experimental Windows controls](gpu-hub-windows.md) require a compatible WSL 2 distribution.

The helper renews a short lease by polling. A separate Docker watchdog and
a Kubernetes sidecar probe request local termination on expiry. The hub waits
five minutes after contact loss before reassignment. Checkpoints and external
side effects must tolerate retries, especially after abrupt power loss.

## Results and workflows

[Terminal notebooks](gpu-notebook.md) run each Python cell as a separate job on a selected lab machine.
State is explicit JSON and files, with no inbound network access.

Only a verified final file manifest can complete a successful attempt. Look
at `delivery` as well as `state`. An incomplete final transfer fails the job.
Already committed checkpoints survive. The latest unsaved bytes can be lost
when the worker disappears. Check `gpu-pool attempts JOB` and
`gpu-pool checkpoints JOB` before rerunning. Current and previous versions
share immutable blobs. Upload reservations count against quotas until they
finish or expire after 24 hours. Metadata and logs expire after 30 days.
Delete unneeded results explicitly. A rerun creates a new ID.

The dashboard includes a job form, compatible machines, generated commands,
browser transfers up to 128 MiB per file, and opt-in browser notifications
while the page is open. The CLI supports larger files. A job array uses
`GPU_POOL_INDEX`. Use `--after ID --input jobs/ID` to consume a predecessor's
verified output. Failures and cancellations stop downstream jobs.

Under Automate, a personal key can share an exact file manifest with named
members. Changing the source invalidates it. Imports consume the recipient's
quota and remain available after withdrawal. Membership changes cannot recall
imported copies. Schedule an existing job once or at a whole-hour interval,
up to 20 active schedules per user. Overlapping recurring slots are skipped.
Replacing the authorizing key disables its schedules. Disabling a schedule
does not cancel work already submitted.

## Backup and recovery

The `gpu-hub-backup` CronJob reads the live volume read-only at minute 17 of
each hour. SQLite online backup runs on local scratch. Restic encrypts the
database and the current and previous immutable file generations under
`/archive/vault` on the NAS. The SOPS-managed `gpu-hub-archive` password
belongs only in the backup or recovery pod. Preserve that secret and the
Flux decryption identity separately from the NAS. Older root-level plaintext
snapshots are outside this repository and require separate retention review.

Each run restores and verifies SQLite in scratch and checks a rotating file
by hash. At 06 UTC a full pack check precedes retention (24 hourly and 30
daily snapshots). A failed restore fails the backup and prevents pruning.

```sh
kubectl -n gpu-hub get cronjob gpu-hub-backup
kubectl -n gpu-hub get jobs --sort-by=.metadata.creationTimestamp
```

For a manual drill, reuse the backup pod template with no live data mount
and invoke `python /app/vault.py --drill`. Restic needs locks on the archive.
For recovery use `python /app/vault.py --recover SNAPSHOT /scratch/recovered`
with a **new** destination and room for two copies on scratch. List snapshots
with `/tools/restic snapshots`. For legacy plaintext snapshots only, use
`python /app/backup.py --restore /archive/TIMESTAMP.db /scratch/recovered`.
The command verifies the database and artifact hashes, clears keys, invites,
machine tokens and pending work, then renames the verified directory into
place. Never connect the drill to real workers. For recovery, stop dispatch
first, preserve the old volume, configure a replacement from the verified
copy, reissue invitations and re-enroll helpers. Verify old work is stopped
before rerunning. The pre-index server cannot read newly published blobs.
After migration, recover with a compatible server and snapshot.

## Checks

```sh
curl -s https://gpu.rupan.dev/health
kubectl -n gpu-hub logs deploy/gpu-hub --tail=50
kubectl -n gpu-hub get pods -l hub-job
```

The public `/health` endpoint checks database access and controller freshness.
`/live` is the independent process probe. The Prometheus PodMonitor reads
port 9091 directly. Check the **GPU pool** Grafana dashboard and GpuHub
alerts for queue age, heartbeat age, result failures, disk pressure and backup
freshness. No sensor readings are expected from lenders without opt-in.

A Job that stays queued: `gpu-pool status` shows whether a card that fits is
free. On a friend's PC, `journalctl -u gpu-pool-helper`.

## Device matching and reservations

Refresh the three configured cluster records in `workload.yaml` after changing
a card or its driver. On each device use
`nvidia-smi --query-gpu=name,driver_version,compute_cap --format=csv`.
Helper driver and compute requirements need opt-in telemetry. Missing version
information does not match an explicit minimum. Attempt history captures
placement details, runtime image IDs and registry digests when reported.
See [the CLI guide](../../gitops/gpu-hub/app/agents.md) for placement flags.

Machines shows seven days of five-minute observations. Same-hour idle is
historical availability, with no prediction for new machines. Estimated
power costs use the rate entered locally and whole-device telemetry, not a
charge. Missing readings contribute no samples.

With a personal key a machine owner can reserve a card for an active member
up to 30 days ahead for one minute to 24 hours. At the start, the hub asks
other work on the card to checkpoint and requeue, including the owner's own
jobs. The reservation blocks other members until expiry or release. It
does not override pauses, local allowlists, resource limits, or external work.
Select the reserved machine explicitly in the job form to target it.

## Scheduling, health and contribution

The default still favors stable machines. With `--fastest`, measured FP32
throughput takes precedence over device profile and size after priority,
interruption, ownership and outside work. Unmeasured cards rank last in
this comparison. Preflight wait estimates use recent completed jobs and the
number queued. They cannot predict preemption, dependencies or external use.

The daily health check runs only on idle cluster servers. It runs one
digest-pinned CuPy job at a time, checks a matrix product and measures the
median of seven synchronized runs. Laptops and helper machines never receive
these probes. The first pull can take several minutes. A failed test or a
delay of more than two days after a first check raises a warning. Look at
`gpu_pool_probe_failed`, `gpu_pool_probe_age_seconds` and `health_checks`.
Probe accounts use the reserved `probe-` prefix. They contribute no balance,
credit or ranking, but keep attempt and usage history for diagnostics.

A measured card earns one credit per 500 GFLOP/s per hour, bounded between
half and twice the card's GiB rating. Helper benchmarks are self-reported.
Scores expire after 30 days. Without a score, the previous GB-hour rate
applies. The rate is frozen at assignment. Existing ledger values retain
their original numerical value. Credits have no cash value. Cloud capacity
is disabled and the budget is zero. Live charts show only available
opt-in sensor readings during the current dashboard session.

## Helper distribution

Verify the public key through an independent checkout before enabling
automatic updates. The initial signing key fingerprint is
`SHA256:aDUAX/486j44EBHsP2g4HgoP5WiZVFsDOv/8v3cpLpc`.
The encrypted private key is held outside the repository in the primary
workspace's `.agent-state/gpu-pool-release.sops.json`. Preserve that file
separately when retiring the workspace. Only public verification material
belongs on the hub. With the private key temporarily available on the
signing machine, run the signer after each CLI change using the next
strictly increasing serial.

```sh
scripts/dev python scripts/gpu_node/sign-release.py --key "$SIGNING_KEY" --serial "$NEXT_SERIAL"
python3 gitops/gpu-hub/app/gpu_pool_cli.py verify --key gitops/gpu-hub/app/gpu-pool.release.pub
```

The second command compares the local client with the published release
after rollout. Update the manifest and signature in the same commit as any
client changes. See [Windows tray controls](gpu-hub-windows.md),
[mobile alerts](gpu-pool-mobile.md), [SDK and MCP](gpu-sdk.md),
[operator workspaces](gpu-workspace.md) and [distributed training](gpu-training.md).
