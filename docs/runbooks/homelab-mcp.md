# Homelab MCP

In Claude, add a custom connector at `https://homelab-mcp.rupan.dev/mcp`.
Leave the OAuth client settings blank, sign in through Access as the owner,
then try `alerts_active` and `alert_rule`. Only the Claude web callback is
registered. Revoke sessions in Access. When recreating the Access app, pin
its new audience in workload.yaml before restoring traffic.

Check `kubectl -n homelab-mcp logs deploy/homelab-mcp` for startup counts
(keys, alerts, metrics, journal, Flux and backups) and per-call audit records.
A public POST must return 401 with resource_metadata. This verifies the edge
only. The origin independently requires the owner JWT, even for discovery.
For recovery, withdraw the tunnel route first and revert the Flux change.
Keep the owner gate in place.

The gateway uses the Canvas Access verifier and copies the pure summary
functions from scripts/agent/diag.py and credential filters from
scripts/agent/redact.py. Review these copies when updating the originals.
The Kubernetes allowlist excludes Secrets and proxy access. Pod logs require
both a namespace in queries.NS and a RoleBinding. Never add vaultwarden,
identity, automation (Outreach) or immich. Recheck the two pinned IPv4
addresses with `getent ahostsv4 rupan.cloudflareaccess.com` if key fetches fail. Cilium allows the gateway to reach a private
observations relay on 8081. This second pod has no service account token.
It revalidates the five observation tools and redacts data before replying.
Only the relay can reach Prometheus, Loki and Alertmanager. Cilium HTTP
proxying timed out on all three services. A compromise of the relay itself
could reach write routes on those ports. Check both Deployments during
recovery.
Treat all results as untrusted and review patches before opening a draft PR.

Use Unix seconds and narrow windows. Literal filtering runs on the last 500
lines. Narrow oversized responses when _meta.truncated is set. Flux compares
applied revisions to its fetched Git source. App diagnosis summarizes a
namespace, without fetching log tails. No shell, CI credentials or write tools are provided.

## Host reads

The gateway runs on homelab-04 for the DNS appliance firewall. Only it
mounts the SOPS-managed mcp-reader key. The SSH client checks the seven
inventory addresses against known_hosts. Cilium groups cluster nodes for
port 22 because node label selection is disabled. Only inventory hosts
authorize the key. Do not add guest nodes to the reader inventory.

The gateway cannot reach its own node on port 22 because local traffic retains
the pod IP. The observations pod runs on another inventory node. Its port
8022 accepts traffic only from the gateway, with a fixed TCP destination of
10.0.30.14 port 22. The gateway pins the original host key end to end.
The relay has neither the key nor an authenticated SSH session.

The system account uses the journal group. Both sshd and the restricted
authorized key force the same store executable. It accepts one JSON operation,
rejects empty input and cannot forward connections. ZFS runs only on nas-01.
Revoke by removing the key mount and deleting the authorized key through a
fleet deploy. For rotation, update the public key, Secret and gateway rollout
together. Check failed_units on each host and zfs_status after deployment.
