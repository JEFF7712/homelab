# Homelab operations

The one homelab MCP connector: `https://homelab-mcp.rupan.dev/ops/mcp` in
Claude with blank OAuth client settings. In ChatGPT, follow the steps in
[forgejo-mcp](forgejo-mcp.md) with this URL. It serves both the diagnostic and the
operations tools. Reads go to the [read server](homelab-mcp.md) over its
internal Service, forwarding the Access assertion for independent
verification. The two deployments stay separate so the write identity never
holds the broad read grants: service accounts, network policies and mounted
keys differ.
Clients must preview first, name the target and reason and get Rupan's
explicit approval before **every** call with dry_run=false. Approval is a
client rule. An authenticated owner client can send a write directly.

`app/targets.json` is the one allowlist. `python -m scripts.homelab_ops_access`
renders the matching Roles and admission policies to `apps.yaml`; the gitops
check fails when it is stale.

- `deployment`: restart these apps and delete their stuck pods (crash looping,
  terminating or unknown). Databases and caches, Vaultwarden, Authentik, the
  tunnel and system namespaces are left out on purpose.
- `scale`: zero or one replica, only homelab-mcp and pod-agent.
- `kustomization`: retry an app's Flux deploy. The request only re-applies
  main; admission rejects any other edit, suspend included.
- `helmrelease`: reconcile, suspend or resume observability/ntfy.
- `cronjob`: run the two restore drills or media/beets-nightly from their
  current template. Check the returned Job name using the reader. beets-nightly
  holds a lock, so a run started during another one exits at once.

The read tool allowed_actions returns this list to clients, for one namespace
or all. A rollout_restart preview also says whether to expect an outage.

GitOps can revert manual changes.

Every invocation logs to stdout. Calls with dry_run=false, refused ones
included, also publish to homelab-alerts via ntfy.
Writes fail closed on preflight notification failure. Check the live state
before retrying an ambiguous failure. The single replica limits attempts
per target to one per five minutes and overall to twenty per hour. Its
in-memory counters reset on restart. Use server dry runs under the operations
identity to verify admission after template or policy changes.

To disable writes set force_dry_run to true, remove mutation verbs from the
Roles and reconcile. In an incident revoke Access sessions and remove the
tunnel route first. That also cuts remote reads.

## Host operations

On adguard-netbird-01 only, restart_unit accepts immich-external-backup.service
and immich-external-backup-check.service. start_timer accepts the corresponding
.timer units. Starting an active timer is idempotent. Success means systemd
accepted the request. Check completion through the read connector. The
non-interactive mcp-ops key is distinct from mcp-reader, restricted to the
homelab-04 node and pinned to the appliance host key. The SSH forced command
and sudo rules derive from the same four exact systemctl argument strings.
Remove the key and sudo rules through a fleet deployment to revoke host access.

## Host deployment (deploy_host)

deploy_host delivers main to one host in `deploy_hosts` (adguard-netbird-01
and nas-01). It takes no revision or store path to deploy. The host side,
`flake/modules/mcp-host-deploy.nix`, reached as `mcp-deploy` through a forced
command that accepts only `preview`, `status`, `apply <rev>` and
`confirm <rev>`, resolves main's tip on Forgejo, refuses it unless the combined
commit status is success, evaluates its own toplevel from that exact revision
and realises it with `nix-store --realise`. An opaque output path can only be
substituted, so a closure CI has not pushed to the cache fails closed.

It also refuses when main changes the disk modules, or `nas-data.nix` on nas-01,
compared with the running system: both carry a digest of those files in
`/etc/homelab/data-layout`. Deliver those with `deploy-fleet`, which holds for
the operator's passkey.

1. Preview (default): returns the rev, running and target systems and
   `nix store diff-closures`. Nothing activates.
2. Show Rupan the rev and diff and get his approval for that host.
3. `dry_run=false` with the preview's `rev`. The host refuses if main moved.
   The root unit `mcp-host-deploy` refuses while `homelab-fleet-switch` runs
   or a ZFS pool is unhealthy, activates with `switch-to-configuration test`
   in the transient `mcp-host-deploy-switch` unit, fails on newly failed
   units, then waits up to `confirmSeconds` (180) for this server to confirm
   over SSH. The confirmation proves that the new system still accepts the
   management connection. Only then does it set the system profile and boot
   entry. Without it, or on any failure, it activates the previous system
   again. The old boot entry stays in place until confirmation, so a reboot
   also returns to the previous system.

The call returns `outcome.phase`: `switched`, `current`, `rolled-back` or
`failed` (with `reason`). If the call ends before the confirm step, call it
again with the same rev within the window: it confirms the running deploy
without starting a new one. Check `journalctl -u mcp-host-deploy` through the
reader. This is lighter than `deploy-fleet`: it takes no fleet Lease, does no
crash-loop sampling and runs no appliance probes, and kernel changes still wait
for `fleet-reboot`.

Enabling a host is a reviewed change:

- Add `mcp-deploy-source-token` (a read-only Forgejo token for
  JEFF7712/homelab, user `sourceUser`) to `secrets/hosts/<host>.sops.yaml`.
- Import `../../modules/mcp-host-deploy.nix`, set `homelab.mcpHostDeploy.enable = true` and
  deploy the host.
- Add the host's ed25519 key to `gitops/homelab-ops/known_hosts`.

Revoke by removing the host from `deploy_hosts` or disabling the module.

### Provisioning deploy credentials

The manual CI operation `mcp-provision-deploy-source` issues separate
read:repository tokens for the restricted homelab-mcp-reader collaborator.
Use that account for sourceUser. The operation checks repository permissions
and commit status access. Each host seals its own updated bundle in tmpfs
and checks the new value. CI compares the persisted public key against the
reader pin and checks existing ciphertext and age recipients before staging.
Import only `/run/<host>.mcp-deploy.sops.yaml` and `/run/mcp-source-host.pub`
through agent-observer. Compare against the current branch before committing.
The operation skips staged or provisioned hosts. For revocation remove the
corresponding mcp-deploy-<host> token in Forgejo.
