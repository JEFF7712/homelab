# CI pipelines

Forgejo is the only forge and Woodpecker runs on homelab-04. CI mirrors main
to GitHub as the off-site source copy; recovery is in
[Forgejo disaster recovery](forgejo-disaster-recovery.md).

## Execution and authority

All agents use Docker. Sandbox jobs receive no production credentials,
host mounts, Docker socket, privileged mode, or host Nix trust. Containers
have an 8 GiB memory limit; the CPU quota is per agent (below). The Docker
daemon uses ci.slice.

Sandbox and trusted job containers get `/dev/kvm`, so NixOS VM checks run
under KVM instead of TCG. Under TCG the four VM checks took a median 10
minutes of every full gate, one at a time, and `niks3-cache-service` missed
its shell timeout in every `cache-publish` run of 2026-11-21, which then
published nothing. Woodpecker passes step `devices` only to repositories
with volume trust, which the policy keeps cleared, so the agents carry
`flake/patches/woodpecker-agent-devices.patch`: `WOODPECKER_BACKEND_DOCKER_DEVICES`
adds agent-chosen devices to every container of that agent. Deploy-tier
containers do not get it. `/dev/kvm` exposes the host kernel's KVM
interface to job code; it grants no file, socket or credential access.
Validation runs in the slim `ci` dev shell; protected operations run in
the `ops` shell, which adds registry, cache, and release clients but leaves
out the virtualization and GUI closure of the default shell. The local CI image includes both shell closures and libvirt for repository-contract.
Containers copy missing paths from niks3, so check the size after
adding a tool: `ci` is 1.3 GiB and `ops` 1.6 GiB (2026-12-23, down from 2.2
and 2.9), measured with `nix path-info -Sh` on
`nix build --no-link --print-out-paths ./flake#devShells.x86_64-linux.ops.inputDerivation`,
and `nix why-depends` names what pulls a path in. `trivy` in `ops` is a wrapper
that fetches the package when the CVE audit runs it. `cache-publish` pushes all three shells. On homelab-04 the trusted
and deployment agents have two workflow slots each and the sandbox agent has
one: a second concurrent validation pushed homelab-04's ci.slice to its limit
millions of times and into swap. A sandbox-only agent on homelab-05 has the
other slot, so sandbox capacity is two. Its server-side filter enforces
`tier=sandbox`. homelab-04's ci.slice is capped at 12 GiB (MemoryHigh 10 GiB),
and its kubelet reserves 8 GiB for typical concurrent CI (one validation
and one operation) beside the system's 2 GiB and the agent workspaces'
14 GiB, so GPU pods there are not scheduled into CI memory. The CPU-only,
NFS-backed games apps prefer homelab-02 and homelab-03. On homelab-05 the kubelet reserves three
CPUs and 6 GiB for typical CI, beside 9.5 GiB for Rupan's second agent VM; the CI slice is capped at
10 GiB and may burst to six CPUs, with CPUWeight 50 so pods win when they
compete, as on homelab-04. A hard three-CPU cap left full gates CPU-bound
while the host idled. Jobs keep the 8 GiB container limit.

Job Nix builds as the `cibld` users (UIDs 40001+) that every server-owned
Nix step adds to its container as its first command, selected by
`build-users-group = cibld` in the server-owned `NIX_CONFIG`; both come from
`scripts/ci/build_users.py`. Neither alternative works. The `nixos/nix`
image's `nixbld` users carry the host's build UIDs (30001+) and Docker does
not remap them, so a host nix-daemon build, such as a fleet dry-run's
`--build-host` on homelab-04 or homelab-05, killed every job builder holding
the same UID: the job failed with `builder failed due to signal 9 (Killed)`
and no OOM recorded anywhere. A root builder can create its home
`/homeless-shelter` (Go writes `$HOME/.config/go/telemetry`), and Nix then
refuses every later build in that container with `home directory
"/homeless-shelter" exists`; that failed every `cache-publish` run once an
uncached Go package entered the host closures. `cache-publish` also sets
`fallback = true`, so a dropped cache.nixos.org download builds from source
instead of failing.

The remote agent uses a dedicated SSH tunnel with a pinned homelab-04 host
key. Its account can forward only to `127.0.0.1:9000`, cannot open a shell
or remote listener, and has no sudo access. The server's gRPC listener
remains on loopback. The agent token and tunnel key are encrypted in
`secrets/hosts/homelab-05.sops.yaml`; jobs cannot access those files, the
Docker socket, or the host tunnel. Both CI hosts block container NFS egress.

Operations serialize on the resource
they act on: the catalog `group` becomes the concurrency group
`resource-<group>` with limit one, so two OpenTofu applies on the same stack
never overlap while a cache push and a Home Assistant apply can. Scheduled
read-only work shares the single `scheduled-read-only` group, so maintenance
holds at most one trusted slot and never queues an operator's plan behind it.

The immutable server configuration extension verifies the signed request,
repository, event, validated main ancestry and operation inputs, deployment identity, and successful
validation parent. Repository YAML cannot select an executor, command, secret,
or privileged container. Policy failures return 403 and fail the pipeline.
Repository settings must clear extension overrides and all trusted permissions.

The patched Woodpecker server records the deployment operator before policy
evaluation and rejects restart query variable overrides. Retain the patch
during upgrades. Deployment rights include the enrolled `homelab-agent` identity;
routine task delivery needs no separate operator approval. Authority-changing
and destructive exceptions retain the operator gates described below.

## Validation and operations

Validation runs across push, PR, tag, manual, and cron events. The required
Forgejo commit status context is `ci/woodpecker/validation-v2`. Validation has no
secrets. PRs never receive production workflows, regardless of target branch or YAML.

### Event deduplication and status preservation

Forgejo sends a branch push and a pull request event for every PR commit. The
branch push validates and owns `ci/woodpecker/validation-v2`; the pull request
event, and PR edits and closes, start no pipeline at all: the policy answers
with a workflow whose filter matches nothing, which Woodpecker discards before
it takes a slot. A fork PR, or one whose metadata the policy cannot read,
validates in its own pipeline.

Cron reuse is a separate mechanism: a successful main validation for the same
commit can be reused within 24 hours, and a schedule defers gated work while
main validation is running. When a validation of the commit failed within the
last hour, schedules skip gated work instead of revalidating (a
`main-validation-failed` marker); after that hour the next schedule
revalidates, so a flaky failure heals. Before 2026-11-21 every promote run
revalidated a red main, holding a sandbox slot ten minutes in fifteen. The
watchdog always runs ungated, and `cache-publish` runs ungated whenever a
schedule defers or skips, so a red main no longer lets the Nix cache go cold. See the scheduling section below and
`scripts/ci/policy.py`.

### Job image

Jobs of this repository start from an image each CI host builds for itself
(`flake/modules/ci-job-image.nix`): the pinned `nixos/nix` image with the `ci`
and `ops` shells already in its store, so a job does not spend about 20 s
copying them. The `ci-job-image` unit rebuilds it when a host deployment changes
the shells. An image older than main's shells still works; the job copies the
difference. A failed build keeps the previous image, or the plain one. To rebuild
by hand, remove `localhost/homelab-ci-job:shells` and restart the unit
(`journalctl -u ci-job-image`). The image prunes skip it by its label.

### Safe change-based scoping

Validation steps invoke `python -m scripts.ci.validate repository`:
- Path classification is handled by `scripts/ci/scope.py`.
- **Changed paths of a branch push** come from the policy service, which keeps
  a blobless mirror (`/var/lib/woodpecker-policy/homelab.git` on homelab-04),
  diffs the pushed commit against its merge base with main, and passes the
  list as `CI_SCOPE_FILES`. The validation clone is shallow and has no
  credentials, so it cannot compute that range itself: without the list a
  new branch has no before commit and a branch updated from main reports
  main's changes as its own, and both run the full gate. A failed or slow
  mirror fetch (20 second bound) omits the list and falls back to Woodpecker's
  `CI_PIPELINE_FILES`, then to the full gate.
- **What the unit suite covers**: only failures that matter and would
  otherwise go unnoticed (the criteria are in `AGENTS.md`, Verification
  Contract). On 2026-12-23 it lost 55 modules of lighting, media, kiosk and
  one-off tests, and the 2.5-minute Music Studio frame regression became a
  manual check. `SLOW_MODULES` in `scripts/ci/tests.py` start first, so a long
  module does not run alone at the end; add a module there when it takes over
  ten seconds.
- **Secret scan**: a push scans the files changed since main, from the same
  policy list; scheduled, tagged and unlisted runs scan the whole tree.
- **LED matrix checks** run in a full gate only when the service, its check or
  the flake's tools changed, or when the changed paths are unknown.
- **Scoped changes**: every changed path maps to the checks that read it
  (`_LANES` in `scripts/ci/scope.py`): manifests, Home Assistant, OpenTofu,
  registry, Nix hosts or modules, Python lint, or docs. The lanes run at once
  (`scripts/ci/validate.py`), each with a secret scan beside it.
- **Files Nix reads** (`nix_readers`) also get the checks of the `.nix` file that
  names them, so a VM definition under `config/` evaluates its host. A scoped
  host change builds the flake checks that read a host's configuration too
  (`host_checks` in `scripts/checks/nix.sh`; a test keeps the list complete).
- **Unit tests are selected, not run whole.** `reading_tests` builds one graph
  of the repository's Python modules. A change touches the module it edits, any
  module that names its path (`ROOT / "gitops" / ...` written in parts too, or a
  directory of it at least three levels deep), and any test whose `glob`,
  `rglob` or `iterdir` matches it. The tests that run are the touched ones and
  those that import a touched module, directly or through others. A Nix change
  also runs the tests that evaluate the flake. Over the 200
  merges before 2026-12-24 that is 12 of 228 modules at the median.
- **The full gate** runs for what can change every verdict: `scripts/checks/`,
  `config/ci/`, the justfile, flake inputs and the gate's own `scripts/ci/`
  modules (`_GATE_MODULES`, kept closed by a test), and for any path no rule
  maps. Those 200 merges would have run it 26 times instead of 75. Map a new
  top-level path in `_LANES` rather than leaving it unmapped.
- **A merge deploys from its branch result.** When main's newer changes are
  independent of the branch under the merge policy's freshness rule
  (`scripts/verifier/freshness.py`) and the merged head passed validation-v2
  within 24 hours, main's validation-v2 only names that pipeline. Any other
  main push validates before deploying.
- **Main runs the full gate every three hours**, as `main-backstop` on the
  `backstop` cron, unless it already passed on the same commit. Nothing waits
  for it. It catches what a branch's selection missed, so such a change can be
  live for up to three hours before the gate fails and alerts. Fix or revert it
  at once. After a failure, or with no result in the last 24 hours, every merge
  that reused its branch result runs the gate again until one passes, and a
  failed one stops any ship that has not deployed yet.
  It ran after every such merge until 2027-01-01, which wrote about 95 GB a day
  to homelab-04's SSD.
- **Plans run when something needs them**, as the prerequisite of their apply
  operation in `just ship`, not on every main push.
- **Full offline gate**: Periodic cron runs, release tags, and
  any changes touching shared Nix files or infrastructure paths unconditionally run the
  full offline gate (`just check`, whose flake lane is `scripts/checks/flake.sh`).

The full gate avoids repeating work its own lanes already cover: the parallel
`fmt` lane owns format and YAML lint (the gate runs with `CI_LINT_EXTERNAL=1`,
and `just fmt-check` includes `yamllint gitops home-assistant`), the secret
scan uses the incremental range scan in `scripts/checks/secrets.sh` instead of
rescanning all history (full scans remain for schedules, tags, and local runs),
and when the flake lane will run, `repository-contract` executes the full
unit suite in the Nix sandbox so the local Python lane shrinks to the
Nix-integration subset rather than running the suite twice. The sandbox has no
`nix` binary, so every module that gates on `shutil.which("nix")` skips there;
`python -m scripts.ci.tests --nix-integration` selects exactly those modules
and the Python lane runs them with `SKIP_NIX_EVAL=0`. Before this, only the Zot
and agent-workspace modules ran, and a stale `tests.test_host_secrets`
assertion stayed red on `main` for days without failing CI. The subset runs
its modules on two workers (`CI_NIX_INTEGRATION_JOBS`), about 120 s instead of
176 s serially, and each module's evaluator peaks near 0.8 GB; keep each
module's `nix eval` to one host at a time so two fit beside the flake lane's
evaluators. Exporting host facts from the flake evaluation instead was
considered and set aside: `nix-eval-jobs` evaluates each attribute in its own
worker, so the facts would repeat the host evaluations there, and one
attribute holding every host's facts brings back the single-evaluator memory
peak.

The flake lane evaluates every check and every host configuration with
`nix-eval-jobs` (two workers, each restarted past 2048 MiB) instead of
`nix flake check`, then builds only the checks from the evaluated
derivations. Each host has one configuration, named after the host. Each check
starts building as soon as it is evaluated (`scripts/checks/flake_jobs.py`),
so the unit-suite build overlaps the host evaluations. Measured at two CPUs,
evaluation takes about 48 s and peaks near 3.7 GiB; with the unit-suite
build (about 0.5 GiB) and the other lanes (about 1.6 GiB) that leaves about
2 GiB under the 8 GiB job limit, less while an uncached VM test builds. A
single `nix flake check` evaluator held all thirteen host
configurations at about 5.5 GiB, and with the unit-suite build and the other
lanes it crossed the 8 GiB job limit and killed `repository-contract` with
signal 9. `CI_EVAL_WORKERS` and `CI_EVAL_MAX_MEMORY_MB` trade memory for
evaluation time.

The flake lane uses the Git-filtered `./flake` reference, matching
`cache.sh` and `just cache-populate`. Keep these source identities aligned:
`path:.?dir=flake` includes `.git` and ignored job artifacts in the source
of `repository-contract`, producing different derivations even for the same
tracked files. A cached result under the Git reference cannot substitute
that path-based derivation. Git metadata and ignored artifacts must not
invalidate a check, while changes to tracked source must still do so.
See the [revalidation cache investigation](../research/2026-10-27-ci-revalidation-cache.md)
for the measured baseline and reproduction.

The libvirt normalization VM copies only `scripts/agent_workspaces/` and
`scripts/__init__.py`, through `flake/tests/agent-workspace-python-source.nix`.
Package data and both initializers remain inputs; unrelated scripts, Git
metadata and Python bytecode do not invalidate this VM result. Keep imports
inside that package, or extend the source boundary when adding an external
repository dependency. The Nix-integration lane runs
`tests.test_agent_workspace_sources` with the other Nix-gated modules. Its
real-Nix fixture checks copied files and source identity after relevant and
unrelated mutations without building a VM.

Validation runs in the slim `devShells.ci` shell (`nix develop ./flake#ci`,
about half the closure of `devShells.default`, which remains for interactive
and deployment work); `scripts/ci/cache.sh` and `just cache-populate` publish
both shells to niks3. Inside the gate, `scripts/checks/all.sh` runs its
independent lanes (Python, registry, Nix, GitOps, OpenTofu, Home Assistant,
docs, secrets, flake) concurrently with per-lane buffered output printed in
lane order, aggregating every lane failure instead of stopping at the first;
`CHECK_SERIAL=1` restores sequential execution. Locally the Python suite
dominates, so concurrency is roughly wall-neutral there, but no lane waits on
an unrelated slow lane in CI. OpenTofu provisioning
(`just provision-check-deps`) exports `TF_PLUGIN_CACHE_DIR`
(`/tmp/tofu-plugin-cache` in CI) so repeat provider
installs reuse the shared plugin cache instead of re-downloading.

VM checks use `flake/tests/vm-host-pkgs.nix` to run virtiofsd with
`--inode-file-handles=never`. The default mode requests CAP_DAC_READ_SEARCH
when running as root, which ordinary Docker jobs lack. File descriptors keep
the same VM shares and assertions working without adding container capabilities.
The local and CI gates build the same checks.

Root CI builds also use `nix/kernel-modules-overlay.nix` for module aggregation,
applied to fleet hosts and every VM guest by `flake/flake.nix`. The pinned
[Nixpkgs aggregator](https://github.com/NixOS/nixpkgs/blob/09063bd1f2b36fd9fd793c36dfade7bd40a93dfc/pkgs/os-specific/linux/kmod/aggregator.nix)
uses a writable-directory test before running depmod and merging certificates.
For a single module source, buildEnv can link the output to the kernel's
read-only module tree. Root considers that input writable, enters it and
fails copying `modules.cer` onto itself. This stops cache publication and
can also fail an uncached Zot VM check.

The overlay replaces that permission assumption with a resolved-path check:
regeneration happens only inside the aggregation output. Linked input trees
are preserved; merged output-owned trees still regenerate dependency maps
and combine certificates. The overlay asserts the pinned upstream guard is
still present so a Nixpkgs upgrade prompts review of the workaround.
`checks.kernel-modules-aggregation` reproduces the old failure using a
writable input, verifies input bytes stay unchanged with the fix, and tests
merged certificates, empty module trees and inconsistent-version rejection.

### Dependency caching and timing visibility

Cache stores live on nas-01's system SSD mirror, not the single `tank` HDD:
CI containers fetch shells as many small random reads, and on a disk shared
with media and NFS that held IO pressure above 80% and made every cold step
crawl (moved 2026-10-19).

### niks3 cache

nas-01 runs the fleet's Nix cache, niks3, on port 8090. The maintenance
`cache-publish` operation, and the laptop's `nixos-publish`,
`nixos-lock-update` and `nixos-deploy` operations, push to it. Hosts
(`flake/modules/common-base.nix`), the flake's `nixConfig` and CI jobs
substitute from it at priority 30, ahead of `cache.nixos.org` (40). Fleet
deployment verifies it after activating nas-01. The
benchmark and the defect behind the patch are in
`bench/nix-cache/report/` on the `feat/nix-cache-benchmark` branch.

Attic, the previous cache on port 8080, was retired from substitution and
publication on 2026-11-10 (`python3-3.14.10` "Bad NAR Hash or Size" upload
stalls) and completely decommissioned on 2026-11-17 (`atticd`, port 8080,
`attic-client`, `zroot/attic`, `tank/attic`, `/persist/attic` and the unused
`attic_token` Woodpecker secret removed).

- niks3 keeps metadata in a local PostgreSQL (`/var/lib/postgresql`,
  persisted) and objects in its own Garage instance (`garage-nix-cache`) on
  `zroot/nix-cache`. Its S3 API listens on port 3910 on the LAN, because
  pushing clients upload NARs straight to it through presigned URLs that
  niks3 builds on `homelab.niks3Cache.address`; its RPC port stays on
  loopback. The
  fleet's main Garage stays on `tank`, which is too slow for cache reads
  (see above).
- `niks3-provision` creates the Garage layout, bucket, key, API token and
  signing key on first start and keeps them afterwards. The public key is
  `/persist/niks3/signing-key.pub`; the push token is
  `/persist/niks3/api-token`. CI holds a copy as the Woodpecker secret
  `niks3_token` (cron and deployment events); after rotating the file,
  update it.
- A niks3 path error or exit status fails `cache-publish`, so a niks3 fault
  shows as a red maintenance run.
- `cache-publish` first asks niks3 which targets it lacks
  (`scripts/ci/cache_missing.py`) and builds only those, so a run after no
  relevant change ends after evaluation. Until 2026-12-24 each half-hourly run
  copied every host closure into its container, about 27 GB of writes, and
  re-ran the unit suite.
- A target that fails to build (typically a VM check timing out under load)
  also fails `cache-publish`, but only after the targets that did build are
  pushed. Before 2026-11-21 one flaky check withheld every path, the cache
  went cold, and each full validation rebuilt about 13 minutes of VM checks.
  An evaluation failure, or an exit status the build report does not
  explain, still publishes nothing.
- Trusted key: `homelab-niks3-1:LXFpoJ6mA2PYYca5dMeXCu+I2Qqt6i8WeOlh5qTUhec=`.
  Rotating `/persist/niks3/signing-key` needs the new public key in every
  substituter list above first.
- niks3 publishes whatever the pushing store holds under the hash that
  store registered, so a path altered inside a CI container is served as
  corrupt: substituters log `hash mismatch importing path` and fall back to
  `cache.nixos.org` after two failed downloads. From 2026-12-16 that was
  `python3-3.14.10`, which carried an extra
  `__pycache__/sitecustomize.cpython-313.pyc`: Python 3.14 packages in the
  CI shells put that interpreter's site-packages on `PYTHONPATH`, and the
  shells' Python 3.13, running as root over the container's writable store,
  wrote bytecode into it (the same path had stalled Attic uploads in
  2026-11). The CI shells now write no bytecode and expose Python 3.14
  applications only as wrappers (`tests/test_dev_shell_python.py`). To
  evict a corrupt path so the next `cache-publish` uploads it again, the
  operator marks its narinfo and NAR objects GC-deleted on nas-01; niks3
  treats them as absent and the next push overwrites them:
  `sudo -u postgres psql -d niks3 -c "UPDATE objects SET deleted_at = timezone('UTC', now()), first_deleted_at = timezone('UTC', now()) WHERE key IN ('<hash>.narinfo', 'nar/<narhash>.nar.zst')"`.
  Check a path by decompressing its NAR and comparing its sha256 with the
  narinfo's `NarHash`.
- The server carries `flake/patches/niks3-garage-multipart-aborts.patch`
  (Mic92/niks3#661). Without it, parallel pushes against Garage can exit 0
  while leaving a narinfo whose NAR is gone. Drop the patch once upstream
  ships an equivalent fix.

A CI-published nas-01 closure (1180 paths) restored into an empty store
from niks3 alone, trusting only its key, on 2026-11-01.

### Fleet cache builder

`scripts/ci/cache.sh` uses bounded nix-fast-build evaluation by default for
homelab targets; laptop and ISO builds use the native builder. The
[matched warm-cache benchmark](../research/2026-10-23-nix-fast-build-benchmark.md)
found no consistent complete-job speed benefit from nix-fast-build. However,
the cold 23-target native publication in pipeline #6163 exceeded the CI
container's memory limit while evaluating configurations and building VMs;
the host kernel confirmed a memory-cgroup OOM kill of Nix. Bounded evaluation
keeps completed configurations out of a single long-lived evaluator.

The fast builder comes from pinned nixpkgs in the `ops` or `default`
development shell. Its selection is
generated from the native builder's same 26 homelab targets: seven host
systems, all sixteen checks and three development shells. `just cache-populate`
publishes the same target set, including the Zot service VM check. The fast
builder uses two evaluation workers, a 2048 MiB memory budget per worker and
two concurrent build jobs. The four VM checks (agent-workspace packet flow and
libvirt normalization, the Zot and niks3 services) build in a second pass,
one at a time: CI containers have no KVM, and four emulated tests sharing a
two-CPU trusted slot timed out booting niks3's VMs on every run for six hours
(2026-11-21).
The initial 1536 MiB budget caused worker restarts; the matched CI runs also
observed worker retries at the 4096 MiB combined budget in two fast runs.
The worker budget does not cap total process memory. The CI container's
8 GiB limit applies to evaluation and builds together.

Fast builds retain output GC roots until publication completes. The result
report must cover every requested target without failures or skipped jobs;
its output and derivation paths feed the existing source/build-input cache
publication and per-path upload retries. Missing tooling or a failed fast
build fails the job without silently retrying through another builder.

Set `HOMELAB_CACHE_BUILDER=native` or `fast` to explicitly select a builder.
Each invocation logs the backend, target count and build elapsed seconds.
Compare the same source revision and cache state, and distinguish evaluation
timing from complete build/upload timing. The fast tool's wrapper lives in
the operations tools, keeping its Python dependencies out of repository
Python and its closure out of ordinary validation shells.

All pipelines resolve the dev shell and build outputs from the local niks3
cache (`http://10.0.30.20:8090?priority=30`), ahead of `cache.nixos.org`
(priority 40). `just cache-populate` and `scripts/ci/cache.sh` push every
built output, flake source and build input to niks3, so devShell
dependencies are cached locally; `just cache-populate` reads the push token
from `NIKS3_TOKEN_FILE`. niks3 reports each path's result, and any error
fails the publication with the rejected paths listed.

### Branch latency

The Grafana **CI latency** dashboard reads node exporter textfiles on
homelab-04. Every five minutes woodpecker-latency collects successful branch
pushes in the latest 500 repository pipelines. It caches numeric observations
in its private runtime directory. It publishes only aggregate module estimates
to woodpecker_modules.json beside the node exporter textfile so the separate
policy user can read them. Prometheus retains the rolling series.
Check the collection age and sample counts before interpreting p95. A failed
collection can leave the previous textfile in place. Runner IDs come from
Woodpecker. Queue ends at validation workflow start. Bootstrap includes clone
and shell startup. Substitutions count copied paths, regardless of size.
Delivery measures branch creation to the main push that explicitly reused it
and to that push's first successful deploy-* child. Unmatched pushes are omitted.

Median and nearest-rank p95 targets in seconds are 25/60 scoped, 100/180 full
and 2/15 queue across scopes. The over-budget series is advisory. Branch logs
are untrusted. Only bounded module names and numeric median durations reach
the parallel test scheduler, where they affect order alone. Cold starts and
the offline repository-contract use the static slow-module list.

Both sandbox agents take branch jobs. Only homelab-04 advertises backstop=true,
leaving homelab-05 available during post-merge checks. If the local agent
is down, restore it to drain queued backstops. Revert the backstop label
selector before removing that agent label. Multi-host scoped changes evaluate
their selected hosts in one Nix invocation.

Timing visibility is provided by `scripts.ci.run` and `scripts.ci.timings_report`:
- `[PIPELINE AGE]` measures creation to the first timed command, including
  queueing, earlier steps and shell bootstrap. Use pipeline creation and
  workflow start timestamps from the API for root-workflow queue time;
  dependent workflows also require their prerequisites' finish timestamps.
- Individual lanes (`fmt`, `jev`, `gate`) and every full-gate check report
  execution times under `[EXECUTION BREAKDOWN]`. Cgroup memory peaks,
  OOM-kill deltas, CPU usage and CPU-throttling deltas distinguish
  resource limits from slow checks: usage near elapsed time multiplied by
  the container's CPU quota means the gate is quota-bound, while usage well
  below it means lanes are waiting on each other. Concurrent checks share
  counters, so their values overlap and must not be added together.
  SIGKILL alone does not establish
  OOM; missing cgroup files mean unavailable evidence.
- Flake builds also report `flake-repository-contract`, `flake-topology`,
  and the other check names in the same breakdown. Each measures the Nix
  invocation, including substitution and dependencies, rather than only
  the check's test process. `scripts/checks/flake_jobs.py` builds VM tests
  in their own pool. With `/dev/kvm` that is one per two CPUs of quota,
  at most two beside host evaluation in the 8 GiB limit; without it, one
  per four CPUs, because TCG guests two at a time in a two-CPU container
  miss their boot timeouts. At least one either way. Other checks build half the quota at once (at least two;
  `CI_FLAKE_BUILD_JOBS` overrides), so rebuilt VM tests no longer queue the
  unit suite behind them, and `repository-contract` splits the unit suite
  by module across `NIX_BUILD_CORES` workers (`scripts.ci.tests --jobs`).
  Builds overlap host evaluation and each other and sit inside
  `check-flake`; do not add their times to the parent lane. A quick invocation
  may indicate a cache hit; confirm substitution versus a build in the Nix
  log. Source changes still require a fresh contract build, and publication
  must succeed for subsequent disposable containers to reuse its output.

A current main push additionally runs opnsense-plan and cloudflare-plan
after validation, the plans that apply operations consume. GitHub sync and
cache publication run on the maintenance schedule instead, so a merge's
pipeline, which deployment operations require to have succeeded, ends a
minute or two after validation. A push that changes
registry/images.lock.json also runs
registry-lock-import after validation, so a reviewed lock entry is copied
into the registry by the same pipeline that lands it; when the push diff
cannot be read, the import runs anyway.

Cron schedules are owned by `config/ci/woodpecker-crons.json`, repository
settings by `config/ci/woodpecker-repository.json`, and the operations each
schedule runs by `config/ci/schedules.json`. Agents own the schedules: the
policy runs only read-only scheduled operations and mutations the catalog
grants to agents, and emits a failing `<operation>-operator-only` workflow
for anything else, so a schedule cannot run an operator-only operation.
Runner slot counts and CPUs likewise live in
`flake/modules/woodpecker-capacity.nix`, outside the enforcement code that
keeps the runners' trust settings. Reconcile the live
server with `just woodpecker-settings plan` and `just woodpecker-settings apply`.
`maintenance` runs twice an hour and carries the short work: webhook
watchdog, registry lock import, drift, retention, resolve, auth consistency,
the VIP data-plane watch, GitHub sync, and cache publication. The VIP watch
(`vip-dataplane-watch`) probes the LoadBalancer VIPs through OPNsense and posts
to the ntfy `homelab-alerts` topic when one stops answering; it reads the
Woodpecker secret `ntfy_token` (cron and deployment events; the ntfy publish token, the same
value as `NTFY_TOKEN` in `gitops/secrets/homelab-values.sops.yaml`). `release` promotes application images:
the CI policy starts it as soon as an application's release pipeline passes, and it
runs hourly as a fallback. Promotion opens a PR and, when the diff only moves
first-party digests (`CI_AUTO_MERGE_PROMOTION=first-party`), waits up to five
minutes for its required checks and merges it (`merge_when_validated` in
`scripts/ci/promote_commit.py`). `promote` runs `registry-advance` every 15
minutes, which never waits: each run checks its open PR once and leaves it to the
next one.
`nightly`
runs the slow proofs once a day: the GC fixture, OPNsense plan, dataplane
and inventory, NAS proof, the agent-workspace dry run, the fleet deploy and the
Home Assistant drift check (`home-assistant-drift-nightly`, which posts to ntfy
when live differs from Git), plus `nixos-deploy`. `weekly` runs `nixos-lock-update`, the
`registry-cve-audit` trivy scan of every locked image,
`uwagent-grades-refresh` ([uwagent](uwagent.md)) and the read-only
`wled-drift-weekly` check (`skills/wled-controller/SKILL.md`); both
laptop operations are described in [NixOS artifact
publication](nixos-publication.md). A schedule must finish well inside its interval; before the split,
the 30 minute schedule took about 100 minutes, queued behind itself, and every
queued operation then failed the current-main check.

A schedule run reuses main validation when a push, manual, or cron pipeline
already passed validation-v2 for the same commit within 24 hours, so it
spends no sandbox time revalidating an unchanged main. While main's own
validation of the commit is still running, a schedule runs only its ungated
watchdog and defers the rest to its next run rather than starting a second
full validation beside it. When the previous run
of the same schedule (Woodpecker records the cron name as the sender) is
still pending or running, the new run emits only a `schedule-overlap`
workflow. It passes while the earlier run is younger than an hour
(`STUCK_SCHEDULE_SECONDS`): that run does the work, and until 2026-12-22 a
red skip every 15 minutes made about 80% of schedule runs fail. Once the
earlier run is an hour old the skip fails, because the schedule is stuck,
and the repository monitor alerts on it. Schedules look for main's
validation among main's own pipelines of the last day
(`main_pipelines`), not the 50 newest of every branch, which a Renovate
burst had filled so that `fleet-reboot` queued its own full validation and
missed its window. A run created more than
six hours earlier (`STRANDED_SCHEDULE_SECONDS`) does not count: an agent
restart, such as homelab-04 switching itself, kills the job but leaves the
pipeline marked running, and on 2026-11-21 such a run failed every later
`promote` until it left the 50-pipeline window. Cancel stranded pipelines
by hand (`POST /api/repos/1/pipelines/<n>/cancel`).

Same-repository PRs normally defer to branch push validation as described
above. When the metadata or reuse checks cannot establish that path, the PR
pipeline validates rather than silently accepting missing proof.

Woodpecker cancels a superseded pending or running pipeline for the same
branch on push and pull request events. Cron is excluded because Woodpecker
treats every schedule on main as the same branch and would cancel one
schedule with another. Because any new push pipeline on main cancels the
running one, the policy rejects the config (HTTP 409) for a main push whose
commit is no longer the tip: restarting an older main pipeline fails
instead of killing the current main's run, and a late webhook for a
superseded merge ends in error without starting. Restart the current
main's pipeline instead. An automatic push or cron
operation that starts after main has moved exits successfully with a skip
message, since the newer main runs the same work; operator-requested
deployments still fail when their commit is no longer main.

The maintenance schedule runs the webhook watchdog ungated: it fails when a recent
push or pull request has no validation status past the grace period or a
pending validation past the stuck threshold, which is how a broken
Forgejo-to-Woodpecker delivery path shows up (Forgejo does not retry).
It repairs either case once per commit: when Woodpecker has no active
pipeline for the head and no manual one has run, it starts a manual
pipeline on the branch, whose validation-v2 posts the missing status, and
passes. It authenticates with `woodpecker_token`, a copy of the
homelab-agent Woodpecker token with push access to homelab. After
regenerating that token, update the secret. A ref
it cannot redeliver still fails the run with the reason.
Branch protection applies: no direct pushes to main; merges require the
green validation-v2 status. The external Obsidian publisher no longer writes
homelab main; it publishes images only and the maintenance promotion PR
carries the digest bump.

config/ci/operations.json defines all manual deployment targets. Select its
key as deploy_to when restarting successful current-main push or manual
validation. The catalog covers registry operations, publisher provisioning,
registry platform and nodes, DNS, Zigbee, LedFx, NAS proof, OPNsense,
Cloudflare, fleet, agent workspaces, Home Assistant, GitHub mirroring and cache.

`matrix-publish` builds and verifies the LED matrix image with its scoped
publisher and produces a reviewable Flux promotion patch. Provision its protected
credential and activate the immutable catalog before use. See
[Matrix releases](matrix-release.md).

The custom OPNsense agent ACL is reconciled by `opnsense-apply`. It plans
file and cache drift before firewall mutation, then converges and verifies
the ACL through a dedicated `opnsense_acl_ssh_key` file secret available only
to that protected deployment operation. The router host key is pinned in
source. Provision the SSH credential and activate the updated immutable
Woodpecker catalog before requesting this operation. See
[OPNsense agent access](opnsense-agent-access.md) for provisioning, recovery,
and the distinction between this deployment authority and agent read access.

For NixOS fleet changes, run `deploy-fleet`. It builds every changed host
and previews each activation (`switch-to-configuration dry-activate`) before
the first switch, so a host whose build or activation would fail stops the
run with the fleet untouched. `just deployment-report` gathers evidence without
deploying.
The task request authorizes the operation. They consider the configured fleet
and skip hosts already running their desired closure; the CI policy rejects per-run variable overrides,
so they do not provide host-level target selection. The operation catalog
enforces the prerequisite and consumes fresh validation for the same source
revision. Known disjoint main advances preserve that revision's artifacts. Apply operations expire after 24 hours. For a scoped deployment, use
the fleet deployer's explicit `--target` option only when the task authorizes
local deployment and the [NixOS host deployment runbook](nixos-host-deployment.md)
allows it.

For GitOps workloads, merging the authorized source change lets Flux reconcile
the commit. Verify the relevant Flux Kustomization and the workload behavior
after reconciliation. A successful CI operation or Flux reconciliation alone
does not prove application acceptance.

Validation and artifacts expire after 24 hours. Apply consumes the saved
binary plan for the same SHA and validation parent. Dry-run prerequisites
use completion receipts under that identity. The runner rejects stale main,
missing prerequisites, unsafe artifact paths, and completed operations before
executing commands. File secrets use mode 0600 and temporary storage.

Provider plan identities require read-only access; deploy identities require
service-specific write access. State credentials are separate from Garage.
Woodpecker command-step secrets require empty image filters and are event scoped. Only selected main
push and maintenance workflows receive their required secrets.

### Secret events

Changing which events or images may read a secret changes secret access: it
needs the operator's explicit approval, also when it is a live change with no
PR. A step only receives the secrets its own `environment` declares, so an
event grant reaches only the operations that name the secret.

Homelab repository (Woodpecker repo 1) secret events are derived, not
hand-kept: `secret_events` in `scripts/ci/prepare_platform.py` gives every
secret named in `config/ci/operations.json` the `deployment` event, adds `cron`
when an operation in `SCHEDULES` reads it and `push` when one of
`PUSH_OPERATIONS` reads it. A platform rebuild creates the secrets with those
lists, and `tests/test_prepare_platform.py` pins the deliberate grants:

| Secret | Events | Why |
| --- | --- | --- |
| `woodpecker_token` | `cron`, `deployment` | `webhook-watchdog` redelivers missed events. `application-provision` uses homelab-agent to activate private repositories and set their release secrets. |
| `supply_read_password` | `cron`, `deployment` | read-only supply token; the weekly `uwagent-grades-refresh` downloads its npm cache (granted live 2026-11-17, approved by the operator) |
| `madgrades_token` | `cron`, `deployment` | `uwagent-grades-refresh` |
| `forgejo_publish_token` | `cron`, `deployment` | scheduled publishers, including `uwagent-grades-refresh` |

The previous cron-only `woodpecker_token` needs the deployment event on
the running platform before `application-provision` can consume it. The
catalog and recovery bundle generator do not patch existing live secrets.
Both operations naming the token can receive it on deployment. No push
or pull request event is granted.

[Node application provisioning](application-ci.md#provision-a-node-application-publisher)
sets push-only repository secrets separately from homelab's event lists. In rupan-dev
(Woodpecker repo 4) and uwagent (repo 36), `supply_read_password` allows `push`,
`pull_request` and `manual`, which their node test steps need
([application CI](application-ci.md)); restore that list by hand after a
rebuild.

On 2026-11-17 the live events were reconciled with these lists (operator
approved): `github_token` lost `push` (`sync-to-github` moved from main pushes
to `maintenance` on 2026-10-18), `service_release_ssh_key` lost `cron` (its
publish operations are never scheduled) and `ntfy_token` gained `deployment`
(so `fleet-reboot`, `vip-dataplane-watch` and `switches-drift-nightly` can run
by hand). The
unused `attic_token` was deleted with the 2026-11-17 Attic decommission.

### Pipeline retention

Woodpecker 3 has no server-side retention, so `woodpecker-retention.service`
on homelab-04 (`flake/modules/woodpecker.nix`, script
`flake/modules/woodpecker_retention.py`) purges old pipelines every day at
04:40 local time. It also runs 20 minutes after its timer starts (at boot or
on the deploy that adds or changes it). It lists every repository from
`GET /api/repos` and runs the pinned
`woodpecker-cli pipeline purge <repo-id> --older-than 720h --keep-min 50` on
each one. Deleting a pipeline removes its workflows, steps, logs and any
config no other pipeline uses.

- **What stays:** each repository's newest 50 pipelines (by number, whatever
  their branch, event or status), plus everything from the last 30 days. The
  server refuses (422) to delete running, pending or blocked pipelines; the CLI
  logs the refusal and continues, and the journal counts them as "refused".
- **Identity:** `woodpecker-retention`, a Woodpecker admin that is not an
  operator (`OPERATOR_AUTHORS` in `scripts/ci/policy.py`), so its token cannot
  trigger operator deployments. Listing all repositories needs Woodpecker
  admin and deleting a pipeline needs repo admin, which a Woodpecker admin has
  on every repository, including new ones. It needs no Forgejo repository
  access. Its token is the `woodpecker-retention-token` key in
  `secrets/hosts/homelab-04.sops.yaml`. The unit receives it through
  `LoadCredential` under `DynamicUser`, and the CLI gets it through its
  environment, never through argv. The unit can reach only loopback.
- **Failures:** the unit never fails (a failed unit blocks NixOS deploys).
  `WoodpeckerRetentionFailed` alerts instead. See
  `homelab_woodpecker_retention_success`,
  `homelab_woodpecker_retention_last_run_timestamp_seconds` and the
  per-repository `homelab_woodpecker_retention_deleted_pipelines` and
  `homelab_woodpecker_retention_refused_pipelines` on `homelab-04-node`, and
  `journalctl -u woodpecker-retention`. A run stops after 5 hours; the next
  run continues where it stopped.
- **References:** ship, the approvals service and the CI policy
  look up pipelines only for current main or the newest 50. Pipeline numbers
  quoted in docs, PRs and commits older than 30 days stop resolving, and so
  does `just ship --resume` for a merge older than that.

Create or rotate the token (operator, once):

1. Forgejo site admin: create user `woodpecker-retention`. It needs no
   repository access.
2. Woodpecker as the operator: Settings > Users > Add user
   `woodpecker-retention` (registration is closed), then edit it and tick
   Admin.
3. In a private window, sign in to Woodpecker through Forgejo as that user,
   then copy the token from User settings > CLI & API. To rotate, use Reset
   token there, which revokes the old one.
4. Run `sops secrets/hosts/homelab-04.sops.yaml` and set
   `woodpecker-retention-token: <token>`. Ship it; the next run reads the new
   credential.

Deleted rows go onto SQLite's freelist, so the database file does not shrink.
New rows reuse that space, so after the first purge the file stays roughly
flat. To return the space to `/persist` once (operator, as root on
homelab-04, while no pipeline is running):

```sh
db=/persist/woodpecker/server-data/woodpecker.sqlite
# Free pages and page size, as the server's own user (do not create root-owned -wal/-shm files):
sudo -u woodpecker nix shell nixpkgs#sqlite --command \
  sqlite3 -readonly "$db" 'PRAGMA page_size; PRAGMA page_count; PRAGMA freelist_count;'
systemctl stop woodpecker-server
stamp=$(date +%Y%m%d-%H%M)
for f in "$db" "$db-wal" "$db-shm"; do
  [ -e "$f" ] && cp -a "$f" "/persist/woodpecker/manual-backups/$(basename "$f").pre-vacuum-$stamp"
done
sudo -u woodpecker env SQLITE_TMPDIR=/persist/woodpecker/server-data \
  nix shell nixpkgs#sqlite --command sqlite3 "$db" 'PRAGMA integrity_check; VACUUM; PRAGMA integrity_check;'
ls -l "$db"*   # all files still owned by woodpecker
systemctl start woodpecker-server
curl -fsS http://127.0.0.1:8000/healthz
```

VACUUM writes a full copy of the live pages to a temporary file (hence
`SQLITE_TMPDIR` on `/persist`, since `/tmp` is tmpfs), then copies it back.
It needs free space of about twice the live data. On this NVMe disk expect a
few minutes per GiB of live data. CI is offline for that long; agents
reconnect by themselves. If either integrity check fails, stop the server,
copy the backup over `$db` (and `-wal`/`-shm` if they were saved), and start
it again. Delete the backup from `manual-backups` once CI has run normally for
a day. The nightly dump then shrinks too.

## Agent Forgejo access

Agents open Forgejo PRs with the `tea` CLI (in the dev shell) as the dedicated
machine user, never as a personal account and never with a token committed to
the repo. Publishing a branch, opening a PR, and merging it change shared
repository state and use the standing delivery authorization in `AGENTS.md`.
A merge can trigger Flux deployment. Branch protection
(`config/ci/forgejo-protection.json`)
applies to the machine user too: no direct pushes to main, merge requires
green `ci/woodpecker/validation-v2` and `policy/merge` statuses.

One-time setup, by a human in the Forgejo UI:

1. Create user `homelab-agent` and add it as a collaborator with write access
   to `JEFF7712/homelab` only.
2. As that user, generate a token with exactly `read:user`, `read:repository`,
   `write:repository`, `read:issue`, `write:issue` (`read:user` is mandatory:
   the API rejects tokens without it). No admin, user-write, or other
   scopes. When letting `tea login add` mint the token, pass the same list
   via `--scopes`.
3. On each machine agents run on: `tea login add --url http://git.internal:3000`,
   pasting the token when prompted. It lands in `~/.config/tea/config.yml`
   (mode 0600). Never copy that file into the repo or backups.
4. Required for agents that publish branches: generate a dedicated key per
   agent machine
   (`ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_homelab_agent -N ''`),
   register its public key on the `homelab-agent` account in the Forgejo UI
   (Settings, SSH Keys; the API requires `write:user`, which the agent token
   deliberately lacks), and add a `git-agent` Host alias in `~/.ssh/config`
   with `IdentitiesOnly yes`. Push with
   `git push git-agent:JEFF7712/homelab.git <branch>`. Verify the alias with
   `git ls-remote git-agent:JEFF7712/homelab.git HEAD` before the first push.
   Agent branches must use this identity; `origin` may authenticate as another
   Forgejo account.

Agents deliver changes with [`just ship`](ship.md), which owns the push,
PR, required checks, merge queue and deployment sequence. Use the
[workflow guide](../agent-workflow.md#publishing-changes) for access diagnostics.
Do not replace either required status with a manual merge.

Rotation: revoke the token in the Forgejo UI, generate a replacement with the
same scopes, and re-run `tea login add` on each agent machine. Treat a leaked
token as compromised until revoked; it can push branches and merge PRs.

The deploy policy admits `homelab-agent` for routine catalog mutations marked
`"agent": true` under the task's standing delivery authorization. Operator-only
operations remain held. Before admitting an agent mutation, the active policy
compares the operation's protected source inputs with its deployed baseline.
Changed authorization/storage sources require an exact-content passkey grant;
changing a covered file invalidates the grant, while unrelated main commits do
not. `policy/merge` independently holds changes to agent-bounding controls before
merge. See [approvals](approvals.md) and [merge policy](merge-policy.md).

Saved plans are checked for completeness. Authorization changes, persistent-data
deletion, management-connectivity loss and bulk destruction require the operator
before apply. The agent must stay within task scope and establish backups and
recovery before intended persistent-data destruction.

Source validation must pass for the operation's exact source SHA. Both policy
and runner reject superseded related inputs, while known disjoint main changes
can preserve an older validated revision. The runner's job clone is depth-1
and tree-filtered, so its ancestry and diff commands fetch missing objects
lazily and must all carry the read identity; before 2026-11-18 only the
fetch did, every compatibility check failed, and any operation whose source
main had moved past was rejected as superseded. The runner now logs
`Source compatibility check failed:` with git's error when the check itself
fails. A failed unrelated main operation does not block deployment;
exact-source prerequisites remain mandatory.

Triggering deployment needs the bot's own Woodpecker API token: sign in to
Woodpecker once as `homelab-agent` via Forgejo, create a token from that
profile, and store it as `~/.config/woodpecker/token` (mode 0600) on each
agent machine. Production credentials stay in CI. High-risk exceptions use the
[passkey approvals service](approvals.md); `ship` files the request rather than
giving an operator token to the agent. Never commit tokens.

## Recovery

An idle `repository-contract` build can be a blocked test cleanup rather than
an OOM. Pipeline #15720 stalled with a fake Forgejo server in `accept()` and
its test waiting in `shutdown()`. A closed `QuestionBroker` had left its accept
thread alive, allowing it to consume a connection after the descriptor was
reused. Broker shutdown must wake and join that thread before closing its
listening socket. Capture the worker stacks and cgroup OOM counters before
retrying a run with this symptom; quiet buffered logs alone do not identify it.

A pipeline can fail before posting a validation status. Read its API `errors`
field when no workflows exist: connection refused at `127.0.0.1:8010/config`
points to `woodpecker-policy.service` on homelab-04. If configuration succeeds
but clone and validation are killed without logs, inspect the assigned agent's
journal and Docker availability. An active agent process does not prove that
`docker.service` and `docker.socket` are running. Confirm target identity,
declared unit state and maintenance activity before restoring stopped services
within authorized recovery. Retry only the affected pipeline after those
prerequisites are healthy; preserve the original failure evidence.

A Woodpecker server restart can cancel its own deployment workflow through
gRPC while the host switch completes. Before retrying, inspect the running
host generation, service health and node cordon state. If activation succeeded,
finish the remaining targets with the local `just deploy-fleet --target <host>`
path from the exact validated commit. Preserve the required drain and
health checks; a killed CI job does not prove the host switch failed.

Keep a newly registered remote agent disabled until its host credentials,
server filter, SSH tunnel and container limits have been verified. Deploy
homelab-04's tunnel account before expecting the homelab-05 tunnel to connect.
To remove the extra capacity, disable that agent in Woodpecker, let its current
job finish, then disable `homelab.woodpeckerSandbox.enable` through source and
the fleet deployment path. Restore the recorded host generation if activation
degrades the node. Recheck kubelet allocatable resources after either change.

For a stranded pipeline, compare its workflow IDs against the administrator
queue and actual agent execution before canceling that specific pipeline with
the supported `POST /api/repos/1/pipelines/<number>/cancel` endpoint. This
preserves logs. Woodpecker 3.19 can leave old workflow rows marked running
after their parent becomes killed when no agent remains to report completion.
Those rows do not establish slot usage; exclude terminal parents from active
queue and utilization calculations. Do not cancel or restart unrelated work.

There is no second scheduler. When Forgejo or Woodpecker is down, follow
[Forgejo disaster recovery](forgejo-disaster-recovery.md).
