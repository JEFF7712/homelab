# Homelab MCP

This is the internal read server behind the one
[Homelab connector](homelab-ops.md). It has no public route: only the
operations gateway reaches it, and it verifies the forwarded owner JWT itself.
Revoke sessions in Access. When recreating the Access app, pin its new
audience in both workload.yaml files before restoring traffic.

Check `kubectl -n homelab-mcp logs deploy/homelab-mcp` for startup counts
(keys, alerts, metrics, journal, Flux and backups) and per-call audit records.
The origin requires the owner JWT, even for discovery. For recovery,
withdraw the operations tunnel route first and revert the Flux change.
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

Start with health_overview. It reads every source in parallel and returns only
current problems; a source it could not read is listed under could_not_check.
`app/views.py` shapes responses: k8s_get lists are short rows unless
detail=full, events are merged by object and message, and backup_status takes
"overdue" from the alert rule that watches each backup, not from a guess.

logs accepts a namespace alone or with a workload prefix, so it finds the logs
of deleted Job pods. contains is filtered in Loki over the whole window, and
group=true merges lines that differ only in names, paths and numbers.
Pods named in `PRIVATE_PODS` are always left out. The journal tool reads only
a unit's newest 500 lines.

Use Unix seconds and narrow windows. Repeat the same
arguments with the returned cursor for another page of a byte-capped response.
Only redacted results are cached. Cursors expire after five minutes or on
eviction or restart. Backend row limits still apply, so narrow broad windows. Flux compares
applied revisions to its fetched Git source. App diagnosis summarizes a
namespace, without fetching log tails. The gateway mounts a separate pull-only identity for homelab CI and Forgejo.
Use ci_pipeline with a run number, or omit it for main. It returns an older
failure only with status=failure.
Use config_diff with main or full SHAs from deployed_revisions and a config
path. Files containing secrets and dotpaths are excluded. No write tools.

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
