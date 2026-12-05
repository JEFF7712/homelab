# Planned lab shutdown and startup

Run from an operator laptop on the LAN. Save this runbook locally before taking
down the rack. Execution uses the current Kubernetes admin context and the
operator's existing `rupan` SSH key, verified host keys for the inventory IPs,
and existing sudo access. Have local console access to OPNsense and the machines
being powered off. Schedule the outage clear of fleet deployments, CI jobs,
backups, and restores. Confirm current backups and save or shut down any guest
whose host will power off before starting.

```sh
just lab-shutdown --plan                 # full lab, no network access
just lab-shutdown --plan --rack-only     # preserve power on homelab-04 and homelab-05
just lab-shutdown --execute --rack-only  # drain Kubernetes, then power off rack Linux hosts
just lab-shutdown --execute              # drain Kubernetes, then power off all seven Linux hosts
```

With no arguments the command prints the full plan. Rack-only preserves power
on `homelab-04` and `homelab-05` and leaves their host services and guests
running. Both modes cordon and drain all five nodes before shutting anything
down. Expect the Kubernetes apps, NAS storage, internal DNS, remote access, and
network connectivity to go offline during rack maintenance. Guests on the two
surviving hosts can also lose access to those dependencies.

The command checks the live cluster identity, SSH host identity and sudo
permissions, and backup unit activity on the NAS and DNS appliance before
changing anything. The drain uses each pod's termination grace period, allows
disruption of workloads protected by PodDisruptionBudgets during the planned
outage, discards pod-local `emptyDir` files, and leaves DaemonSets in place.
SSH acknowledges each Linux shutdown request. Confirm that the compute hosts
are physically off before storage goes down, then confirm the NAS and DNS
appliance are off. Use **Halt system** on the OPNsense console and wait for it
to power off before unplugging it or powering down switches and access points.

## Startup

1. Power up the switches, OPNsense, and access points as needed. Confirm you
   can reach the infrastructure LAN.
2. Power up `adguard-netbird-01` and `nas-01`. Wait for DNS, NAS exports, and
   the local container registry before starting k3s.
3. Start `homelab-01`, `homelab-02`, and `homelab-03` to restore the API
   and etcd quorum. Start `homelab-04` and `homelab-05` if they were powered
   off. Wait for all five nodes to show `Ready` in `kubectl get nodes`.
4. Run the `kubectl uncordon ...` command printed during shutdown. It lists
   the nodes that were schedulable before the shutdown.
5. Run `just status cluster` and check critical apps. If a pod on a surviving
   node is stuck mounting an old NFS subPath, follow the
   [NFS recovery guidance](nixos-host-deployment.md#kernel-reboots).

## Interrupted shutdown

If a preflight or drain fails, keep the NAS and network up and inspect the
reported command. If you abort after cordoning, use the printed uncordon
command to restore the original scheduling state once all nodes are Ready.

If any poweroff command fails, check the host's power state at its console.
SSH can disconnect during a successful shutdown. Once a host is already off,
the initial SSH preflight will block a rerun. Use the console to finish the
remaining steps in the plan after verifying the drains succeeded and the
preceding hosts are off, or restore power in the startup order and restart
the procedure.
