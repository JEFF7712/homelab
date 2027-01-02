# Agent workspace operations

The versioned inventory is `config/agent-workspaces/workspaces.json`. An enabled entry must contain real enrollment identities, keys, collision-checked addresses, pinned image metadata, and paths below its workspace-specific storage and credential roots. Host limits are hard manifest validation limits, not evidence that the host can safely sustain them.

Run `just workspace-validate` before rendering or inspecting anything. `just workspace-plan` is offline and deterministic. `just workspace-status <id>` reads libvirt and disk/receipt state without changing it.

Provisioning is an authorized host operation:

```sh
just workspace-provision <id> --authorized
```

It must run as root on the manifest-selected host. It verifies storage ancestry, ownership and modes, refuses unknown domains/disks/receipts, checks that nftables and the dedicated bridge are active, downloads the pinned guest image with SHA-256 verification, creates separate system/data disks and a cloud-init seed, then defines and starts the domain. A crash that leaves assets without a receipt fails closed and requires inspection. It never adopts an unknown domain or disk.

Deprovisioning requires the same explicit flag:

```sh
just workspace-deprovision <id> --authorized
```

It accepts only a domain whose UUID, manifest hash, receipt, and disks agree. It destroys and undefines the domain but preserves both disks, seed material, domain XML, and receipt. Re-provisioning a matching deprovisioned workspace reuses those verified assets.

`flake/modules/agent-workspace-network.nix` derives one host-owned bridge and one interface-bound nftables policy per enabled workspace. The host must use systemd-networkd. Libvirt requires nftables and networkd. Guest IPv6, spoofed IPv4, other workspace segments, host input, private/special destinations, and unsolicited ingress are denied. Explicit HA capability API, DNS, NTP, public Internet egress, and declared SSH/HTTPS ingress sources are allowed. `services.agent-workspace-network.tcpEgress` adds typed, host-owned destination IPv4/TCP grants for named local workspaces before the private-network deny rule; a grant to one of the hypervisor's own addresses is also admitted on host input. Rupan's personal development VM is a full development environment: NAS Forgejo Git (2222) and API (3000), the signed cache (8080), Woodpecker (8000) and the approvals service (8020) on `homelab-04`, OPNsense HTTPS (443, at the address from `inventory/dns.nix`), the Kubernetes API (6443, via `kubernetes_api`), and SSH (22) to every fleet host as the read-only `agent-observer` account, which `just doctor --live` checks. The guest resolves `git.internal`, `ci.internal`, and `OPNsense.internal` from its own host entries in `nixos-config`, since its DNS is public. Sam's grants are unchanged. Filtering occurs before Internet masquerade. Rupan's guest additionally admits UDP 60000-61000 from the declared ingress sources (`udpIngressPorts.rupan` in `flake/hosts/homelab-04/default.nix`) for Mosh data-plane traffic from the laptop; see `docs/runbooks/remote-agent-sessions.md`. Stopping nftables first lowers each workspace tap interface, then destroys a running domain before removing policy.

The host modules are enabled on `homelab-04`. On top of its usual 1 CPU and 2 GiB system reservation, Kubernetes reserves the workspace slice's CPU and memory limits (2 CPUs and 14 GiB), so the guests never compete with pod requests. The workspace slice limits all workspace VMs together to 200 percent CPU, uses a 13 GiB memory pressure threshold, and has a 14 GiB hard memory limit. The limit covers Rupan's 10 GiB guest, Sam's 2 GiB guest, and QEMU overhead. The versioned enrollment inventory remains empty; the existing guests have separately maintained libvirt registrations and network-only recovery definitions.

For the `agent-rupan` and `agent-sam` guests, `flake/hosts/homelab-04/default.nix` contains only their existing network settings under `recoveryManifest`. This input creates host bridges and filtering rules but does not provision guests, add enrollment records, or grant HA access. Sam's guest uses 2 GiB RAM, with its authoritative saved XML at `/persist/agent-workspaces/sam/control/domain.xml`; the persistent libvirt definition has the same allocation. Its disks under `/persist/agent-workspaces/sam/` are preserved. Rupan's NixOS guest is described below. Keep this input limited to those existing networks and remove it only after an independently accepted replacement or decommissioning; the backup restore and HA capability gates remain open.

## Rupan's NixOS guest

Rupan's replacement guest is built by `nixosConfigurations.vm` in the
`JEFF7712/nixos-config` repository, sharing the laptop's lock and headless CLI
package definitions. Its source is `hosts/vm/configuration.nix` and
`home/rupan/vm.nix` there. Its hypervisor definition is
[`config/agent-workspaces/rupan-nixos.xml`](../../config/agent-workspaces/rupan-nixos.xml).
This guest is outside the Ubuntu cloud-image provisioning lifecycle. Do not
add a guessed enrollment record or run `workspace-provision` against its disks.

The domain keeps UUID `a73b5b41-f1b1-5719-a045-94a0fd2cce92`, 6 vCPUs, 10 GiB RAM,
a 600 percent whole-domain CPU limit, and the existing bridge, tap, MAC and
address. Its single 256 GiB disk is
`/persist/agent-workspaces/rupan/disks/nixos.qcow2`. SSH remains
`developer@172.31.10.2` through `homelab-04`. The guest has no shared laptop
filesystem, and its image carries no provider or infrastructure credentials.

Since 2026-10-26, by Rupan's explicit choice, the running guest is a full
operator workstation equivalent to the laptop. Its home directory holds the
`homelab-agent` tea login and Git push key, a Woodpecker token, the
cluster-admin kubeconfig, and the SOPS age key. Since 2026-11-16 its own SSH
key (`developer@agent-rupan`) is no longer authorized for `rupan`; on every
fleet host it logs in only as the unprivileged `agent-observer` account
defined in `flake/modules/common-base.nix`. That account has no sudo rule, is
not in `wheel`, and belongs only to its own group and `systemd-journal`, so
agents can read journals, unit states, disk usage and world-readable files but
cannot change a host. Host changes go through CI operations or the operator.
The key carries `restrict,pty,from=` with the source each host observed:
`172.31.10.2` on homelab-04 and homelab-04's masqueraded `10.0.30.14` on every
other host. The latter means any process on homelab-04 holding the private key
could also use it; the key itself stays only in the guest. Operator
workstation sessions on `laptop-nixos` use a separate `agent-observer` key
bounded to management, clients and NetBird subnets so `just doctor --live` and
interactive agents read host state without falling back to `wheel`. To revoke guest
access, remove the observer key, delete the credential files from the guest,
and narrow `tcpEgress.rupan` in `flake/hosts/homelab-04/default.nix`.

```sh
ssh agent-observer@10.0.30.11 'systemctl --failed; journalctl -u k3s -n 50'
```

The libvirt definition the host actually starts is
`/persist/agent-workspaces/rupan/control/domain.xml`;
`agent-workspace-domains.service` defines it only when the domain is missing.
After changing `rupan-nixos.xml`, back up and replace that file, shut down only
`agent-rupan`, `virsh define` it, and start it again. Memory changes
need this cold restart, which ends the guest's tmux sessions.

CPU changes need no manual edit: `agent-rupan-cpu.service` on homelab-04 reads
the vCPU count and quota from `rupan-nixos.xml` and writes them to the
persistent definition and the control file. The quota applies to the running
guest at deployment; a new vCPU count waits for the next cold start
(`virsh shutdown agent-rupan`, wait for "shut off", `virsh start agent-rupan`,
or a host reboot). A reboot from inside the guest does not apply it. Keep
`aggregateCpuPercent` in `flake/hosts/homelab-04/default.nix` at or above the
sum of the guests' quotas. Steal time in the guest (`vmstat`, `st`) means the
quota is the limit.

Installation is a Rupan-only authorized replacement:

1. Build `.#nixosConfigurations.vm.config.system.build.qcow2` in
   `nixos-config`; validate the compact 8 GiB image and copy `nixos.qcow2` to the
   disk path above, owned by `qemu-libvirtd:agent-workspace-storage` with mode
   `0660`. Expand only that installed copy with `qemu-img resize` to `256G`
   before boot. NixOS grows the root partition and filesystem on first boot.
   Refuse an occupied destination unless its destruction is explicitly authorized.
2. Record Sam's inactive XML, domain UUID, and QEMU PID. Retain Rupan's prior inactive
   XML until replacement boot acceptance.
3. Shut down only `agent-rupan`, verify its UUID, then define only the
   Rupan-specific XML with `virsh define`. Start that domain and enable its
   libvirt autostart. Do not reload the shared firewall or restart libvirt.
4. Verify the new SSH host key through the host's QEMU guest agent before
   replacing the old known-hosts entry. Verify NixOS, provider CLI versions,
   guest-agent connectivity, public egress, and tmux progress across disconnect.
   Reboot this guest alone and verify disk boot and SSH return.
5. Compare the other VMs with their recorded state. Retire Rupan's old Ubuntu
   disks and cloud-init control files only after inspecting their exact paths
   and accepting the new guest. Never remove the workspace storage root or
   another owner's directory.

Running agent processes survive laptop disconnects while the guest stays on.
They do not survive a VM reboot; conversation files survive and can be resumed.

## Rupan's second NixOS guest

`agent-rupan2` on homelab-05 is the same guest (`nixosConfigurations.vm2` in
`nixos-config`) at `172.31.10.10`, with 4 vCPUs, 8 GiB RAM and a 256 GiB disk.
By Rupan's explicit choice (2027-01-01) it holds the same credentials as
`agent-rupan` and the same egress grants
(`flake/modules/operator-workspace-egress.nix`). Its own SSH key
(`observerKey2`) logs in as `agent-observer` only. Claude and Codex logins are
separate per guest. To revoke it, follow the steps above with its key, grants
and credential files.

The domain is [`config/agent-workspaces/rupan2-nixos.xml`](../../config/agent-workspaces/rupan2-nixos.xml),
installed as `/etc/agent-workspaces/rupan2.xml`.
`/persist/agent-workspaces/rupan2/control/domain.xml` is a symlink to it, so a
changed definition applies when homelab-05 reboots, or after
`virsh define` and a cold restart. Until the disk and that symlink exist,
`agent-workspace-domains.service` skips the guest. Install them once, as root,
from an image built with
`nix build .#nixosConfigurations.vm2.config.system.build.qcow2`:

```sh
d=/persist/agent-workspaces/rupan2
test ! -e $d/disks/nixos.qcow2   # never overwrite an existing disk
install -d -o root -g agent-workspace-storage -m 0710 $d $d/disks $d/control
install -o qemu-libvirtd -g agent-workspace-storage -m 0660 nixos.qcow2 $d/disks/nixos.qcow2
qemu-img resize $d/disks/nixos.qcow2 256G
ln -s /etc/agent-workspaces/rupan2.xml $d/control/domain.xml
systemctl restart agent-workspace-domains.service
```

The two guests may open SSH to each other (`sshPeers` in each host's
`services.agent-workspace-network`): TCP 22 only, from the other guest's own
address, over a host route to the other hypervisor. Each guest accepts the
other's key for `developer` (`hosts/vm*/configuration.nix` in `nixos-config`),
so control of one guest is control of both. To separate them, remove both
`sshPeers` grants, their routes and the two keys.

The nightly workspace backup covers this disk (see Backup and restore).

homelab-05 reserves 9.5 GiB for the guest and 6 GiB for typical CI. The CI
slice may still burst to 10 GiB.

## Rupan's third NixOS guest

`agent-rupan3` on homelab-06 (`nixosConfigurations.vm3` in `nixos-config`, domain
[`rupan3-nixos.xml`](../../config/agent-workspaces/rupan3-nixos.xml)) has 12 vCPUs,
20 GiB RAM and a 256 GiB disk at `172.31.10.14`. It holds the same credentials as
the other two, also by Rupan's explicit choice (2027-01-02); its own SSH key
(`observerKey3`) logs in as `agent-observer` only. Install and change it as
described for the second guest, with `rupan3` in the paths.

homelab-06 is not on the LAN, so the guest's homelab access differs:

- The guest is its own NetBird peer, `vm3` (`100.94.219.189`), with its key in
  `/var/lib/netbird`. The hypervisor gives it public internet only and has no
  homelab access itself.
- NetBird policies (dashboard state) replace the hypervisor's egress grants:
  `vm3-to-homelab-ssh` (22 on the fleet), `vm3-to-routing-peer` (22 and relays
  2201, 2204 on adguard-netbird-01), `vm3-to-nas`
  (22, 2222, 3000, 8090), `vm3-to-ci` (8000, 8020 on homelab-04),
  `vm3-to-kubernetes-api`, `vm3-to-workspace` and `vm3-to-workspace-2`
  (22 on the other guests).
- `rupan-to-vm3` and `rupan-to-vm3-udp` admit the laptop on 22, 443 and mosh.
  The other guests use the `vm3-ssh` relay, `10.0.30.10:2205`, which
  `homelab-to-vm3` admits.
- It cannot reach OPNsense or Sam's PC; use another guest for those.

None of this depends on where homelab-06 is. To revoke the guest, delete the
`vm3` peer and its policies in NetBird, then its observer key and credential files.
Like the second guest, its disk is not in the nightly workspace backup.

## Rupan's disk expansion

On homelab-04, `agent-rupan-disk.service` uses libvirt to grow the running
96 GiB disk to 256 GiB after checking the domain and disk identity. Reverting
the service leaves the expanded disk intact. In the guest, verify the new
capacity with `lsblk`, then run `sudo growpart /dev/vda 1` (from cloud-utils)
if the partition is still smaller and `sudo resize2fs /dev/vda1` to grow
ext4 online. Verify with `df -h /`. If interrupted, resume from the first
incomplete step. Never shrink the image to roll back.

## Sam's disk expansion

`agent-sam-disk.service` grows Sam's running system disk (`vda`) from 32 GiB to
128 GiB the same way. Sam then runs `sudo growpart /dev/vda 1` and
`sudo resize2fs /dev/vda1` in the guest, after confirming the root partition
with `lsblk`. The 64 GiB data disk (`vdb`) was still unused on 2027-01-01.

## Disk discard

Workspace disks are qcow2 files on homelab-04's shared `/persist`. Without
discard, blocks a guest frees are never returned, so each image grows towards
its virtual size (2026-11-16: Rupan 84.9 of 96 GiB, Sam about 17 GiB).
`rupan-nixos.xml` and `render_domain` give every qcow2 disk
`discard="unmap" detect_zeroes="unmap"` on the virtio-blk bus, which passes
guest TRIM through to QEMU. Both guests already run a weekly `fstrim.timer`
(NixOS and Ubuntu enable it by default; cloud-init for newly provisioned
guests also enables it explicitly), but QEMU ignores their TRIM until the
domain is started with the new driver attributes.

No deployment applies this to an existing guest: the host's
`agent-workspace-domains.service` defines a domain from its saved XML only
when the domain is missing, and nothing copies `rupan-nixos.xml` to the host.
The operator applies it per guest at a convenient time, which cold-restarts
that guest and ends its sessions (for Rupan, every agent and the operator's
session). Do it from the LAN or the laptop, not from inside the guest being
restarted. As root on homelab-04, for `rupan` (domain `agent-rupan`) or
`sam` (`agent-sam`):

```sh
id=rupan; dom=agent-$id; ctl=/persist/agent-workspaces/$id/control
cp -p $ctl/domain.xml $ctl/domain.xml.before-discard-$(date +%Y%m%d)
virsh dumpxml --inactive $dom > $ctl/inactive-before-discard.xml
# Add discard="unmap" detect_zeroes="unmap" to every qcow2 <driver> (Rupan:
# copy config/agent-workspaces/rupan-nixos.xml, keeping any newer memory size;
# Sam: both vda and vdb, the raw seed cdrom stays unchanged).
sed -i 's|type="qcow2" cache="none" io="native" \?/>|type="qcow2" cache="none" io="native" discard="unmap" detect_zeroes="unmap"/>|' $ctl/domain.xml
grep -c 'discard="unmap"' $ctl/domain.xml   # 1 for rupan, 2 for sam
virsh define $ctl/domain.xml                # persistent definition only
virsh shutdown $dom                         # wait for "shut off"
virsh domstate $dom
virsh start $dom
virsh dumpxml $dom | grep discard           # active definition has it
```

Then, inside the guest, once: `sudo fstrim -av`. It reports the trimmed
amount per filesystem. Confirm on the host with `qemu-img info -U <disk>`
(`disk size` drops) and in Prometheus after the next two-hourly walk:

```promql
homelab_path_disk_usage_bytes{job="homelab-04-node",path=~"/persist/agent-workspaces(/.*)?"}
```

If the guest does not boot, restore the saved `domain.xml.before-discard-*`,
`virsh define` it and start the domain again.

## Backup and restore

`agent-workspace-backup` (`flake/modules/agent-workspace-backup.nix`) backs up
`/persist/agent-workspaces` daily from a btrfs snapshot, while the guests run:
homelab-04 at 07:10 and homelab-05 (`rupan2`) at 08:10. A restored guest starts as after a power loss. The encrypted
repository is `/tank/backups/restic/agent-workspaces` on nas-01;
`adguard-netbird-01` copies it off-host nightly. It keeps 7 daily, 4 weekly and
3 monthly snapshots, and prunes and checks on Sundays. A failure never fails the
unit; `AgentWorkspaceBackupStale` fires after two days without a success.

The password is in `secrets/shared/agent-workspace-backup.sops.yaml`, which the
operator keys can also decrypt, so losing a host does not lose the backup.
To restore one guest as root on homelab-04:

```sh
virsh shutdown agent-rupan          # wait for "shut off"
set -a; . /run/secrets/agent-workspace-backup.env; set +a
export RESTIC_REST_USERNAME=agent-workspaces
export RESTIC_REPOSITORY=rest:https://restic.rupan.dev/agent-workspaces/
restic snapshots                    # on homelab-05 use agent-rupan2, rupan2 and --host homelab-05
restic restore --host homelab-04 \
  latest:/persist/agent-workspace-backup/frozen/agent-workspaces/rupan \
  --target /persist/agent-workspaces/rupan.restored
# Move the old directory aside, put the restored one in its place, then:
virsh start agent-rupan
```

## Access and acceptance

Each recovery guest is narrowly routed: `adguard-netbird-01` has host routes to `172.31.10.2/32` and `172.31.10.6/32` via `homelab-04` and to `172.31.10.10/32` via `homelab-05`, and each host permits that router as an ingress source. NetBird grants each workspace only to its owner on TCP 22 and 443: Rupan's single `laptop-nixos` peer, and Sam's `Sam` source group whose membership is declared by peer ID in `config/netbird/agent-workspaces.json` and verified by the reconciler. The account configuration is reconciled from `config/netbird/agent-workspaces.json`.

For LAN access, use the host as an SSH jump:

```sh
ssh -J rupan@10.0.30.14 developer@172.31.10.2
```

Use the workspace owner's existing SSH key for each guest. A different owner's key must remain rejected. NetBird access uses per-peer resource policies; do not grant the VM subnet to a broad peer group.

Reconcile the NetBird resource and peer policies with `just netbird-agent-workspaces` to preview or `just netbird-agent-workspaces --apply` to apply. The command reads `/run/user/<uid>/netbird-api-token`; keep that file mode `0600` and never pass the token as an argument.

Live acceptance is recorded in [the acceptance record](../agent-tasks/agent-workspace-live-acceptance.md). The single-guest run proves boot, whole-domain CPU limiting, guest memory enforcement, public and container egress, selected deny rules, active and persistent XML verification, and bounded fail-closed firewall shutdown behavior. The hardened two-guest run proves bidirectional cross-workspace denial and sustained CPU, disk, and network pressure while etcd, PostgreSQL, and Home Assistant remained healthy. Both runs exercised deployed revision `914629e8ffd1df8516c9661c6f12476fcb288e53`. The remaining identity, browser, credential, restore, and HA capability gates still block enrollment.

Before enrollment, complete and record these checks against one deployed revision:

1. Accepted 2026-09-14: two disposable guests passed bidirectional denial and simultaneous CPU, disk, and network pressure while etcd, PostgreSQL, and Home Assistant remained healthy. Retain the raw evidence linked from the acceptance record.
2. Enroll the actual pilot identities only after their collision-checked addresses and credentials are available. Prove LAN SSH and HTTPS with NetBird stopped, remote access from an external network through NetBird, and cross-user login denial.
3. Prove authenticated browser access, each user's own agent provider credentials, session continuity after disconnect and reboot, and restore of a quiesced encrypted backup into an isolated VM with networking disabled.
4. Deploy and accept the HA capability API and trusted deployment worker before granting a guest automation deployment access. Guests must never receive the HA administrator credential, shared repository writer credential, infrastructure kubeconfig, or privileged runner access. Rupan's personal VM is the explicitly authorized exception described under Rupan's NixOS guest. It does not enroll other guests or extend those credentials to them.

Retain separate evidence for spoofing, tagged frames, IPv6, DNS rebinding, alternate private paths, firewall reload/reboot behavior, host-service denial, and measured throughput. Libvirt I/O weight is relative priority, not a throughput cap.

Bedroom isolation is a separate milestone. Do not claim it from workspace isolation, HA entity visibility, or dashboard permissions. It remains unverified until the private control boundary and physical device denial tests pass.

For the two-guest gate, create a temporary validated manifest containing exactly two enabled IDs prefixed with `acceptance-`. Provision both guests and wait for cloud-init, then run:

```sh
python -m scripts.agent_workspaces \
  --manifest /run/agent-workspace-acceptance/manifest.json \
  acceptance-two-guest \
  --authorized \
  --ssh-key /run/agent-workspace-acceptance/id_ed25519 \
  --network-url "$PRESSURE_URL" \
  --duration 60 \
  --evidence /run/agent-workspace-acceptance/evidence.json
```

The HTTPS target must be operator controlled. Acceptance requires at least 90 percent of the requested duration, 1 GiB written and 64 MiB received by each guest, aggregate CPU time of at least 1.5 CPU-seconds per wall second, a verified SSH listener on each peer, and an increased host firewall drop counter in both directions. The runner samples the workspace slice and service health throughout the load. It lowers both taps, destroys both domains, and attempts verified deprovisioning independently of health and evidence-write failures. Inspect and remove the preserved disposable disks only after the evidence and domain state agree.

Emergency isolation stops the workspace domain before removing or changing its deny policy. Preserve its disks and receipt. Never disable the firewall while a guest interface remains active.
