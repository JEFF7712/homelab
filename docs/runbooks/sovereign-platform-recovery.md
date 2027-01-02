# Independent platform recovery

## Status and scope

This is the recovery plan and acceptance contract, with dated checkpoint and
drill observations below. The original source inspection was on 2026-10-14
against `1a34ee17ed62851af1e8d71f42baa10b197d617c`; later sections record
subsequent work. Complete independent platform recovery remains **unproven**
until all relevant acceptance gates have fresh receipts. Historical work-item
priorities and approvals do not override the current task or deployed source.

The next executable milestone is a clean, isolated recovery of Darkbit from a
declared recovery checkpoint while the original NAS, production cluster, and
public internet are unreachable. A successful local rebuild, image archive, or
backup job is supporting evidence, not that milestone.

This plan covers local source, supply, CI, Kubernetes, secrets and application
state. Cloudflare public ingress, ACME issuance, R2 availability, external APIs,
and third-party purchasing are external integrations. LAN service acceptance
does not establish recovery of these external integrations.

Related procedures:

- [Application lifecycle contract](../research/2026-10-08-sovereign-application-lifecycle-rfc.md)
- [Forgejo and platform state recovery](forgejo-disaster-recovery.md)
- [Registry recovery](local-registry.md#backup-and-restore)
- [PostgreSQL recovery](postgres-disaster-recovery.md)
- [Router recovery](opnsense-recovery.md)

## Failure domains and permitted survivors

| Scenario | Unavailable | Eligible survivors | Claim after a passing test |
| --- | --- | --- | --- |
| A: NAS storage loss | NAS system/data pools, including Forgejo, Zot, niks3 and Garage | Surviving compute nodes, operator workstation, independently held keys, detached backup disk if demonstrably intact, offsite repository | Recovery from lost NAS storage; surviving node caches must be declared |
| B: complete NAS loss, WAN available | NAS hardware and every disk attached to it | Operator-held recovery media, independently held keys, verified offsite backups, surviving compute nodes | Recovery independent of the NAS; still dependent on offsite provider and WAN |
| C: NAS and cluster loss, WAN denied | Original NAS, attached backup disk, all production nodes and their caches, production DNS and public services | A clean replacement host, explicitly exported offline recovery media and separate key custody | Independent local recovery for the tested checkpoint and workloads |

Use scenario C for the governing sovereignty test. A backup disk mounted on the
NAS is a separate storage device, not an assumed survivor of losing the whole
NAS. R2 is useful for B; C needs a complete, verified offline export made before
the simulated loss. A directory under `/home/rupan/sovereign-recovery` is off the
NAS, but is not proven offsite, immutable, or protected against loss of the
workstation. Record the workstation as a survivor only when the scenario allows
it, and copy the sealed checkpoint to another independently held device.

## Observed state and limits

These observations identify recovery inputs; they do not certify a complete set.

| Component | Authoritative source and recovery material | Coverage or evidence | Remaining acceptance gap |
| --- | --- | --- | --- |
| Forgejo | `flake/modules/forgejo.nix`; `/persist/forgejo` including `data/forgejo.db`, repositories under `/tank/forgejo-nvme/seed/repositories` | Platform backup snapshots `zroot/persist` and `zroot/forgejo` together, then `tank/forgejo`. Since 2027-01-01 `/persist/{forgejo,garage,niks3}` are stored under `/persist/.zfs/snapshot/platform-backup/`; older snapshots hold them at the root. If the repository root is a link, restore `/tank/forgejo-nvme/seed/repositories` from the same backup as the DB. Never promote the frozen HDD copy over newer refs. | Restore DB, repositories, package blobs, LFS, attachments and configuration together; exercise package download, Git clone and authentication |
| Woodpecker | `flake/modules/woodpecker.nix`; `/persist/woodpecker/server-data/woodpecker.sqlite` and top-level config files; credentials in `secrets/hosts/homelab-04.sops.yaml` and `secrets/woodpecker-clone.sops.env` | Platform backup uses SQLite online backup and copies top-level files; the encrypted credentials recover from Git with an operator age identity | Restore server and signed policy with agents stopped; verify repository IDs, secrets, OAuth and protected status contexts against restored Forgejo |
| Garage and infrastructure state | `flake/modules/nas-s3.nix`, `flake/modules/tofu-state.nix`; `/persist/garage`, `/tank/s3`, `/persist/tofu-state` | Platform backup takes crash-consistent ZFS snapshots of Forgejo/Garage without stopping them (zroot metadata before tank data) and separately snapshots state SQLite and TLS/credential files | Prove metadata/object consistency and exact state serials/lineages; keep state writers and CI authority disabled until validated |
| Platform backup destination | `flake/modules/platform-backup.nix`, `scripts/ci/platform_backup.py`; `platform-backup.env` in `secrets/shared/platform-backup.sops.yaml` | Live NAS and homelab-04 environments were mode 0600 and pointed at R2; timers enabled. Last observed exits: NAS 2026-10-14 12:05:15 CDT, runner 12:00:39 CDT, both success | Job success is not a restore receipt; independent password/access custody and complete offline repository export remain preflight requirements |
| Zot | `flake/modules/zot-registry.nix`, `flake/modules/nas-data.nix`; `/tank/registry`, `/persist/zot`, `/var/lib/acme` | Registry backup declares encrypted Restic on `/mnt/backup-local/registry-restic`, excludes its own password, prunes daily/weekly/monthly generations, checks a subset | Verify actual snapshot freshness, recover the password independently, export accepted/rollback/bootstrap images and restore-test them; same-host disk does not cover B or C |
| niks3 cache | `flake/modules/niks3-cache.nix`; `/persist/niks3` (signing key, API token, S3 key), `/var/lib/postgresql` (persisted), `/srv/nix-cache` (`zroot/nix-cache`: its own Garage metadata and data) | `/persist/niks3` is exported in the `nas-01` platform backup; declared as the sole local fleet and dev-shell substituter (Attic decommissioned 2026-11-17) | Cache bytes can be rebuilt only with retained inputs. Clients already declare its public key; preserve `/persist/niks3/signing-key`, or coordinate a trust-key rotation |
| npm and other build supply | `flake/modules/npm-cache-proxy.nix`, `config/ci/applications.json`, `services/*/` | npm endpoint is an nginx pull-through cache, explicitly disposable; application lanes retain named supply in Forgejo packages | Verify every selected lock entry/toolchain against restored package files. A cache miss must fail offline; do not count this endpoint as a retained Verdaccio registry |
| Host and container bootstrap | `flake/`, `registry/images.lock.json`, fleet source bundles | Laptop/ISO publication receipt exists under `nixos/2026-10-13/publication-1600/`; ISO extraction and signature/hash checks recorded | ISO boot and laptop full-closure restore are unproven; neither receipt establishes replacement NAS/server OS closures, recovery utilities or all bootstrap images |
| k3s and Cilium | `flake/modules/k3s-server.nix`; `/persist/etcd-snapshots`, server token and registry credentials | Source schedules daily 03:00 etcd snapshots with retention 14; Cilium images use local digest pins | No independent etcd/token export was found in the inspected platform backup. Cilium chart 1.20.1 still uses `https://helm.cilium.io`; retain chart bytes/digest and Helm installer dependencies before scenario C |
| Flux and secret distribution | `gitops/clusters/homelab-01/flux-system/`, `gitops/clusters/homelab-01/secrets.yaml`, `.sops.yaml` | Git source is Forgejo SSH; secrets Kustomization requires `flux-system/sops-age` | Retain Flux controller images/manifests, Git read credential, SSH known hosts and an independently decryptable age identity. Secret ciphertext in Git cannot bootstrap its own missing key |
| Application state | Application catalog, app manifests and individual recovery runbooks | Separate DB dumps, selected PVC backups and prior per-app restore receipts exist | Build a per-app state/backup/key ledger, including node-local data, media references and models; platform backup is not a backup of every PVC |
| Native voice | `services/voice-supply/`, `docs/runbooks/jarvis-voice.md` | Off-NAS archive `voice/2026-10-13/native-images-1700.tar.gz`: 5,562,598,114 bytes, 114 OCI blobs verified; accepted/rollback/base roots present; production and transcript receipts retained | This proves those artifacts and runtime checks, not a fresh Docker-store restore or recovery of the complete voice platform |

Platform snapshots on NAS and runner have separate timestamps. They are not an
atomic cross-host checkpoint. Reconcile Forgejo refs, package versions, CI
records and state fingerprints before selecting an accepted checkpoint.
The GitLab failover lane was retired on 2026-11-09; it was never the
scenario C bootstrap route.

## Circular dependencies and the escape paths

| Cycle or hidden dependency | Required escape path |
| --- | --- |
| Rebuilding the NAS needs Nix inputs from the niks3 cache on that NAS | Boot a retained, tested installer and import complete signed host/recovery-tool closures from offline media before any Nix evaluation needing remote fetches |
| Restoring Zot needs a Zot image from Zot | Start the native Zot service from the imported NixOS closure, or a separately exported verified OCI image with an already available engine; do not pull it from the lost registry |
| Offline CI needs Forgejo packages, but restoring Forgejo needs CI | Restore Forgejo DB/files/packages directly with preinstalled tools; CI is not a bootstrap prerequisite |
| Flux needs Forgejo and age credentials, while secret distribution needs Flux | Seed only the Git read/known-hosts, registry-read and SOPS bootstrap identities from independent escrow before enabling reconciliation |
| Cluster networking needs a Helm chart fetched before networking is operational | Retain the exact Cilium chart, installer image, rendered configuration and required CNI/bootstrap images; make the drill use these retained inputs |
| State recovery needs Garage and its metadata/secrets | Restore Garage metadata, object data and RPC identity as one checkpoint before state clients; verify state backend authority instead of initializing an empty backend |
| Restic password or R2 access is stored only in the backup or lost host | Keep decryption material separately and test access from the recovery host; provide an offline Restic repository export or fully restored checkpoint for C |
| Private DNS, public ACME, SSO or NetBird is needed to reach recovery services | Use console access, isolated static addressing/private DNS and retained valid TLS trust or an isolated recovery CA; do not disable TLS verification or require public identity/network services |

```mermaid
flowchart TD
    A[Independent media and key custody] --> B[Tested OS and recovery tools]
    B --> C[Isolated network and TLS trust]
    C --> D[Native source and supply services]
    D --> E[Forgejo packages, Zot and Nix closures verified]
    E --> F[k3s, retained CNI and Flux bootstrap]
    F --> G[Seed secret identities and selected GitOps scope]
    G --> H[Restore app state and verify application]
    D --> I[Restore CI with agents and authority stopped]
    I --> J[Enable isolated validation and release only]
    E --> J
    J --> H
```

Source and supply restore can run in parallel after networking and tools are
available. Start CI execution after its source, supply and policy are verified.
Existing applications do not need CI or Forgejo continuously to keep running.

## The sealed checkpoint

Create one manifest outside the failed infrastructure. Each entry records a
logical name, exact source revision or snapshot ID, size, SHA-256, platform,
creation and verification UTC times, storage device/location, encryption and
trust-key references, dependencies, restore procedure, and retention owner.
Keep secret values out of the manifest and Git. Hashes establish integrity
against a trusted manifest; sign it or retain it through independent trusted
custody so an altered archive and altered manifest cannot authenticate each other.

The minimum pack contains:

1. Tested installer, boot instructions and recovery-tool binaries/closures
   (Nix, Git, Restic, age/SOPS, TLS, archive utilities, OCI engine/tools, kubectl
   and the matching k3s/Flux bootstrap tooling). Record CPU architecture and
   virtualization requirements. Importing the toolchain must not require Nix
   evaluation, public package resolution or the missing NAS.
2. Complete NixOS closures for the replacement storage/control hosts and their
   reference closure, pinned flake inputs/source archives, lock files, cache
   signatures and public trust keys. Building from source additionally requires
   every build-time input; importing an OS closure proves artifact recovery only.
3. Homelab, pilot and required upstream/submodule Git bundles; verify refs,
   `git bundle verify` and `git fsck`. Preserve accepted build source and deployed
   configuration identities separately from the latest branch tip.
4. A consistent Forgejo backup including packages/LFS/attachments, runner backup,
   Garage metadata/objects and state-backend checkpoint. Include the exact
   policy source and authority configuration, with sensitive files encrypted.
5. OCI manifests/indexes, configs, layers and required referrers for pilot,
   rollback, CI tools and cluster/bootstrap dependencies. Preserve original
   manifest digests; an engine export or tag alone is not sufficient evidence.
6. The pilot's complete dependency/toolchain supply and inventory hashes, plus
   Cilium chart/installer, Flux manifests and every Helm/OCI chart needed by the
   selected recovery scope. An image mirror does not retain Helm chart bytes.
7. A deliberate cluster choice: a verified etcd snapshot with its matching server
   token and restore procedure, or a documented fresh-cluster reconstruction from
   Git and application state. A fresh cluster does not preserve historical
   Kubernetes objects, identities or etcd state. The minimal pilot may use the
   fresh-cluster route; a claim of exact cluster restoration requires the former.
8. Selected application state, migration version, model/media assets and backup
   metadata. For databases, include the compatible engine, schema/application
   version and point-in-time consistency evidence. Bookshelf is excluded from
   this pilot, not silently counted as recovered.
9. Independently accessible decryption keys, Restic password/access references,
   registry and Forgejo trust/authentication inputs, TLS material or recovery CA,
   DNS/address map and console recovery instructions. Verify custody without
   printing keys. Existing production secrets stay in encrypted offline escrow;
   the shadow environment uses isolated identities wherever supported.

Before sealing, compare all manifest references with actual files and hash every
required object. Retain at least two checkpoint generations on independent media
until the newer generation has passed recovery. Do not depend on production
pruning policies to preserve the chosen recovery point.
Record replacement-host CPU/RAM and a space budget covering the restored data,
unpacked closures/images, temporary staging and measured writable headroom.
Identify the actual independent host and media before gate 0 can pass.

## Isolation contract

Use a disposable VM with its own network namespace and virtual disk. Multiple
VMs may share an isolated virtual switch. Deny public and production routes at
the hypervisor/virtual-switch boundary before boot; Kubernetes NetworkPolicy
alone cannot isolate bootstrap activity. Declare the hosting hypervisor as a
survivor, not an invisible dependency. A VM hosted on a production node cannot
prove loss of all production compute.

- Supply read-only copies of recovery media and explicit writable scratch disks.
  Do not expose production ZFS datasets, NFS exports, Docker sockets or SSH agents.
- Prove production NAS/control-plane addresses, public IPs, IPv6 paths, public
  DNS and alternative host gateways cannot be reached. Retain failed connection
  tests and firewall counters. Permit only documented in-drill endpoints.
- Give any restored canonical hostnames private in-drill addresses; route neither
  original `10.0.30.0/24` nor production pod/service networks from the drill.
  Inventory hardcoded addresses as well as DNS: registry `/etc/hosts` entries,
  CI/SSH helpers and state endpoints need a reviewed drill overlay. Prepare any
  required replacement closures before sealing the pack, retain the overlay and
  its output identities, and keep application source unchanged. Do not solve
  a failed bootstrap by temporarily allowing the original NAS.
- Do not run a second Docker daemon in the production host's network namespace.
  The prior native-image drill disturbed `docker0` despite a separate data root
  and `bridge=none`. A separate socket/data root is insufficient isolation.
- Restore schedulers and automation stopped. Disable copied CI queues, maintenance
  crons, mirroring, Renovate, Discord/HA actions, backup pruning and provider
  operations in the restored environment. Preserve the original archive; make
  drill-specific configuration changes only on copies.
- Reconcile a pilot-only Flux overlay initially. Do not apply the whole production
  root and assume outbound blocking prevents every unwanted local write.
  Every PVC/hostPath must resolve to a restored drill-owned volume.

## Ordered test and acceptance gates

Measure two clocks: total recovery starts with a blank replacement environment
and sealed pack; application recovery starts when verified local source/supply
and the selected cluster prerequisites are ready. Record phase durations,
operator interventions, failed attempts and missing inputs instead of resetting
the clock after a failure.

| Gate | Action | Pass condition and evidence |
| --- | --- | --- |
| 0: checkpoint audit | Select scenario C and independently open keys/media; verify the complete manifest | Every required object exists and hashes match; every key can decrypt its designated test object; all dependencies resolve to declared survivors. Missing inputs stop here |
| 1: clean boot and isolation | Boot replacement VM from the retained installer, import recovery tools and establish isolated DNS/TLS | Empty image/build stores documented; blocked WAN/production/IPv6 probes fail; valid in-drill TLS succeeds; no public downloads or production mounts |
| 2: restore source and supply | Restore Forgejo and its package store, isolated Zot, selected Nix closures and Garage/state if included | SQLite integrity, Git refs/fsck, representative package hashes, full required OCI graph hashes and manifest identities verified; state object bytes/lineages/serials match the checkpoint |
| 3: restore control prerequisites | Install retained k3s/Cilium/Flux inputs; seed escrowed bootstrap keys; restore CI server/policy with executors stopped | Nodes Ready, CNI works, Flux reads restored Forgejo; SOPS decrypts selected manifests; all image/chart reads come from retained sources; neither CI nor Flux can reach production |
| 4: artifact recovery | Import the accepted pilot image and apply only its restored GitOps scope | Flux at the selected source revision, pod imageID matches retained digest, local HTTP/content/assets match the acceptance hashes; this establishes artifact recovery only |
| 5: rebuild recovery | Start isolated sandbox/release agents; clone exact source and build with empty writable caches using restored supply | Actual validation and release succeed under server-owned policy; source/provenance and resulting digest recorded. Missing one required input fails closed before it is restored. Do not require bit-identical output unless separately demonstrated |
| 6: promotion and rollback | Promote the rebuilt image by protected PR on restored Forgejo, reconcile Flux, then exercise rollback | Required exact-head status gates enforce the merge; runtime matches the promoted digest/content; retained previous release can be re-applied and verified; no production publication |
| 7: selected stateful recovery | In a later cohort, restore one app-owned DB/PVC into isolated volumes, run integrity and functional checks | Actual application reads restored data, a reversible write persists across a drill restart, migration/rollback constraints are documented and measured data loss is within its declared target |
| 8: receipt and teardown | Seal logs, measured times, policy/network evidence, recovered identities and limitations | Reviewer can reproduce the result from named assets; export receipts before deleting only positively identified drill resources; production remains unchanged |

For the stateless pilot, target no loss of source/assets accepted into the sealed
checkpoint and application availability within 60 minutes after prerequisites
are ready, as proposed in the lifecycle RFC. Measure total bootstrap duration
separately; no full-platform RTO has been demonstrated or promised. For stateful
cohorts, declare an RPO and phase timeout from the actual backup cadence before
starting. Measure loss against the last consistent recovered transaction or
application checkpoint, not the timer's configured interval.

Each gate records UTC start/end, accepted source and image identities, snapshot
IDs, byte/hash verification, commands and exit status, credentials by reference,
network allow/deny evidence, resulting runtime checks, measured loss and explicit
limitations. Put sensitive logs in mode-0600 evidence storage; publish a sanitized
receipt. A retry records the original failure and the intervention. For example,
native release 1700 needed an operator upload retry and remains failed CI despite
its later successful production acceptance.

## First pilot and implementation queue

Use **Darkbit**, catalog repository `JEFF7712/darkbit-site`, Woodpecker repository
2, `static-site-v1`, namespace `darkbit`, Deployment `website-deploy`.
Read-only preflight on 2026-10-14 observed main at
`d29a34fe81eebd8b344ce4a56d428508704a36de`, one available replica, image
`sha256:9387340adce2259a4918a7ab5c243e64f557d99f51fc27f2c340a4a56d960623`.
The 2026-10-08 checkpoint's cold-proof receipt records source
`06a94923008597dd32dcaa61d18950d8b3f23555`, empty initial image storage,
network-denied assembly/runtime and hashes for HTML, CSS and an actual asset.
It explicitly did not test full Woodpecker or platform recovery. Keep that
receipt as historical evidence; reconcile both source identities/provenance
when selecting the new checkpoint instead of substituting current main for the
source that produced the deployed image.

Darkbit requires no database, GPU or public integration to render, so it exposes
bootstrap problems without entangling state migration or voice hardware.
The pilot must use the actual server-owned release implementation and its tool
images from `config/ci/applications.json` and `scripts/ci/static_release.py`.
An ad-hoc successful container build alone does not satisfy gate 5.

Execute the remaining work serially:

1. **Assemble and seal the pilot pack.** Close missing NAS/recovery-tool closures,
   offline R2 exports, independently held keys, required OCI/Helm/bootstrap inputs
   and Forgejo package coverage. Produce a machine-readable completeness report
   before provisioning anything. A historical builder directory is evidence,
   not a substitute for a portable export.
2. **Boot the isolated recovery host.** Verify installer boot and isolation first.
   Restore native source/supply services, then the minimal fresh-cluster route
   and CI. Run gates 0 through 6 and 8 for Darkbit.
3. **Close the result.** Record measured total/application RTO and failures. A
   partial restore remains partial; repair missing inputs and rerun from a clean
   environment before accepting independent recovery.
4. **Expand by state and hardware requirements.** Add one stateful service with a
   verified backup/key chain, then further applications and GPU services. Decide
   whether to restore etcd or accept Git reconstruction. Keep Bookshelf deferred.
5. **Automate the proven checks.** Add scheduled clean rebuild/restore exercises
   and checkpoint completeness/retention checks after the first successful drill.
   Reuse the measured recipe for application scaffolds; do not add a new portal
   or orchestration service to make the first recovery possible.

## Local checkpoint assembly, 2026-10-14

The Darkbit checkpoint is staged at
`/home/rupan/sovereign-recovery/platform/2026-10-14-darkbit`. Its `manifest.json`
inventories retained files by size and SHA-256; `audit.json` distinguishes byte
integrity from missing recovery requirements. Run `./VERIFY.sh` to repeat the
audit using the retained Python tool closure. Exit 2 means requirements remain
unmet, even when every listed file is intact. The standalone implementation is
`scripts/recovery_pack.py`; it also checks complete OCI descriptor graphs.

The checkpoint retains homelab source at `b847786`, both Darkbit source
identities above, the deployed image, complete bootstrap OCI graphs, Cilium
1.20.1, pinned flake sources, an installer, and exports of the running NAS/runner
and recovery-tool Nix closures. The three system/tool exports were imported
into separate empty relocated stores and their reference paths checked. That
tests portable store import, not independent boot or host activation.

The NAS Restic snapshot `2d3a5c9d` (2026-10-14 17:04:38 UTC) and runner snapshot
`6e7cc56e` (17:00:16 UTC) were exported from R2 into locally age-encrypted tar
archives. Complete decryption, gzip/tar traversal and SQLite integrity checks
passed for `forgejo.db`, NAS `state.sqlite` and `woodpecker.sqlite`. NAS package files and Garage
metadata/data are present. This is archive verification, not restored-service
acceptance. Snapshot source refs differ from the newer retained source bundle;
`receipts/checkpoint-source-map.json` records both. The snapshots are not atomic.

Encrypted escrow includes NAS credentials/trust material, Flux Git/SOPS secrets
and node registry-read configuration. The recovered cluster age identity was
tested against the retained SOPS source. The operator's archive-decryption
identity remains outside the checkpoint. Do not commit escrow or decrypted
payloads to Git. The checkpoint README describes private extraction and the
retained-tool import entry point.

The operator explicitly chose local staging for now. A second independent copy
is deferred. Installer boot, an isolated restore overlay, replacement-host
qualification and full dependency review still require evidence. Captured
running-host profiles retain production addresses, mounts and automation;
never activate them directly in a drill. Check the local audit for the current
CI-cache result and missing requirements before proceeding to gate 1.

No independent platform restore, full etcd restoration or universal application
recovery is claimed. Bookshelf remains deferred.

## Installer and isolation qualification, 2026-10-15 UTC

Evidence is staged separately from the immutable checkpoint at
`/home/rupan/sovereign-recovery/platform/darkbit-host-20261014-002`.
`configuration.json` records the actual VM command and declared survivor,
`hypervisor-network.json` records the enforced boundary, and
`guest-evidence/qualification.json` records the guest checks. The original
checkpoint and its signed readiness report were not modified.

The retained ISO booted through SeaBIOS/ISOLINUX on the surviving laptop using
KVM, two vCPUs, 6 GiB RAM and a new 96 GiB virtual scratch disk. No host block
device, host Nix store, SSH agent or decryption identity was exposed. The only
shared filesystem was the read-only checkpoint. This proves legacy BIOS boot
in this VM, not UEFI, physical replacement hardware or an installed disk OS.
The ISO reached a usable console on kernel `6.18.52`. Its Xen guest agent failed
on KVM because no Xen bus exists, so initial unit health was **degraded**.

`scripts/recovery_host.py` starts QEMU paused inside a new user/network
namespace, refusing the original namespace, external interfaces or usable
routes. The kernel's IPv6 reject-only loopback entries are allowed. Host-side
NAS, control-plane, public and IPv6 connection attempts failed before QEMU
started. The guest uses restricted user networking on `192.0.2.0/24`, with IPv6
forwarding disabled and no host forwards. Control uses filesystem Unix sockets.
Isolation is structural: the outer namespace has no external interface or
route, rather than relying on guest firewall drop counters. Guest OUTPUT was
ACCEPT, and explicit IPv4/IPv6 default routes were added for the negative tests.
NAS, cluster, pod/service, WAN, synthetic gateway and public DNS probes failed.

The optical image legitimately already contains some matching tool paths.
To exclude their reuse, the export was imported into a separate, initially
empty store on the scratch disk. Chroot execution failed with ENOENT before
import. All 469 reference paths then passed validity and content verification.
Python, Git, age, SOPS, Nix and Podman version commands ran inside that chroot.
Its runtime needed a newly created guest `/dev/null` and a temporary guest
`proc` mount, both recorded interventions. No host store was accessible from
the chroot. This does not establish a configured Nix build daemon or working
container executor. SOPS' version command attempted its optional upstream
update check, failed under isolation and still returned successfully.

The guest also served one actual qualification DNS/HTTPS endpoint at
`qualification.recovery.test` / `192.0.2.15`. A fresh drill-only CA authenticated
HTTPS; unknown CA and wrong-hostname probes failed. Unknown external DNS names
were refused. OpenSSL came from the retained installer's store. This endpoint
is an isolation check, not a restored Darkbit application or production TLS.

### Repeat the qualification

Run the launcher from a checkout containing these scripts. The surviving
hypervisor needs Linux user/network namespaces, KVM, Python, SSH signature
verification and the already imported retained QEMU closure. Use an independently
trusted signer file, not a trust key taken solely from the checkpoint.

```fish
set checkpoint /home/rupan/sovereign-recovery/platform/2026-10-14-darkbit
set drill /home/rupan/sovereign-recovery/platform/darkbit-host-(date -u +%Y%m%dT%H%M%SZ)
python -m scripts.recovery_host prepare $drill --checkpoint $checkpoint --trusted-signers /home/rupan/.local/state/homelab-recovery/allowed-signers
python -m scripts.recovery_host start $drill
python -m scripts.recovery_host console $drill --resume
```

At the serial ISOLINUX menu, press Tab and append
`console=ttyS0,115200n8 systemd.unit=multi-user.target plymouth.enable=0` before
booting. Log in through the installer console and use its passwordless sudo.
Mount the `checkpoint` 9p tag read-only at `/recovery-media`. Verify the signer
fingerprint against independent custody, then verify the manifest signature
and tool archive hash before importing anything.

Inside this VM only, inspect the block devices and verify the blank virtual
disk matches the launch record before formatting and mounting it at `/scratch`.
Create an empty `/scratch/retained-root`; prove a retained tool cannot execute
there, then import the tool NAR using
`nix-store --store 'local?root=/scratch/retained-root' --import` and record the
pipeline exit status in `/scratch/import.exit`. Transfer the reviewed
`scripts/recovery_guest.py` into the guest, verify its source hash, and run it
with the retained installer's interpreter (present in its store but not on PATH):

```sh
/nix/store/d64q19q1xjdwfhqx6czvrjgrhq0n3lcc-python3-3.14.7/bin/python3 /scratch/recovery_guest.py --output /scratch/qualification.json
```

It checks the cold store, read-only
media, negative routes and local DNS/TLS without decrypting platform secrets.
The probe removes its temporary routes, proc mount, services and CA files.

Export the receipt, selected logs and exact probe source before teardown.
Sync and unmount the scratch disk, disconnect the console with Ctrl-], then
use `python -m scripts.recovery_host stop $drill`. Retain the disk and failed
attempts until their evidence has been reviewed.

This qualification does not authorize starting captured production profiles.
The next prerequisite is a reviewed, retained pilot-only service/cluster/CI
restore overlay and dependency closure. The second copy remains deferred.
Forgejo, Zot, Woodpecker, Kubernetes, Darkbit release/promotion/rollback and
full-platform RTO remain untested in the recovered environment.

## Woodpecker database files

homelab-04's hourly snapshot holds `woodpecker.sqlite` and, when present,
`woodpecker.sqlite-journal` or `woodpecker.sqlite-wal`, taken at one instant.
Restore them together into `/persist/woodpecker/server-data` with
`woodpecker-server` stopped, and remove any older `-journal`, `-wal` or `-shm`
file there first. Without its journal the database can be inconsistent.

## Weekly platform restore drill

`platform-restore-drill.service` on nas-01 runs from a timer every two
hours (and 15 minutes after boot or a deploy that changes its code), but
drills only when something is due: a dataset that failed, is pending, last
passed more than six days ago, or was checked by different drill code. It
always exits 0, because a failed unit fails every nas-01 activation; failures
surface only through the metrics and alerts below. It proves that both hosts' `sovereign-platform`
snapshots restore, along with the CouchDB data described below. For nas-01 and homelab-04 it requires a snapshot from the
last two days, restores a bounded sample (every `*.sqlite` and `*.db`, the
Vaultwarden `applications/vaultwarden/db.sqlite3`, plus `homelab.git`) into
scratch space under `/persist/platform-backup`, runs
`PRAGMA integrity_check` and `git fsck --full`, and deletes the scratch copy.
fsck runs with `core.commitGraph=false`. The commit-graph is a regenerable
cache, and after Forgejo prunes unreachable commits it keeps listing them,
which `fsck --full` reports as unreadable even though every reachable object
is present (seen on 2026-11-09). A truly missing object still fails the drill.

The nas-01 snapshot also carries the Obsidian CouchDB data
(`homelab.platformBackup.couchdbDataPath`, copied from the same ZFS snapshot
without compaction files or deleted databases). The drill restores it and
opens it with a throwaway nixpkgs CouchDB bound to 127.0.0.1 on a random
port, with no Erlang distribution, which matches the live `nonode@nohost`
shard placement. Every user database must report documents and return one.
The result is its own dataset, `couchdb-obsidian`. Until a backup has carried
CouchDB, the drill records `pending` and publishes nothing for it. Once it has
passed, a missing copy is a failure. To check a CouchDB upgrade, open the
restored copy with the candidate version the same way before rolling out.

Results persist in `/var/lib/platform-backup/drill.json` (a failure keeps the
last pass time) and reach Prometheus through node exporter's textfile
directory as `homelab_restore_drill_last_success_timestamp_seconds`,
`homelab_restore_drill_last_result` and `homelab_restore_drill_result_info`,
whose `result` label carries the failure reason, so agents without host
access read it from Prometheus. Metrics are the only failure signal: the
unit always exits 0. A failed unit fails every nas-01 activation, and on
2026-11-10 a failing drill blocked a fleet deploy and its rollback. A failed
dataset therefore retries on the next two-hourly run. `RestoreDrillFailed`,
`RestoreDrillStale` (no pass in eight days) and `RestoreDrillMissing` page
through ntfy. Run it now with
`HOMELAB_AUTHORIZED=1 ssh nas-01 systemctl start platform-restore-drill`.

## Forgejo storage rollback

The first start on the mirror exchanges the original directory and a relative
link while Forgejo is stopped. A service rollback to the immediately preceding
generation follows that link and continues writing to the mirror. Keep both
datasets mounted. The directory `/tank/forgejo/repositories.pre-nvme` is
frozen at cutover and cannot account for later pushes.

To return writes to the HDD, first disable automatic restarts and stop Forgejo
through an operator maintenance session. Confirm there are no Git writers.
As forgejo, copy the authoritative mirror into a fresh directory on the HDD
and check the entire result before exchanging the link.

```bash
set -euo pipefail
cd /tank/forgejo
src=/tank/forgejo-nvme/seed/repositories
test -L repositories && test repositories -ef "$src" || exit 1
test -s "$src/jeff7712/homelab.git/HEAD"
dst=$(mktemp -d ./recovered.XXXXXXXX)
rsync -aHAXc --numeric-ids "$src/" "$dst/"
changes=$(rsync -aHAXnci --numeric-ids --delete "$src/" "$dst/")
test -z "$changes"
sync -f "$dst"
mv --exchange --no-copy -T "$dst" repositories
sync -f .
```

Activate the preceding HDD-root generation with the mirror still mounted.
Verify authenticated clone and compare refs against the stopped mirror.
Keep the original frozen copy, exchanged link and mirror until backup and
restore verification. Reconcile the desired configuration and restore drill
before deploying another generation. If the mirror is lost, restore the
matching database and repositories from a single platform backup instead.
