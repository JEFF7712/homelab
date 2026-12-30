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
namespace, without fetching log tails. No shell, CI credentials, host keys
or write operations are provided.
