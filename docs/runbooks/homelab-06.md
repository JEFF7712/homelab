# homelab-06 (future rack host, currently remote)

Installed 2027-01-01 at the same house as `home-pc-01`; it moves to the Madison
rack later. Until then it is a NetBird peer only (`100.94.106.225`,
`homelab-06.netbird.cloud`), not an inventory host and not a k3s node.

ASRock B660M Pro RS, i7-12700 (UHD 770), 32 GB DDR4, 500 GB Samsung 980 PRO,
onboard I219-V, no Wi-Fi card.

## Access and deploy

As for [home-pc-01](home-pc-01.md#access): `flake/modules/remote-host-access.nix`
admits operator keys directly, and CI and the agent VMs through the
`homelab-06-ssh` relay, `10.0.30.10:2204`. NetBird policies
`homelab-to-homelab-06` and `homelab-admins-to-homelab-06-ssh` (dashboard state)
admit TCP 22.

```sh
ssh rupan@100.94.106.225                # operator, from a NetBird device
ssh -p 2204 agent-observer@10.0.30.10   # read-only, from an agent VM
```

`just ship` routes `flake/hosts/homelab-06/` to `deploy-homelab-06`, which
builds on the host through the relay. It is not in `deploy-fleet`, but its route
follows the fleet's so that a relay change is live first. The host key
is pinned in `config/ci/remote-hosts.known_hosts`.

## Agent VM

The host runs Rupan's third agent VM, `vm3`
([agent workspaces](agent-workspaces.md#rupans-third-nixos-guest)). It uses up to
23 GiB RAM and 12 of the 20 threads.

## Disk

The fleet's single-disk layout (`flake/modules/disko-single-disk.nix`): `/` is a
tmpfs, state lives in `/persist`. The NetBird identity and SSH host key persist
there, so the key can become the host's SOPS recipient without a reinstall.

## BIOS to-do

Needs a monitor and keyboard, so do it at the move or the next time someone is
at the PC:

- [ ] Enable XMP: the RAM is rated for 3200 MT/s and runs at 2667. Check with
  `sudo dmidecode -t memory`.
- [x] Restore on AC power loss (set 2027-01-01).

## Moving to Madison

Do the [BIOS to-do](#bios-to-do) while a monitor is attached.

1. Add the host to `inventory/` with a LAN address and remove it from
   `remoteHosts` in `flake/flake.nix`.
2. Replace `remote-host-access.nix` and the base settings in its `default.nix`
   with `common-base.nix`, plus `k3s-server.nix` if it joins the cluster.
3. Remove the `homelab-06-ssh` relay, its egress port, `deploy-homelab-06`, its ship route, the
   pinned relay host key and the two NetBird policies.
