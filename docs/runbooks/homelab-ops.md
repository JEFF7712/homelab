# Homelab operations

For interactive sessions connect Claude to `https://homelab-mcp.rupan.dev/ops/mcp` with blank OAuth
client settings. This one connector includes both diagnostic and operations
tools. It calls the reader's fixed internal Service for reads, forwarding the
Access assertion for independent verification. Keep scheduled tasks on
`https://homelab-mcp.rupan.dev/mcp` with no interactive connector enabled.
The interactive route shares the owner Access app with the reader.
The deployments, service accounts, network policies and mounted keys differ.
Claude must preview first, name the target and reason and get Rupan's
explicit approval before **every** call with dry_run=false. Approval is a
client rule. An authenticated owner client can send a write directly.

The reviewed targets.json controls discovery-time policy at startup. Restart
or scale the two homelab-mcp Deployments to zero or one. Only stuck pods of
those controllers qualify for normal deletion. Reconcile, suspend or resume
observability/ntfy. Its source and all current Kustomizations are in
flux-system, which is denied. Run backups/restore-drill or
immich/library-restore-drill from the current CronJob template. Check the
returned Job name using the reader. GitOps can revert manual changes.

Every invocation logs to stdout and publishes to homelab-alerts via ntfy.
Writes fail closed on preflight notification failure. Check the live state
before retrying an ambiguous failure. The single replica limits attempts
per target to one per five minutes and overall to twenty per hour. Its
in-memory counters reset on restart. Use server dry runs under the operations
identity to verify admission after template or policy changes.

To disable writes set force_dry_run to true, remove mutation verbs from the
Roles and reconcile. In an incident revoke Access sessions and remove the
operations route first. The read endpoint is independent.

## Host operations

On adguard-netbird-01 only, restart_unit accepts immich-external-backup.service
and immich-external-backup-check.service. start_timer accepts the corresponding
.timer units. Starting an active timer is idempotent. Success means systemd
accepted the request. Check completion through the read connector. The
non-interactive mcp-ops key is distinct from mcp-reader, restricted to the
homelab-04 node and pinned to the appliance host key. The SSH forced command
and sudo rules derive from the same four exact systemctl argument strings.
Remove the key and sudo rules through a fleet deployment to revoke host access.
