# Local container registry operations

## Scope and ownership

`registry.rupan.dev` is the only container registry endpoint for the new homelab. Zot runs as a native NixOS service on `nas-01`, stores data in `tank/registry`, and is reverse proxied with host-managed TLS. niks3 (`http://10.0.30.20:8090`) is the Nix binary cache. NixOS owns the host service, storage, DNS client configuration, and k3s runtime configuration. Flux owns Kubernetes consumers. CI owns image import and host deployment.

Upstream images are fetched on first use. `registry.rupan.dev/upstream/<registry>/<repository>@sha256:...` is served from local storage, and zot fetches the digest from its public registry when it is missing (`extensions.sync` in `flake/modules/zot-registry.nix`). First-party images (`apps/**`) are only ever published. See [Upstream images on demand](#upstream-images-on-demand). Public registries, Helm repositories, Git repositories, ACME, and application egress remain separate dependencies.

## Isolated service contract

`nix build ./flake#checks.x86_64-linux.zot-registry-service` boots the actual Zot
NixOS module with nginx, runtime credentials and a mounted disposable registry
filesystem. It rejects anonymous and incorrect credentials, denies reader
writes and publisher writes outside its namespace, then pushes and pulls a
locally generated OCI image through verified test TLS. The test checks the
manifest digest and every blob's size, hash and content before and after
restarting Zot, and checks that authentication and reader permissions persist.

The fixture uses a tmpfs mount, disposable credentials and a local certificate;
it contacts no production service or external ACME provider. It verifies service
restart persistence, not disk-reboot persistence, ZFS recovery or backup restore.

## Declared state and preflight

Zot and the k3s registry configuration are deployed configuration, not a pending
migration. Inspect `flake/hosts/nas-01/default.nix`, `flake/modules/zot-registry.nix`,
`flake/modules/k3s-server.nix`, and the five cluster host declarations. Every k3s
node loads `/persist/secrets/k3s-registries.yaml` and pulls only through the local
registry (`--disable-default-registry-endpoint`); there is no upstream fallback
configuration.
The lock and `gitops/clusters/homelab-01/` own image mappings and Flux paths.

Before a service or storage change, collect fresh NAS pool/mount/capacity checks,
`just status cluster`, resolver answers from consumers, and authenticated digest
verification. A dated pre-install inventory does not establish current capacity,
node count, runtime configuration or recovery readiness. NixOS pins the registry
hostname locally on consumers; shared DNS declarations are described in
[fleet inventory](fleet-inventory.md).

## Required runtime material

Provision these as protected files before the corresponding NixOS activation. Do not commit their contents or place them in the Nix store.

| Host | Path | Required content |
| --- | --- | --- |
| `nas-01` | `/persist/zot/htpasswd` | bcrypt htpasswd entries for active node, importer, maintenance, and publisher identities |
| `nas-01` | `/persist/zot/access-control.json` | generated from the committed lock by `scripts.registry access-control` |
| `nas-01` | `registry-restic-password` in `secrets/hosts/nas-01.sops.yaml` (sops-nix) | restic repository password, recoverable with the operator age identities |
| `nas-01` | `cloudflare-dns-api-token` in `secrets/hosts/nas-01.sops.yaml` (sops-nix) | narrowly scoped Cloudflare DNS API token for DNS-01, shared by Zot, Forgejo and the npm cache |
| each k3s node | `/persist/secrets/k3s-registries.yaml` | generated node-only registry authentication and explicit upstream rewrites |
| Woodpecker operation container | protected container auth file | importer or project-specific publisher credential, never an administrator credential |

Keep the restic password outside the backup repository as encrypted recovery material. A restic repository cannot recover the password stored only inside itself.

The Woodpecker operation catalog (`config/ci/operations.json`) maps environment
variables to protected secrets and lists `file_secrets`. Use the exact operation
entry. Common inputs:

| Variable | Scope |
| --- | --- |
| `SSH_DEPLOY_KEY`, `HOSTS_KNOWN` | Existing strict host deployment identity and known-hosts data |
| `REGISTRY_HTPASSWD_FILE` | bcrypt entries for every generated ACL identity |
| `REGISTRY_NODE_PASSWORD_FILE` | password for the `node` htpasswd identity |
| `REGISTRY_SOURCE_AUTH_FILE` | OCI auth file for source registries |
| `REGISTRY_IMPORTER_AUTH_FILE` | destination OCI auth file for the ongoing `importer` identity |
| `REGISTRY_MAINTENANCE_AUTH_FILE` | recovery-only destination auth file for the `maintenance` identity |

Generate the policy before creating htpasswd entries:

```sh
just registry-access-control /tmp/zot-access-control.json
jq -r '[.adminPolicy.users[], .repositories[].policies[]?.users[]] | unique[]' \
  /tmp/zot-access-control.json
```

The generated policy also grants the dedicated `projectctl-pull` identity read
access to the locked uv validation and Woodpecker clone image repositories.
It has no wildcard, application, publication, or administrative permissions.
The development projects' CI pulls with it: each repository's
`registry.rupan.dev` entry in Woodpecker holds the password. Exact repository entries retain node reader
and importer permissions because Zot uses the longest matching policy.

The other generated policy identities are `node`, `importer`, `maintenance`, and one
`publisher-<project>` identity for each first-party destination in the lock.
Initially create htpasswd entries only for `node`, `importer`, and
`maintenance`. Add a project publisher's
htpasswd entry and protected producer credential only when that producer is
authorized for cutover. A policy entry without an htpasswd credential is inert.
Zot chooses the longest matching repository path, so every exact application
policy explicitly includes both its publisher and the node reader. The CI
platform job regenerates the same policy from the reviewed lock and installs it
as a runtime file.

The retired migration identity has no policy entry, htpasswd entry, or CI
credential. The old bootstrap import path is removed. Node rollout verifies the
full lock with the read-only node identity before activation. The ongoing
`registry-update-import` operation uses the upstream-only `importer` identity.

Zot authorization roles are intentionally separate:

- nodes can read required `apps/**` and `upstream/**` repositories but cannot create, update, or delete;
- a project publisher can create and update only its `apps/<project>` repository;
- the importer can create and update only `upstream/**`;
- the maintenance identity is the only identity allowed to delete or administer.

Verify these boundaries with attempted allowed and denied operations before cutover.

### Rotating a publisher credential

Publisher credentials are per project. Rotation changes one htpasswd entry and the matching producer repository secret. Never reuse another project's password and never print, log, or commit the plaintext.

1. Confirm the generated access-control policy still grants that exact `publisher-<project>` identity write access to only its `apps/<project>` repository.
2. Generate a new random password and a bcrypt verifier locally with `htpasswd -nbB publisher-<project> "$password"`. Keep the plaintext only in a shell variable or protected temporary file with `umask 077`.
3. Replace only that user's line in `/persist/zot/htpasswd`, preserving every other entry. Install the replacement atomically as `root:zot` mode `0640`. Do not use `root:root` mode `0600`; the zot service reads the file as the `zot` group and will reject every identity if it cannot read it.
4. Restart zot. The restart reloads the htpasswd file. With `storage.fastRestart = true` enabled in NixOS, Zot checks the persistent BoltDB stamp (`meta.db`) and skips the full storage filesystem walk on startup when the binary version and storage configuration fingerprint match. Note: Out-of-band filesystem modifications or restores bypass metadata reconciliation unless forced by temporarily setting `services.homelab-zot-registry.fastRestart = false` or clearing the stamp.
5. Wait until an anonymous `GET https://registry.rupan.dev/v2/` returns 401, then verify the new credential succeeds on a read and a write within the publisher's own repository.
6. Store the same plaintext as the producer repository's protected `REGISTRY_PASSWORD` secret, then run one producer build and confirm a new `0.0.N` tag.
7. Shred temporary material and confirm the job trace contains no credential. Keep a root-only backup of the previous htpasswd file outside Git for rollback; restoring it also requires a zot restart and the same readiness check.

The common failure mode is updating the file with restrictive ownership or permissions and restarting before the replacement is readable. Treat a registry-wide authentication failure as a permissions and zot-restart problem before rotating any other identity.

## Non-destructive dataset preparation

Do not run disko against the existing tank. On `nas-01`, first inspect `zpool status tank`, `zfs list tank/registry`, and `findmnt /tank/registry`. If the dataset is absent, the authorized operation is equivalent to:

```sh
sudo zfs create -o mountpoint=legacy tank/registry
sudo install -d -o zot -g zot -m 0750 /tank/registry
sudo mount -t zfs tank/registry /tank/registry
```

If it already exists, verify its pool identity, mountpoint, ownership, and contents instead of recreating it. Service activation must fail when `tank-registry.mount` is unavailable.

## Deployment and consumer configuration

Use [`just ship`](ship.md) for requested source changes. It routes ordinary
fleet changes and follows promotion patches; explicit registry maintenance uses
the hyphenated operation keys in `config/ci/operations.json`, including
`deploy-registry-platform`, `deploy-registry-dns`, `deploy-registry-node-01`
through `deploy-registry-node-05`, and their catalog prerequisites. Inspect the
operation before selecting it: platform and node bootstrap steps install runtime
credentials and are broader than an ordinary NixOS service update. The node
operations are the only writers of `/persist/secrets/k3s-registries.yaml`: run
one for a newly installed or reinstalled node, after rotating the `node`
password, and when `scripts.registry node-config` output changes. Ordinary
NixOS changes go through `deploy-fleet`, which builds the same host-named
configuration and leaves the credential file alone.

1. Verify target identity, storage mounts, available capacity, backup recovery
   and the exact source/lock before activation.
2. Verify imported manifest/index digests, platform coverage and required
   referrers before changing a consumer or its registry rewrites.
3. Roll nodes through the catalog's dependency chain; preserve k3s API, etcd
   and node readiness checks and do not clear node image caches.
4. Verify resolver answers, TLS, anonymous denial and credential role boundaries
   from the consumer network. Prove an uncached pull of a locked image and
   inspect fresh containerd and Zot logs.
5. Verify the affected Flux Kustomizations and application behavior after merge.

Flux consumers use canonical `gitops/<app>/` paths. The temporary
`gitops/registry-cutover/` overlays are retired; do not recreate them.
Routine deployment follows the standing task authorization. Protected control
or storage changes retain the [approval holds](approvals.md).

## Import and update rules

`registry/images.lock.json` is the authoritative mapping for import, policy, update discovery, retention, and node mirror rewrites.

### Upstream images on demand

- **Pin digests, never tags.** Zot answers a digest from local storage without
  contacting upstream. It answers a tag by asking upstream first and moving the
  local tag to match, so an `upstream/**` tag means whatever upstream serves
  today. `verify`, `copy` and `reconcile-retention` therefore ignore the tags of
  upstream lock records.
- **Offline.** A digest fetched once is served while upstream is down. One never
  fetched is a 404 then.
- **Retention.** Fetched digests carry no tag. The `upstream/**` policy sets
  `deleteUntagged: false`, so collection keeps them. Nothing removes old upstream
  digests; watch `tank/registry`.
- **Access.** Any identity that can read `upstream/**` can make zot fetch a public
  image from the six configured registries. Anonymous requests still get 401.
- **A new registry** needs an entry in `upstreamRegistries` and a
  `deploy-registry-platform` run. `tests/test_zot_registry_module.py` fails when
  the lock names a registry without one.
- **Large images.** The first request waits for the whole image. Nginx gives up
  after 15 minutes; zot continues for up to an hour, and a retry finds it done.
- **Staging.** A fetch lands in `/persist/zot-sync` (NVMe) and is then copied into
  `tank/registry`, which is one hard disk. Zot has one storage-wide lock, and
  collection holds it while it scans a repository, so heavy writes to that disk
  make every pull wait, first-party ones included. Keep the import concurrency at
  3. Each zot restart starts a collection pass, so do not run
  `deploy-registry-platform` during a large import.
- `registry-lock-import` reads every locked digest, which prefetches a missing
  one. It copies an image itself, under a `retention-deployed-*` tag, only when
  zot cannot serve it.

To roll back, revert the `sync` block and run `deploy-registry-platform`. Keep the
retention policy, or collection deletes every digest that was fetched untagged.

### Prefetch before reference

An upstream image moves in one change: declaration, lock record and workload.
Fetch the image first:

```sh
just registry-prefetch registry.rupan.dev/upstream/<registry>/<repository>@sha256:<digest>
```

It runs one short-lived pod in `default` that pulls the image through the
registry without starting its program, then prints a
`Registry-Prefetched: <repository>@<digest>` line. Put that line in a commit
message of the change. `scripts/registry/ordering.py`, run by
`scripts/checks/registry.sh`, fails a pull request that references a
`registry.rupan.dev/upstream/...@sha256:` digest when it is neither in the lock
at the merge base nor named by such a line. The check trusts the line; it does
not ask the registry.

Zot would fetch the image on first use anyway, but Flux applies a merged
manifest at once. A Recreate deployment stops its old pod, then waits for the
fetch, or cannot start at all if upstream is down (Home Assistant, 2026-10-27).

### CI bootstrap image

Normal Woodpecker validation and operation images are fixed by the deployed
policy and use the local registry. Kubernetes workloads must use locked local references unless the registry
policy records an explicit exception.

### CloudNativePG operator and PostgreSQL cluster images

CloudNativePG's manager/bootstrap image and all three PostgreSQL clusters use
local digest-pinned references. The chart image tag includes the digest so its
`OPERATOR_IMAGE_NAME` environment variable, which selects bootstrap init
containers, matches the manager container exactly. Database references retain
major-version tags alongside their digests for the operator's version parsing.
`gitops/platform/cnpg/registry-sources.yaml` declares the upstream source digests
for inventory and import. Image discovery includes CNPG `imageName` fields.

Import and verify the lock's destination manifests with `registry-lock-import`
before promoting their desired references. The import is killed after 45
minutes (`timeout` in `config/ci/operations.json`): on 2026-11-20 one sat 90
minutes after its copies had finished and held every waiting ship. Copies are
idempotent, so re-run it with `just ship --resume <merge-sha> --deploy
registry-lock-import`. A missing local database image can
stall an otherwise healthy replica replacement. The initial migration preserves
the exact digests observed running in the cluster; it changes the pull source,
not PostgreSQL versions or data formats. Verify the manager and every database
instance, including bootstrap init containers, use local images after rollout.


`just check` and `just check-changed` validate the saved snapshot offline without
refreshing it. The explicit live `just registry-check` recipe, also used by the
registry CI lane, refreshes the sanitized snapshot before evaluating drift.
The refresh reads Pod, Job, and
CronJob image specifications/status from the current Kubernetes context and
writes only `registry/observed-images.json`; when no cluster is reachable it
warns and validates against the committed copy. Refresh manually when you need
an up-to-date snapshot without running the full check:

```sh
just registry-snapshot-live
just registry-inventory
just registry-check
```

Promotion enforces observed drift only while the snapshot is under a day old.
An older snapshot describes itself rather than the cluster, so promotion
prints a warning naming its age instead of failing; before this, manual digest
bumps left the snapshot pinning superseded digests and blocked every
first-party promotion. The scheduled `registry-promote-first-party` and
`registry-promote-nix-agent` operations pass `--allow-observed-drift`: any
promotion leaves the snapshot pinning the superseded digest until the next
refresh, so they report drift in `promote-report.json` instead of failing
on it. `just doctor --live` flags a snapshot older than a week.

Provision or rotate a scoped publisher with
`just registry-provision-publisher apps/<name> [...]`. The lock-rendered
access policy must already grant exactly one `publisher-*` identity write
access; the recipe sets a fresh password, restarts zot once, verifies the
credential, installs the deployment-scoped Woodpecker secret
`registry_<name>_publisher_auth_file`, and prints the rollback htpasswd path.

Service releases (`scripts/ci/service_release.py`) use a builder-held
credential instead, so they need no operator step.
`just ship --resume <main> --deploy registry-provision-publishers` checks
that the live policy grants each such release's publisher, leaves a held
credential that still authenticates alone, and otherwise swaps a fresh
htpasswd entry on nas-01 (checksum-guarded, one zot restart, rollback file
printed), verifies it and installs the auth file at
`/persist/service-release-ci/publishers/<release>.json` on homelab-04 for the
`service-release` account. The run uses the fleet deploy key and creates no
Woodpecker secret. Because `registry_htpasswd_file` never learns these
entries, `deploy-registry-platform` replaces whatever the secret holds for a
builder-held identity with its live entry before installing it. To rotate one, remove its
auth file on homelab-04 (root) and rerun the operation.

The snapshot command is read-only against the cluster. Review the generated
snapshot diff before updating or resolving the lock.

`registry/images.lock.json` is the only committed image record. The inventory
is regenerated from the repository whenever it is needed and written under
`artifacts/registry/`; never commit it. Promotion leaves the lock's
`generated_at` header untouched so concurrent lock changes do not conflict on
it.

```sh
python -m scripts.registry inventory --output artifacts/registry/images.inventory.json
python -m scripts.registry resolve --inventory artifacts/registry/images.inventory.json --output registry/images.lock.candidate.json
python -m scripts.registry plan --lock registry/images.lock.json
python -m scripts.registry copy --lock registry/images.lock.json --concurrency 3 --image-timeout 900 --report artifacts/registry/copy.json
python -m scripts.registry verify --lock registry/images.lock.json --report artifacts/registry/verify.json
python -m scripts.registry check --lock registry/images.lock.json
```

Resolution is network read-only. Copy is an explicit CI mutation. Verification is remote read-only. None of these commands may log credentials. Update desired state only after the destination digest is verified.

Copy imports are incremental and resumable. Each image is copied in its own bounded
worker, with a per-image timeout and progress messages on stderr. Existing matching
tags and required referrer tags are reused, and concurrency defaults to 3 (valid
values are 1 through 8).

For an upstream update, resolve the upstream tag, verify publisher authenticity according to that image's policy, copy the immutable digest and required referrers, verify the destination, then propose the local digest change. A local tag alone is not update discovery.

The on-demand `registry-resolve` Woodpecker operation (no schedule runs it) produces an inventory, candidate lock, and exact
copy plan without changing the registry. It shares `registry-content` with the
other registry clients and uploads diagnostics even when resolution fails.
For existing local upstream mirrors, it verifies the local manifest digest
before falling back to the upstream registry, while preserving the canonical
upstream identity in the candidate. Docker Hub reads use `registry-1.docker.io`;
OCI credentials are selected for the requested registry.
After review, the Woodpecker `registry-update-import` operation
copies and verifies only the candidate's upstream records under the serialized
content lock. Promote
the candidate lock and matching overlay digest changes in a normal reviewed
Git commit only after that operation succeeds. Registry operations run on
Woodpecker (see docs/runbooks/ci-pipelines.md).

The CI lock gate validates the lock before inspecting the live cluster. A
rollout can briefly leave old pods running after the new digest is committed,
so the gate refreshes and checks live policy up to ten times, with 20 seconds
between failures. Invalid locks fail immediately; policy that does not converge
still fails with the check's exit status.

`registry-update-import` is explicitly selected after reviewing the candidate
and its retention plan. The candidate is a proposal: importing it without
retention tags can leave content unreferenced and eligible for collection. The Woodpecker `registry-lock-import` operation is the
opposite case: it runs on the maintenance cron and on any main push that
changes the lock (when the push diff cannot be read, it runs
anyway). It
re-imports the lock that is already committed and reviewed, so no decision is
involved; it exists to heal a partial import or a manifest the collector took.
The two operations look interchangeable and are not.

### Semantic upstream version discovery & non-automerge policy

Upstream image versions are tracked using semantic versioning (`SemVer`), respecting distro/flavor suffixes (such as `-alpine`, `-distroless`, `-full`, or `-security-01`):

```sh
python -m scripts.registry discover-upstream \
  --lock registry/images.lock.json \
  --report artifacts/registry/upstream-discovery.json \
  --constraint minor
```

Key rules:
- **Flavor preservation:** An image on `1.27-alpine` will only select candidates with the `-alpine` suffix (e.g., `1.28-alpine`), never cross-upgrading to `-debian` or unsuffixed variants.
- **Pre-release isolation:** Stable tags will not propose `-rc`, `-beta`, or `-alpha` versions.
- **Constraints:** `--constraint patch`, `--constraint minor` (default), or `--constraint major`.
- **Non-automerge policy:** In `renovate.json`, container images managed by `flux`, `kubernetes`, and `dockerfile` have `"automerge": false`. Discovered candidates report `"automerge_permitted": false` because container image updates require manual review and mirroring to `registry.rupan.dev` before gitops manifests can consume them.
- **No mirror lookups:** Renovate skips every `registry.rupan.dev/**` reference. Mirror tags never repoint (below), so a lookup could never find a newer digest, and Renovate holds no registry credential. An image is tracked only through its tagged upstream declaration in a `registry-sources.yaml` or `base-images.yaml`; images used across several areas are declared in `gitops/shared-images/registry-sources.yaml`. A pin whose upstream tag has since moved is declared under that tag with the pinned digest, so Renovate proposes the current build. Its lock record carries only the retention tag, because the digest is already mirrored and the floating tag may already point elsewhere. LinuxServer images use regex versioning in `renovate.json`, because docker versioning never moves past their `-lsN` suffix. PostgreSQL majors are disabled, including the CNPG `postgresql` and `cloudnative-vectorchord` images.
- **Declaration bumps carry their lock records:** a Renovate bump to a declaration file runs `python3 -m scripts.registry.declarations` as a post-upgrade task. It resolves each newly declared reference from its upstream registry and appends its lock records to the same branch, leaving every existing record in place, and omits a destination tag the mirror already holds on another digest. Without this, a bump fails the registry check ("consumer is not an exact locked local digest"), and declaration PRs piled up unmerged. Merging such a PR does not move the workload; the scheduled `registry-advance` rebuilds it with its consumers (below). Run the same command locally after editing a declaration by hand.
- **One PR per chart or image:** Flux and Kubernetes manifest updates are not grouped. A `registry-sources.yaml` or `base-images.yaml` bump needs its import and consumer digest before it does anything, so a combined PR (#95) stalled on its slowest item. Producer base images also stay on Python 3.12 and Node 24; their release pins live outside `base-images.yaml` and move together. No Helm chart bump automerges, and the observability and platform `registry-sources.yaml` files are not tracked at all, because each chart upgrade moves with its images (below).

### Advancing an upstream image (agents)

Renovate's image PRs only change an upstream declaration, so they do nothing
until the image is mirrored and its consumers move. An agent takes one over
with `scripts/registry/advance.py`:

1. Branch from the Renovate commit (not the Renovate branch, which Renovate
   force-pushes), then run
   `python -m scripts.registry.advance mirror --base origin/main`. It resolves
   only the declarations the change added and merges their records into the
   lock, keeping every other record ID.
2. Run `python -m scripts.registry.advance adopt`. It moves each consumer whose
   mirror digest is no longer declared to the one locked declaration of that
   repository, and reports anything ambiguous instead of guessing (exit 1).
3. Run `just registry-prefetch` on each new mirror reference, commit with the
   lines it prints, and `just ship`. Renovate closes its PR once main carries
   the update.
4. After Flux applies it, run
   `python -m scripts.registry.advance verify <changed manifests>`. It waits
   for each workload's rollout and requires its running pods, init containers
   included, to report the new digests. On failure revert the workload's digest
   with `just ship`; the mirrored image stays harmlessly in the registry.

Helm chart images and producer base images keep their own procedures below.

The scheduled `registry-advance` operation (`promote` schedule,
`scripts/ci/registry_advance.py`) does all of this without an agent, in one change per image: its registry request
fetches the image before it publishes. When the consumers may not move yet
(outside their hours, an earlier update still settling, PostgreSQL clients, or a
fetch that has not finished) it lands the declaration and lock alone and a later
run moves the consumers.
Eligible updates keep the same major version, outside the namespaces and
repositories `config/registry/advance-policy.json` denies (kube-system,
flux-system, PostgreSQL). Its windowed namespaces (home-assistant,
music-assistant, voice) restart users' services, so their adopts land only
between 01:00 and 03:00 America/Chicago, clear of fleet-reboot's 03:00-05:00;
their mirrors land any time. cloudflare is open: its two replicas roll. Every consumer is a
Deployment whose main container has a readiness probe, or a CronJob that runs
at least weekly and is not suspended; init containers count, because `verify`
checks their digests too. StatefulSets, DaemonSets, monthly or rarer CronJobs,
majors and floating tags stay with a person or the controller. Images used
only outside `gitops/` (the nix image in CI and voice-supply builds) stay
manual: their consumers include `scripts/ci/policy.py`, which is enforcement
code.

Nested registry declarations are eligible for the same mirror checks. The
`mirror_without_workload` list in `config/registry/advance-policy.json` allows
same-major imports for shared Python, Beets and the chart-managed CNPG
operator even when no workload uses the previous digest. Existing consumers
still pass the usual checks. Chart pins and backup clients keep their own gates.

Producer base images (`gitops/producer-base-images/base-images.yaml`) need no
consumer to be mirrored. In this repository, their adopters are the
development projects' CI step images (`config/ci/projectctl-contracts.json`), where a bad image fails
a project build without touching a running service. Producer Dockerfiles in
other repositories update there. The Woodpecker clone image pinned in
`flake/modules/woodpecker.nix` is enforcement code: it is mirrored, but the
pin moves only with the operator's approval.

One change restarts at most four Deployments (`MAX_RESTARTS`); an image shared
by more, such as busybox, moves in batches, each settled before the next. The
registry check refuses any PR that brings more than five new upstream images
(`MAX_IMAGES` in `scripts/registry/ordering.py`; a HelmRelease's images count
once) unless a commit message carries `Image-Batch: <reason>`.

Each run settles what is pending, then publishes at most one change. When a
change's PR fails the required checks, that run fails; later runs print
`held <pr>`, leave the PR as it is and take the next candidate. The same
content is tried again six hours after the failure, and different content at
once (`FAILED_RETRY`, `content_key`), so fix the cause on main and the PR
clears by itself. The steps:

1. **Settle.** Every adopt the schedule merged in the last eight days without
   a verdict is checked, oldest first, once the Flux Kustomization owning each
   changed path has applied a revision
   at least as new as the merge. `verify` must pass for Deployments, except
   those scaled to zero. A CronJob
   is never run off schedule: its first scheduled run on the new image after
   the merge decides (`scheduled_runs`), and until it has completed or failed
   the adopt stays unsettled. A healthy adopt gets a
   `registry-advance: verified` comment. A failed one is reverted by a
   `registry-advance/revert-<pr>` PR, merged on the required checks, whose body
   names the digest (`reverted: <mirror>@<digest>`). That digest is never
   adopted again, so the next release is tried fresh. A revert ends the run.
   An adopt still waiting (for Flux, or for a weekly job's run) holds only the
   repository it moves.
2. **Adopt.** The first consumer left on an undeclared digest, in a repository
   no pending adopt holds, moves once the registry serves the replacement.
   Each consumer file is judged on its own, so an ineligible one stays behind
   without holding back the rest.
3. **Mirror.** The oldest eligible Renovate image bump is rebuilt on current
   main: only Renovate's declaration change, plus that image's records from
   `advance mirror`. It lands on a `registry-advance/mirror-*` branch and is
   merged on the required checks. Renovate's own branch carries a lock that
   overlaps every other registry change, so it is never merged; Renovate
   closes it once main declares the new image.

The run reads cluster state through the read-only `registry-advance`
ServiceAccount (`gitops/automation/registry-advance-access.yaml`). Its
kubeconfig is fetched per job from the fixed `registry-advance` SSH credential
issuer using the protected `registry_issuer_ssh_key`. It expires within one hour
and is removed at job exit. The issuer cannot select another identity; see
[Kubernetes CI credentials](kubernetes-ci-credentials.md) for the staged rollout.
The existing role can get, list and watch workloads, pods, CronJobs, Jobs and Flux
Kustomizations, and nothing else. The legacy `registry_advance_kubeconfig` and
`registry-advance-token` are retained only until new issuance and scheduled-job
acceptance pass, then must be revoked separately.
Each run's log says why every other update waits.

### Refreshing an image under the same tag

A lock may name each repository tag once. When a rebuild keeps its tag (a
digest refresh), merge the new lock record with only its
`retention-deployed-*` tag and leave the floating tag on the old record;
consumers pin digests, so nothing reads the floating tag.

### Upgrading a Helm chart

HelmReleases pin their app images through `postRenderers` digests, so a
chart-only bump runs new templates and CRDs on the old image (external-secrets
had drifted to app v2.10 under chart 2.12). For each chart upgrade:

1. Render the old and new chart with the release's values (`helm template
   --repo <url> --version <v>`) and diff the whole pod specs: images, args,
   `securityContext` and container ports. ntfy 1.7.0 switched to uid 1000,
   which root-owned files on NFS cannot accommodate (NFS ignores `fsGroup`),
   and moved its pod port, which Cilium policies match after Service
   translation.
2. Add the new images as `tag@digest` to the area's inventory-only
   `registry-sources.yaml`, generate the inventory and lock into scratch
   files, and merge in only the new records.
3. In the same change bump the chart version and its post-renderer digests. Run
   `just registry-prefetch` on each new mirror reference and commit with the
   lines it prints. Ship, then verify the HelmRelease and the running digests.

The scheduled `registry-advance` run does these steps itself for a Renovate
chart PR whose render, with the release's values, differs only in
post-renderer-pinned image tags, labels and annotations, and CRD schemas that
only grow (`scripts/ci/chart_advance.py`): once the registry has fetched the new
images, one `registry-advance/chart-bump-*` PR declares and locks them and moves
the chart and digests together. It
settles on pods (the schedule cannot read HelmReleases): within two hours no
pod may run a moved image's old digest and a Ready pod must run each new one,
or `registry-advance/chart-revert-<pr>` puts both back. Pod spec, RBAC, config
or rule changes, added or removed resources, `valuesFrom`, bumps that move no
image, `flux-system`/`kube-system` releases (reloader) and
`advance-policy.json` `hold_charts` (the Renovate engine, CloudNativePG) stay
with a person; the run prints why.
- **Flux system manifests:** Renovate does not update `gitops/clusters/homelab-01/flux-system/gotk-components.yaml`. Its image has no `flux` binary, so it could only bump the version comment, and two such header-only bumps merged before 2026-11 while the controllers stayed on Flux v2.9.0.

### Upgrading Flux

1. Generate the new components with the matching CLI:
   `flux install --version=<v2.x.y> --components=source-controller,kustomize-controller,helm-controller,notification-controller --export > gotk-components.yaml`.
2. Mirror the four controller images at the tags that manifest names, merging
   only their new records into `registry/images.lock.json`, and confirm `registry-lock-import` copied them.
3. Replace each `ghcr.io/fluxcd/<controller>:<tag>` in the manifest with its
   `registry.rupan.dev/upstream/ghcr.io/fluxcd/<controller>@sha256:...` mirror
   digest, then review the CRD and RBAC diff before shipping. The
   `kustomization.yaml` patch keeps the namespace's Pod Security label.

### Decoupled CVE audits and delta reporting

Vulnerability scanning (via Trivy, Grype, or Zot vulnerability scans) is deliberately decoupled from routine image copying and lock verification. Image copying (`copy`) and verification (`verify`) remain content-integrity operations that are never blocked by scanner tool or vulnerability database outages.

Out-of-band CVE audits and delta tracking run weekly via the
`registry-cve-audit` CI operation (Sunday, in the `weekly` schedule), or
locally via `just registry-cve-audit`. Each run scans every locked image
with trivy by digest-pinned destination reference, then folds the reports
into the CVE report:

```sh
python -m scripts.registry scan \
  --lock registry/images.lock.json \
  --output artifacts/registry/trivy-scans.json
python -m scripts.registry audit-cves \
  --lock registry/images.lock.json \
  --scans artifacts/registry/trivy-scans.json \
  --previous-report artifacts/registry/cve-report.json \
  --report artifacts/registry/cve-report-new.json
```

The audit exits nonzero when any image is vulnerable or unscannable, so
the weekly schedule goes red on findings. Triage `new_cves` in
`artifacts/registry/cve-report.json`.

Key guarantees:
- **Indeterminate status:** Scanner infrastructure errors (timeouts, network errors, CVE database download failures) are recorded as `status: "indeterminate"` and `scanner_status: "error"`. They are never reported as clean passes (false negatives) and do not trigger phantom vulnerability alerts.
- **Delta tracking:** Compares current findings against `--previous-report` to generate `new_cves`, `resolved_cves`, and `unchanged_cves`. Only `new_cves` represent fresh security risk requiring triage, eliminating alert fatigue.

## Reading a failed drift check

The check asked for 401 and called it missing content three times, at 54, 45
and 8 images, each time a different scattered subset that recovered on rerun.
The cause was not Cloudflare, and the runbook previously said it was. zot's
journal settles it: the registry received every one of those requests and
answered 401 itself, with no authenticated identity, in one contiguous run
starting partway through the check and lasting to the end of the job.

So the discriminator is the status zot returns, not the shape of the run:

- `404` on a manifest is the registry stating the content is gone. That is a
  positive signal and is reported as drift.
- `401` is the registry rejecting the credential. It says nothing about content,
  so the record is inconclusive.
- `403` is the access policy denying a read, which is a real answer about who
  may read what, and is reported.

A `401` burst partway through a run is worth investigating on its own: the
journal is the place to start, with
`journalctl -u zot --since "<window>"` on `nas-01`, which logs every request
with its path, status and identity. Until that is understood, treat a burst as
a client-credential or rate problem, not as content loss.

For an application base-image pull, also check that repository's
`registry_read_password` secret. These are separate values per Woodpecker
repository even when they authenticate as the same `node` account. A
successful Bookshelf release does not validate rupan.dev's copy. At
2026-10-21 20:12:24 America/Chicago, rupan.dev release 23 failed with
`htpasswd bcrypt compare failed` while other identities succeeded. Updating
only its secret from `secrets/registry-node.sops.json` preserved its event
and image filters, and release 25 completed. This case required credential
alignment, rather than throttling changes or rotating the live account.

### Registry scheduling and credentials

Registry authentication bursts were observed under the former GitLab stage
scheduler. For the current scheduler, inspect `config/ci/operations.json` and
`config/ci/schedules.json`. Registry content operations share the
`registry-content` resource group, serializing their clients. Scheduled
read-only work also shares the bounded schedule group.

Every ordinary Woodpecker operation requires successful `validation-v2` for its
source and the catalog's declared prerequisite. `registry-lock-import` runs on
lock-changing main pushes and maintenance to restore the committed
lock. Both process current declarations first, so maintenance retries an
image import canceled by a newer main push before checking older retained digests. `registry-update-import` is an explicitly selected candidate import.
Drift checks notify and fail their own workflow; they do not replace source
validation or exact-digest verification. See [CI pipelines](ci-pipelines.md).

A missing credential is an authentication prerequisite failure. Investigate
401 bursts in Zot's journal before concluding that content disappeared. A run
with widespread unreadable records is inconclusive, while a successful read
that proves a wrong digest remains drift.

## First-party promotion

First-party sites (`0.0.N` tags, plus `ism` on `latest`) roll out without a
manual pin. The scheduled `registry-promote-first-party` Woodpecker operation lists producer
tags and, when the producer has already published the candidate to
`registry.rupan.dev/apps/<project>`, commits the lock and consumer
digest updates together so `check-registry` stays green. Promotion is
verification-only: it never mirrors content, because only `publisher-<project>`
holds a write grant on its destination repository. Candidates the producer has
not published are reported as skipped.

Before a candidate is promoted, `smoke_test_image` reads its manifest, config
and layers from the registry and walks the layer stack (symlinks and
whiteouts included) to confirm the entrypoint or command resolves to a file
with an execute bit. A candidate that fails is skipped with a `smoke test
failed` reason and the lock keeps the previous digest. This is the check that
would have stopped the bookshelf release whose `/app/dotnet/dotnet` was mode
0644, which otherwise rolled out as `permission denied` crash loops. Images the
check cannot read (zstd layers, no declared command, over 2 GiB) are promoted
and listed under `unverified` in the promote report. It proves the entrypoint
is executable, not that the application starts.

The local registry is the source of truth for first-party images. Lock records
point at `registry.rupan.dev/apps/<project>` and GHCR stays a backup push from
the producer pipelines, not a promotion dependency. Promotion migrates
remaining externally-pointed records to the local registry once the pinned
digest is verified there. Flux picks the commit up on its normal interval. End
to end, a site push reaches the public site in roughly: site CI plus image
build, then the promotion schedule interval, then Flux reconciliation
(GitRepository `1m`, Kustomizations `10m`).

```bash
python -m scripts.registry promote --lock registry/images.lock.json
python -m scripts.registry promote --lock registry/images.lock.json --dry-run
python -m scripts.registry promote --lock registry/images.lock.json --only apps/rupan-dev
```

The maintenance promotion uses the catalog's scoped Forgejo publication
credential and `scripts/ci/promote_commit.py` to open and merge a promotion PR
through required checks. The separate
`registry-promote-nix-agent` operation owns the nix-agent promotion exception.

After explicitly migrating a producer pin to Woodpecker's `0.0.(1000000 +
pipeline number)` tag range, promotion stays in that range. Legacy timestamp
tags are numerically larger but must not roll an enrolled producer back to an
older image. Producers still pinned to legacy tags retain their existing
selection until explicitly migrated.

## Producer ownership

Producer source and release contracts are declared in `config/ci/applications.json`
and `config/ci/projects.json`; do not infer ownership from a developer's old
checkout path. Application publication uses Woodpecker and the enrolled
`forgejo-<id>` publisher identity; see [Application CI](application-ci.md).
The Renovate dashboard and reviewer now run from Flux-managed ConfigMaps on
retained upstream images; see [Forgejo automation runtime](forgejo-automation-runtime.md).
They no longer depend on the old custom-image producer.

Producer changes belong in their owning repositories and must remain within the
requested scope. Build once, use the producer's exact repository grant, verify
the remote digest, and let the promotion update the lock and Flux
consumer together. Keep recovery artifacts until their replacements are verified.

## Backup and restore

The `registry-backup` timer in `flake/modules/nas-data.nix` snapshots
`tank/registry` and backs up that snapshot, `/persist/zot` and `/var/lib/acme`
to encrypted Restic on `/mnt/backup-local/registry-restic`. It prunes with
`--keep-daily 7 --keep-weekly 5 --keep-monthly 6` and runs
`restic check --read-data-subset=5%` before recording success. Keep the password
independently. This separate disk and local sanoid snapshots do not cover loss
of the NAS site; see [independent platform recovery](sovereign-platform-recovery.md).

New snapshots use host `nas-01`, tag `registry-v2` and `--group-by host,tags`
for backup and retention. Grouping by the timestamped ZFS source path retains
every run indefinitely. The corrected policy deliberately excludes legacy
untagged snapshots. Review `restic forget --host nas-01 --tag registry-v2
--group-by host,tags --keep-daily 7 --keep-weekly 5 --keep-monthly 6 --dry-run`
before acceptance. Do not retag or delete legacy snapshots until an operator
has reviewed the retained generations and a usable restore.

Before accepting backup:

1. Confirm `registry-backup.service` completed and `restic check` passed.
2. Restore the full repository plus `/persist/zot` into an isolated alternate path.
3. Start a separate zot instance against the restored path with isolated credentials and port.
4. Authenticate and pull retained current and rollback digests.
5. Repeat the cold pull while upstream registries are blocked only in the disposable test environment.

Do not disrupt the production router to simulate an outage. Do not enable age-based deletion or untagged cleanup until a tested retention fixture proves deployed digests, rollback digests, indexes, and referrers survive.

### Garbage-collection and retention behaviour

Verified against zot 2.1.20 on 2026-09-29. This section previously claimed the opposite of the first two points; the correction matters because it changes what can delete a deployed image.

- **Untagged manifests are deleted by default.** `pkg/retention/retention.go` `HasDeleteUntagged` returns true when `storage.retention.policies` is unset and `gc` is enabled. A repository that matches no policy gets the same default, which is the case for `apps/**`; `upstream/**` has a policy with `deleteUntagged: false`. An absent retention policy is not the safe state; it is the permissive one.
- `storage.gc` is true with `GCInterval` 24h and `GCDelay` 1h, so an image that loses its tag is collectable after about an hour. A pass starts shortly after the service comes up and then follows the interval.
- Blob GC and untagged-manifest deletion are separate. An untagged manifest reachable from an index is retained, so seeing one untagged manifest survive does not show that untagged deletion is off. Only a `keepUntagged` rule or `deleteUntagged: false` in a repository policy prevents it.
- The `mgmt` extension is compiled in unconditionally and cannot be enabled or disabled: zot logs `mgmt extensions configuration option has been made redundant and will be ignored`, and `GET /v2/_zot/ext/mgmt?resource=config` already answers 200. It exposes no collection trigger, so it offers no way to provoke a pass on demand.
- For `apps/**`, the `retention-*` tags in `registry/images.lock.json` are the only thing keeping a deployed digest reachable once its promotion tag moves on. A tag repointed at the wrong manifest therefore makes the correct manifest collectable.

**Hypothesis for the ledfx incident of 2026-09-29, not an established cause.** The default cleanup above makes this sequence possible: the
index `sha256:a5ff8549...` was served at some point, the tag
`upstream/ghcr.io/ledfx/ledfx:retention-deployed-a5ff8549a847d1b2` was repointed at the amd64 child manifest, the index became untagged, and
a pass collected it once `GCDelay` elapsed. None of those steps is established by evidence held today. What is established is the end state:
the locked index returned 404, the retention tag resolved to the child, and the pod ran on the node's containerd cache so nothing reported
the loss until a reschedule would have failed with `ImagePullBackOff`. Earlier notes here claimed the index had never been stored; that
inference rested on an untagged manifest surviving, which proves nothing, since manifests reachable from an index are retained.

Settling it needs the `registry_lock_import` reports from 2026-09-23 to 2026-09-29, which would show whether the copy reported
`copied` or `reused` for that tag and when the destination first diverged, or `journalctl -u zot` retention-module lines for the repository.
Until one of those is checked, treat the sequence as a hypothesis and do not build on it.

The lock and copy guards cover this for first-party images. The copy step refuses to overwrite a tag whose digest differs from the lock. `scripts.registry verify` fails
when a locked digest is absent from the destination, and for `apps/**` it also resolves every `destination_tags` entry and compares it to
the locked digest, so a repointed tag is caught even when the manifest itself is intact. `registry-drift-check` runs verification over the whole lock in Woodpecker's
nightly schedule, using node credentials because the importer only reads `upstream/**`,
and notifies ntfy while preserving a failing result.

The disposable collection fixture is implemented in `scripts/registry/gc_fixture.py`
and exposed as `just registry-gc-fixture` and the `registry-gc-fixture` CI operation.
It tests retention-tag survival, untagged collection, the `upstream/**` exemption and repointed-tag loss using
the pinned binary. Read its report for the exact covered cases; this does not
establish complete index, referrer or backup recovery coverage. Never provoke
collection on production as a test.

## Peer-to-peer image caching (Spegel in K3s)

K3s server nodes run with `--embedded-registry` (configured via `homelab.k3s.registry.embeddedRegistry = true;` in `flake/modules/k3s-server.nix`). This activates the embedded Spegel distributed OCI registry mirror across the cluster:
- **Port requirements**: TCP port 5001 is open across VLAN 30 (`10.0.30.0/24`) in `networking.firewall.extraInputRules` for peer discovery and gossip.
- **Node registries configuration**: `scripts.registry node-config` generates `/etc/rancher/k3s/registries.yaml` with explicit mirror blocks for both upstream registries (`docker.io`, `ghcr.io`, etc.) and `destination_registry` (`registry.rupan.dev`).
- **Resolution order**: When containerd requests an image, it queries the local Spegel registry mirror API on port 6443. Spegel checks via peer gossip (port 5001) whether any peer node in the cluster holds the requested image blob. If cached by a peer, the blob is resolved from that peer. If absent from all peers, containerd falls back to `https://registry.rupan.dev` using the credentials in `configs."registry.rupan.dev"`.

## Rollback

Keep the pre-registry NixOS generations and previous external image references until recovery acceptance is complete.

- Consumer failure: revert the Flux cutover commit through Git, reconcile, and verify the retained upstream digest.
- Node runtime failure: activate the recorded previous NixOS generation on only the affected node, then verify etcd and scheduling health before touching another node.
- Registry service failure: stop consumer migration, keep existing Pods running, restore the previous NAS generation, and diagnose against the preserved dataset.
- Corrupt or missing content: do not advance desired state. Re-import from the lock or restore the registry into isolation, then verify the exact digest.

## Producer base images and npm cache

First-party producer Dockerfiles (`JEFF7712/rupanism`, `JEFF7712/rupan-dev`,
`JEFF7712/distrojeff-site`, `JEFF7712/obsidian-vault`) must not pull from
public registries. Base images are declared in
`gitops/producer-base-images/base-images.yaml` (inventory source only, never
applied by Flux), mirrored into `upstream/docker.io/...` by the registry
import lane, and referenced by producer Dockerfiles as digest-pinned
`registry.rupan.dev/upstream/...` references. Update flow: bump the tag in
`base-images.yaml`, regenerate the inventory, resolve/import/verify, promote
the lock, then update the Dockerfile digests. Until the lock carries the
mirrored digest, `registry check` fails on the unmapped entry by design.

`npm ci` and `bun install` in producer builds route through the pull-through
cache at `https://npm.rupan.dev` via `npm_config_registry` (honored by both
managers). The cache is plain nginx `proxy_cache` on `nas-01`
(`flake/modules/npm-cache-proxy.nix`), not a registry application: tarballs
cache for a year, packuments for 10 minutes, authenticated requests bypass and
are never stored. The cache is regenerable from upstream and is deliberately
excluded from sanoid snapshots and restic backup. `tank/npm-cache` is declared
in `tank-config.nix`; on first deploy create it non-destructively like the
registry dataset:

```sh
sudo zfs create -o mountpoint=legacy tank/npm-cache
sudo install -d -o nginx -g nginx -m 0750 /tank/npm-cache
sudo mount -t zfs tank/npm-cache /tank/npm-cache
```

Deployment sequence: create the dataset, deploy `nas-01` (TLS uses the
existing registry Cloudflare token file, no new secret), apply the Unbound
override (`opnsense-apply`), verify `npm.rupan.dev` resolves to `10.0.30.20`
from a runner and a k3s node, then smoke-test with
`npm_config_registry=https://npm.rupan.dev npm view tslib version`.

Known remaining external dependencies (documented, not blocked): Debian apt in
the Quartz builder (`git` for plugin clones; apt-cacher-ng is the follow-up if
this must close), Google Fonts (vendored in rupanism via `next/font/local` and
in Quartz via `fontOrigin: local`), mermaid diagrams on Quartz pages (cdnjs at
runtime), ACME, and Git itself.

## Nix snapshotter pilot

The nix-snapshotter work is a separate pilot after conventional OCI acceptance. It must first pass a disposable NixOS VM matrix for the exact pinned k3s version, authenticated Attic substitution, file-valued paths, reboot, garbage collection, cache outage, ordinary OCI compatibility, and rollback. Do not use `nix:0` references in the initial pilot. A pilot failure does not roll back or invalidate the completed OCI registry migration.
