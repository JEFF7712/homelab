# NetBird management API for agents

Peer client config and dashboard control plane are separate. `flake/modules/adguard-netbird/netbird.nix` owns the `adguard-netbird-01` peer (interface `wt0`, port 51820, routing features `server`). Everything in the NetBird dashboard (peers, routes, policies, groups, users, setup keys, networks) is managed through the NetBird Management public API, not through NixOS options. Read this runbook before calling that API or proposing route, policy, or peer changes.

OPNsense gives the peer a stable public endpoint so remote peers behind strict NAT connect P2P instead of through the NetBird cloud relay: `tofu/opnsense/` forwards WAN UDP 51820 to `10.0.30.10:51820` with a matching WAN pass rule, and `opnsense_reconciler/outbound-nat-rules.json` keeps that source port static on egress so the STUN-discovered candidate is `wanip:51820`. Without it, remote peers fall back to `Relayed` and drop whenever the relay session resets, recovering only on the hourly ICE retry. Check with `netbird status -d` on `adguard-netbird-01` (`Connection type: P2P`).

LAN hosts cannot open connections to remote peers through the routing peer: NetBird's own forward rules on `adguard-netbird-01` drop new LAN-to-mesh flows, and masquerading them does not help (tried 2026-11-23). Connections `adguard-netbird-01` originates itself do pass. A LAN host that must reach a peer therefore uses a relay in `netbird.nix` (`relays`): `systemd-socket-proxyd` listens on `10.0.30.10:<port>` for the named LAN sources and reconnects from the mesh address `100.94.249.145`, which a policy with `adguard-netbird-01` as the source peer admits. Current relays: `home-pc-01-ssh` (`2201` to `home-pc-01:22`) and `homelab-06-ssh` (`2204` to `homelab-06:22`), both for CI and the agent VMs, `vm3-ssh` (`2205` to the agent VM `vm3:22`, for the other agent VMs), `home-pc-01-uptime` (`2202` to `home-pc-01:8080`, the cluster network, for Prometheus scraping Gatus) and `home-pc-01-status` (`2203` to `home-pc-01:8081`, the cluster network, for the public `uptime.rupan.dev` page via cloudflared). The policy `homelab-to-home-pc-01` admits `adguard-netbird-01` on TCP 22, 8080 and 8081 (relays) and 8000 (offsite backup, opened by `adguard-netbird-01` itself); `homelab-admins-to-home-pc-01-uptime` admits `homelab-admins` devices on 8080 for the Gatus status page, and `homelab-admins-to-home-pc-01-ssh` admits them on 22.

The "Main Network" router routes `10.0.10.0/24` through `10.0.40.0/24` via the peer group `homelab-routing-peers`, and clients may pick any member as their routing peer. Keep only LAN-attached peers (today just `adguard-netbird-01`) in that group, and keep it out of setup-key `auto_groups`. On 2026-11-24 the AWS peer `predmarkbot-vm`, auto-added by the `AWS VM` setup key, was chosen by the laptop and every homelab IP timed out. Check with `netbird status -d` on the client: the peer listing those networks must be `adguard-netbird-01`.

## When agents should use it

- Peer approval, rename, or group assignment from the dashboard side.
- Route, policy, group, or setup-key audits and changes.
- Debugging remote LAN access where the on-host client looks healthy but dashboard state (approval, routing peer, policy) is suspect.
- Any task that would otherwise mean clicking around in `https://app.netbird.io`.

Start read-only (`GET`), inspect the affected peers and access, and review the planned writes. Necessary changes within the requested task use the standing delivery authorization in `AGENTS.md`; changes that cross its exact-change approval boundary still require the operator.

## Credential

- SOPS property `NETBIRD_API_KEY` in `gitops/secrets/homelab-values.sops.yaml` (decrypted by Flux into Secret `homelab-values` in namespace `secret-source`; see `gitops/clusters/homelab-01/secrets.yaml` and `gitops/eso/secretstore.yaml`).
- Runtime env var name is also `NETBIRD_API_KEY`.
- Prefer a service-user personal access token (dashboard: Team -> Service Users) over a personal user token, so automation survives personnel changes. API reference: `https://docs.netbird.io/api`.
- Never commit the plaintext value. `gitleaks` gates plaintext secrets, and Kubernetes secret manifests belong under `gitops/secrets/*.sops.yaml`;
  `.sops.yaml` also has separate rules for host and CI secrets.

## Store the key (owner, privileged host only)

The key itself never goes through chat, issues, or logs. From the repo root with the age identity present:

```sh
export SOPS_AGE_KEY_FILE=$PWD/secrets/keys/flux-age.key
sops --set '["stringData"]["NETBIRD_API_KEY"] "paste-key-here-keeping-the-double-quotes"' gitops/secrets/homelab-values.sops.yaml
```

The value after the path must be JSON, so a string value keeps its surrounding double quotes. A bare token without them fails with `Value for --set is not valid JSON`. If the key itself contains `"` or `\`, skip hand-quoting and let Python escape it (also keeps the key out of shell history):

```sh
export SOPS_AGE_KEY_FILE=$PWD/secrets/keys/flux-age.key
python3 -c "import getpass, json, subprocess; v = getpass.getpass('Paste NetBird API key: '); subprocess.run(['sops', '--set', '[\"stringData\"][\"NETBIRD_API_KEY\"] ' + json.dumps(v), 'gitops/secrets/homelab-values.sops.yaml'], check=True)"
```

Prefer interactive edit (`sops gitops/secrets/homelab-values.sops.yaml`) if `--set` is unavailable in the installed SOPS version. Verify presence without printing the value:

```sh
SOPS_AGE_KEY_FILE=$PWD/secrets/keys/flux-age.key sops -d --extract '["stringData"]["NETBIRD_API_KEY"]' gitops/secrets/homelab-values.sops.yaml >/dev/null && echo present
```

Expect `present`. A nonzero exit means the key is missing and the edit did not land.

Retention caveat: `scripts/ci/migrate_secrets.py` rebuilds `homelab-values.sops.yaml` from properties referenced by `ExternalSecret` manifests. No cluster workload consumes `NETBIRD_API_KEY` yet, so a future `--overrides`-less migrate would prune it. On the next migrate, re-supply it via the overrides file (see `docs/runbooks/forgejo-disaster-recovery.md`), or add an `ExternalSecret` reference once a real in-cluster consumer exists. Normal rotation does not run migrate.

## Use the key (agents)

Load the key from SOPS into the environment; do not paste it into commands or files:

```sh
export SOPS_AGE_KEY_FILE=$PWD/secrets/keys/flux-age.key
export NETBIRD_API_KEY="$(sops -d --extract '["stringData"]["NETBIRD_API_KEY"]' gitops/secrets/homelab-values.sops.yaml)"
python3 - <<'PYNET'
import os
import urllib.request
request = urllib.request.Request(
    "https://api.netbird.io/api/peers",
    headers={"Authorization": "Token " + os.environ["NETBIRD_API_KEY"]},
)
with urllib.request.urlopen(request, timeout=30) as response:
    print(response.read().decode())
PYNET
unset NETBIRD_API_KEY
```

The manifest nests properties under `stringData`; `sops exec-env` does not
flatten that Kubernetes structure into `NETBIRD_API_KEY`. Extract only the
required property as above. The Python request keeps the token out of command
arguments. Auth scheme is `Authorization: Token <key>` (PAT), not `Bearer`. Base URL is `https://api.netbird.io`. Cloud rate limit is 120 requests per minute with a 1200-request burst.

Useful read-only endpoints:

| Task | Request |
| --- | --- |
| List peers | `GET /api/peers` |
| List routes | `GET /api/routes` |
| List policies | `GET /api/policies` |
| List groups | `GET /api/groups` |
| List users | `GET /api/users` |
| List setup keys | `GET /api/setup-keys` |
| List networks | `GET /api/networks` |

Full schema is at `https://docs.netbird.io/api`; treat that as authoritative for request bodies on writes.

## Rotate

1. Create the replacement token in the dashboard (Team -> Service Users or Users -> Access Tokens). Copy it once.
2. Update the SOPS property with the store command above.
3. Confirm the new value authenticates with one `GET /api/peers` call using the property extraction above.
4. Revoke the old token in the dashboard.

No cluster restart is needed: nothing in `gitops/` consumes this property yet. If a consumer is added later, it follows the standard `homelab-values` -> `ClusterSecretStore homelab-secrets` -> `ExternalSecret` path (example: `gitops/media/secrets.yaml`) and gets the new value within the `1h` refresh interval.
