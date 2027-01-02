# Cloudflare Tunnel `homelab`

Remote-configured tunnel fronting the new k3s cluster. The rule list is owned by
`tofu/cloudflare/` and applied by CI; see "Adding a hostname" before editing
anything in the Zero Trust dashboard, because dashboard edits do not survive the
next apply.

## Identity

- Name: `homelab`
- ID: `0f08d8c5-6f2c-409e-ba80-dc0601e0227e`
- Config source: Cloudflare remote configuration (`config_src=cloudflare`; checked
  2026-09-23), but the desired state is git: `tofu/cloudflare/main.tf.json` decodes
  `gitops/cloudflare/ingress-config.yaml` and pushes it. The dashboard is a
  read-back of that, not an input.
- Connectors: 2 replicas from `gitops/cloudflare/tunnel.yaml` (`cloudflared 2026.8.3`)
- Health: `healthy`, 8 connections on `ord10, mci03, ord15, ord06, mci01, ord02`
- Public origin IP seen by edge: `50.93.213.22` (connector pods live in `10.0.30.0/24`)
- Apply: Woodpecker operations `cloudflare-plan` and `cloudflare-apply` from
  `config/ci/operations.json`, serialized in the `resource-cloudflare-tunnel`
  concurrency group. `cloudflare-plan` also runs after validation on every
  current main push; `cloudflare-apply` consumes that plan.

## Traffic path for `photos.rupan.dev`

Internet -> Cloudflare edge -> `cloudflared` pods -> `http://immich-server.immich:80` (in-cluster Service DNS) -> `Service immich-server:80 -> 2283`.

Do not point tunnel origins at a Cilium LB VIP (`10.0.40.x`): Cilium implements it as a local redirect that only answers in host network namespaces, so `cloudflared` (pod netns) blackholes dialing it. Use in-cluster Service DNS names, consistent with the other new-cluster entries. The Gateway API layer was removed (tunnel is the public edge; NetBird covers remote LAN access), so the tunnel is the only path, not a bypass.

Related manifests:

- `gitops/cloudflare/tunnel.yaml`
- `gitops/immich/server.yaml`

## Ingress order (v82 applied 2026-09-29; `sovereign.rupan.dev` staged ahead of apply)

Cloudflare evaluates top to bottom, first match wins. Keep specifics first, catch-all last.

Cutover completed: `rupan.dev` and `www.rupan.dev` route to `http://rupan-dev-svc.rupan-dev:80`
via the homelab tunnel, backed by local image `registry.rupan.dev/apps/rupan-dev`. DNS apex and
`www` point to the tunnel CNAME (`0f08d8c5-6f2c-409e-ba80-dc0601e0227e.cfargotunnel.com`) with
Cloudflare Access public bypass configured.

1. `photos.rupan.dev -> http://immich-server.immich:80`
2. `www.pulseagent.dev -> http://pulse-svc.pulse:80`
3. `ism.rupan.dev -> http://ism-svc.ism:80`
4. `nix-agent.rupan.dev -> http://nixagent-svc.nixagent:80`
5. `nix.rupan.dev -> http://nix-svc.nix:80`
6. `rupanism.rupan.dev -> http://rupanism-svc.rupanism:80`
7. `spatia.rupan.dev -> http://spatia-svc.spatia:80`
8. `sovereign.rupan.dev -> http://sovereign-inquiry-svc.sovereign:80` (path `^/api/inquiries/?$`, pilot inquiry receiver)
9. `sovereign.rupan.dev -> http://sovereign-svc.sovereign:80` (private concept site, staged; Access app `sovereign`, see below)
10. `demo.rupan.dev -> http://cr-demo-svc.cr-demo:80`
11. `soluble.rupan.dev -> http://soluble-rupan-svc.soluble-rupan:80`
12. `photo.rupan.dev -> http://photography-svc.photography:80`
13. `majorfinder.rupan.dev -> http://majorfinder-svc.majorfinder:80`
14. `uwagent.rupan.dev -> http://uwagent-svc.uwagent:80`
15. `notes.rupan.dev -> http://quartz-notes.obsidian.svc.cluster.local:80`
16. `ntfy.rupan.dev -> http://ntfy-ntfy.observability.svc.cluster.local:80`
17. `obsidian.rupan.dev -> http://couchdb.obsidian.svc.cluster.local:5984`
18. `renovate-status.rupan.dev -> http://renovate-dashboard.automation.svc.cluster.local:80`
20. `ha.rupan.dev -> http://home-assistant.home-assistant:8123`
21. `ma.rupan.dev -> http://music-assistant.music-assistant:8095`
22. `ledfx.rupan.dev -> http://ledfx.music-assistant:8888`
23. `ledfx-bedroom.rupan.dev -> http://ledfx-bedroom.music-assistant:8888`
24. `rupan.dev -> http://pod-agent-feed.pod-agent:80` (only `^/feeds/chatgpt[.]csv[.]gz$`)
24. `rupan.dev -> http://rupan-dev-svc.rupan-dev:80`
25. `www.rupan.dev -> http://rupan-dev-svc.rupan-dev:80`
26. `grafana.rupan.dev -> http://kube-prometheus-stack-grafana.observability.svc.cluster.local:80`
27. `distrojeff.com -> http://pod-agent-feed.pod-agent:80` (only `^/feeds/chatgpt[.]csv[.]gz$`)
27. `distrojeff.com -> http://pod-agent-feed.pod-agent:80` (only `^/products/etsy-63304540-[1-9][0-9]*-[1-9][0-9]*/?$`)
27. `distrojeff.com -> http://distrojeff-site-svc.distrojeff:80`
28. `apollinestore.com -> http://apolline-svc.apolline:80`
29. `darkbitapparel.com -> http://darkbit-svc.darkbit:80`
30. `pulseagent.dev -> http://pulse-svc.pulse:80`
31. `flux-wh-33b0c8004348.rupan.dev -> http://webhook-receiver.flux-system:80` (Flux push receiver, added 2026-09-20 for GitLab and now fed by Forgejo; Access app `Bypass - Flux webhook` reused Bypass policy, wildcard `*` app would otherwise force login)
32. `jellyfin.rupan.dev -> http://jellyfin.media:80`
33. `navidrome.rupan.dev -> http://navidrome.media:80`
34. `music.rupan.dev -> http://navidrome.media:80`
35. `seerr.rupan.dev -> http://seerr.media:80`
36. `recommender.rupan.dev -> http://recommender-frontend.media:80`
37. `lidarr.rupan.dev -> http://lidarr.media:80`
38. `radarr.rupan.dev -> http://radarr.media:80`
39. `sonarr.rupan.dev -> http://sonarr.media:80`
40. `prowlarr.rupan.dev -> http://prowlarr.media:80`
41. `bazarr.rupan.dev -> http://bazarr.media:80`
42. `slskd.rupan.dev -> http://slskd.media:80`
43. `torrent.rupan.dev -> http://qbittorrent.media:80`
44. `qbittorrent.rupan.dev -> http://qbittorrent.media:80`
45. `books.rupan.dev -> http://calibre-web.media:80`
46. `media.rupan.dev -> http://filebrowser.media:80`
47. `pod.rupan.dev -> http://pod-agent-dashboard.pod-agent:80` (owner desk, added 2026-09-29; requires the Access app `pod-agent-dashboard`, see below)
48. `git.rupan.dev -> http://forgejo.cloudflare:3000`
49. `arcade.rupan.dev -> http://led-matrix.led-matrix:8000`
50. `approvals.rupan.dev -> http://approvals.cloudflare:8020` (approvals dashboard on homelab-04, added 2026-10-21; Access app `approvals` with an Allow policy on the owner email, see [approvals](approvals.md))
51. `ci.rupan.dev -> http://woodpecker.cloudflare:8000` (Woodpecker CI on homelab-04, added 2026-10-22; public Bypass like `rupan.dev` so the README pipeline badge loads anonymously. Access is declared in `tofu/cloudflare-access/`; DNS is dashboard-managed. Owner browser login still uses `http://ci.internal:8000`: `WOODPECKER_HOST` is unchanged, so the Forgejo OAuth callback only completes on the internal hostname)
52. `tally.rupan.dev -> http://umami.analytics:80` (Umami web analytics, added 2026-10-22; owner-only Access login for the dashboard; path-scoped public Bypass for `/t.js` and `/api/send`. See [analytics](analytics.md))
53. `questarr.rupan.dev -> http://questarr.media:80` (Questarr game downloads, added 2026-10-27; owner-only behind the wildcard Access app. See [games](games.md))
54. `games.rupan.dev -> http://gameyfin.media:80` (Gameyfin game library, added 2026-10-27; Access app `games` with an Allow policy on named emails and one-time PIN login, declared in `tofu/cloudflare-access/`; never Bypass. See [games](games.md))
55. `karakeep.rupan.dev -> http://karakeep.karakeep:80` (owner email or dedicated browser extension token; see [Karakeep and RomM](karakeep-romm.md))
56. `romm.rupan.dev -> http://romm.romm:80` (owner-only wildcard Access; see [Karakeep and RomM](karakeep-romm.md))
57. `vault.rupan.dev -> http_status:404` (only `^/admin`; the Vaultwarden admin page is reachable only by port-forward. See [vaultwarden](vaultwarden.md))
58. `vault.rupan.dev -> http://vaultwarden.vaultwarden:80` (Vaultwarden password manager, added 2026-11-21; Access app `Bypass - Vaultwarden` because Bitwarden clients cannot complete an Access login; country-restricted in `tofu/cloudflare/personal-apps.nix`. See [vaultwarden](vaultwarden.md))
59. `uptime.rupan.dev -> http://uptime.cloudflare:2203` (public Gatus status page on home-pc-01, added 2026-11-24; reached through the `home-pc-01-status` relay on adguard-netbird-01; Access app `Bypass - Uptime status` declared in `tofu/cloudflare-access/`; DNS is dashboard-managed. Lists only hosts in `public` of `config/uptime/external-endpoints.json`. See [uptime monitor](uptime-monitor.md))
60. `audiobooks.rupan.dev -> http://audiobookshelf.media:80` (Audiobookshelf login authenticates native clients.)
61. `binder.rupan.dev -> http://bindery.media:8787` (Bindery, behind owner-only wildcard Access.)
62. `canvas-mcp.rupan.dev -> http://canvas-mcp.canvas:8080` (Canvas MCP over streamable HTTP for ChatGPT, added 2026-11-30; Access app `canvas_mcp` allows only the owner and has managed OAuth, declared in `tofu/cloudflare-access/`; the pod also verifies the Access JWT. See [canvas](canvas.md))
63. `music-studio.rupan.dev -> http://music-studio-svc.music-studio:80`
64. `mc.rupan.dev -> http://join.minecraft:80` (public Minecraft join form)
65. `mc-requests.rupan.dev -> http://join.minecraft:8081` (owner inbox)
66. `auth.rupan.dev -> http://authentik.identity:80` (Authentik identity provider)
67. `atuin.rupan.dev -> http://atuin.atuin:80` (Atuin shell-history sync, added 2026-12-24; Access app `Bypass - Atuin` because the CLI cannot complete an Access login; registration closed, country-restricted. See [atuin](atuin.md))
68. `scrutiny.rupan.dev -> http://scrutiny.cloudflare:8080` (Scrutiny drive health on homelab-01, added 2026-12-24; owner-only wildcard Access. See [scrutiny](scrutiny.md))
69. `unfolded.rupan.dev -> http://residue-svc.residue:80`
70. `gpu.rupan.dev -> http://gpu-hub.gpu-hub:8080` (GPU pool for friends, added 2026-12-29; Access app `Bypass - GPU hub` because its tools cannot complete an Access login; every API request needs a personal key. See [GPU hub](gpu-hub.md))
71. `poolhouse-demo.rupan.dev -> http://gpu-demo.gpu-hub:80` (public demo of the GPU pool dashboard, added 2027-01-02; static files with made-up data and no API. See [GPU hub](gpu-hub.md))
72. `gpu-demo.rupan.dev -> http://gpu-demo.gpu-hub:80` (the demo's first address, redirects to `poolhouse-demo.rupan.dev`)
73. `poolhouse.rupan.dev -> http://poolhouse-svc.poolhouse:80` (landing page of the Poolhouse project, added 2027-01-02; static files from its public repository, bundled by `scripts/websites/bundle.py`)
74. `homelab-mcp.rupan.dev -> http://homelab-ops.homelab-ops:8080` (only `^/ops/mcp$`; the one public homelab MCP, see [homelab operations](homelab-ops.md))
75. `pod-mcp.rupan.dev -> http://pod-agent-mcp.pod-agent:80` (owner-only Access managed OAuth for Claude, application `pod_mcp`)
76. `forgejo-mcp.rupan.dev -> http://forgejo-mcp.forgejo-mcp:8080` (owner OAuth)
77. `anki.rupan.dev -> http://ankibase.ankibase:80` (AnkiBase web app, Anki engine and optional sync server, added 2027-01-01; Access app `Bypass - AnkiBase` because Anki clients and the sync server cannot complete an Access login; country-restricted in `tofu/cloudflare/personal-apps.nix`. See [ankibase](ankibase.md))
78. `learn.rupan.dev -> http://learn.ankibase:8080` (learning MCP server and card inbox, added 2027-01-01; Access app `learn` allows only the owner and has managed OAuth; the pod also verifies the Access JWT. See [learning](learning.md))
79. `http_status:404`


Removed 2026-09-15 (v72):
- `*.rupan.dev -> https://10.0.20.180:443` (defunct Talos Traefik VIP; caused grafana outage, then 404s for unmatched hosts after grafana fix)
- `sandhufiles.site -> https://10.0.20.180:443` (defunct site)

Removed 2026-09-22 (dead origins; no such Services in-cluster, verified via `kubectl -n cloudflare get svc`):
- `glance.rupan.dev -> http://glance:8080`
- `pihole.rupan.dev -> http://pihole:80`
- `api.rupan.dev -> http://rupan-api:9000`
- `homelab.rupan.dev -> http://homelab-api:9200`

The tunnel/WAF resource configuration is authored in
`tofu/cloudflare/resources.nix` and rendered by `just tofu-render` through
Tofunix. Country-restricted hostnames live in `personal-apps.nix`. The generated
`main.tf.json` continues to decode the ConfigMap at OpenTofu runtime; ingress
order, path matches and the trailing catch-all retain their existing owner.

## Adding a hostname

The rule list lives in exactly one place, `gitops/cloudflare/ingress-config.yaml`.
`tofu/cloudflare/main.tf.json` decodes it with `yamldecode` and pushes it, so there is
no second copy to keep in parity. The ConfigMap the connector pods mount is the
same file; Reloader restarting the pods on a change is harmless and does not
affect remote ingress.

1. Add the `{hostname, service}` rule to `gitops/cloudflare/ingress-config.yaml`
   in Cloudflare-evaluated order (specifics first, catch-all last) and to the
   numbered list above in the same position.
2. Run `python -m unittest tests.test_cloudflare_tunnel` — asserts config order
   matches this runbook and every origin Service exists.
3. Deliver with `just ship`. The automatic `cloudflare` ship route is keyed on
   `tofu/cloudflare/` and `gitops/cloudflare/ingress-config.yaml`, so an
   ingress-only change runs `cloudflare-plan` and `cloudflare-apply` after the
   merge. Read the `cloudflare-plan` summary in the job log. The apply prints the
   new `config_version`.
4. Verify the public hostname serves the expected origin.

Do not edit ingress rules in the Zero Trust dashboard. The dashboard is where
the applied state is *read*, and a hand edit there is reverted by the next apply.

DNS `CNAME <host> -> <tunnel-id>.cfargotunnel.com` is still created by hand in
the dashboard, once per hostname. It is not managed by this stack.

## State and credentials

The stack was imported, not created, on 2026-09-29: creating it would 409
against the live tunnel. Its state lives on the nas-01 HTTP state backend at
`https://s3.internal:3902/state/cloudflare`, separate from `tofu/opnsense`.
Local runs have no state credentials; plan and apply only through the
operations above.

If the stack is ever re-imported, `cloudflare-import` imports
`cloudflare_zero_trust_tunnel_cloudflared_config.homelab` and plans with
`-detailed-exitcode`. Anything other than exit 0 means the imported state and
git disagree; reconcile by hand rather than applying, because this one resource
is the entire public edge of the cluster. A permanent `originRequest` diff means
the provider fills defaults the mirror does not set; fix that in `resources.nix`'s
`ingress` local, not in the dashboard.

Woodpecker secrets: `cloudflare_account_id`, `cloudflare_plan_api_token` (plan)
and `cloudflare_deploy_api_token` (apply). `tofu` reads the token from
`CLOUDFLARE_API_TOKEN`, so it never enters HCL or state. The tunnel needs
`Account > Cloudflare Tunnel > Read` for plan and `Edit` for apply. The WAF
declaration additionally requires zone permissions described below.

## US and India personal apps

`tofu/cloudflare/resources.nix` declares a custom WAF rule in the `rupan.dev` zone's
`http_request_firewall_custom` entry point. Its explicit 26-host set covers
personal media, sync, Home Assistant, dashboards and controls. It blocks when
`not (ip.src.country in {"US" "IN"})`, including unknown geography. It does not grant a WAF
skip or bypass authentication for US or Indian visitors. VPN exit geography determines
the result; travel outside the US and India needs an allowed-country exit or a reviewed rule change.

Public sites, public notes and photography, Git/CI, analytics, ntfy and
automation receivers are outside the hostname set. Home Assistant's
`/api/webhook/` prefix is excepted on `ha.rupan.dev` only; webhook authentication
and Cloudflare Access still apply. No other paths are excepted. Future apps
are not restricted until explicitly added to `personal_app_hostnames`.

**Initial adoption (2026-10-28):** Cloudflare API inspection confirmed that
`rupan.dev` (zone `576ee677bca12261d3d02aa0f07e8ad4`, account
`5d99d63dea23dde67ccb07e5dfb31107`) had no custom WAF entry point: the phase
lookup returned HTTP 404 / error 10003, and the successful ruleset listing
contained no `http_request_firewall_custom` entry. No import or existing custom
rules need preservation for this initial creation. The operator updated the
CI tokens' permissions before rollout.

For credential provisioning or adoption in another zone:

1. Add `Zone > Zone > Read` to both CI tokens, `Zone > WAF > Read` to
   `cloudflare_plan_api_token`, and `Zone > WAF > Edit` to
   `cloudflare_deploy_api_token`, scoped to `rupan.dev`. Replace tokens in CI
   secrets if Cloudflare requires replacement; do not put them in git or chat.
2. Use the plan identity to resolve the zone and GET
   `/zones/<zone-id>/rulesets/phases/http_request_firewall_custom/entrypoint`.
   A permission error is not evidence that the ruleset is absent.
3. If an entry point exists, preserve all its rules in the declaration, then
   add a reviewed OpenTofu import block targeting
   `cloudflare_ruleset.personal_apps`, with ID
   `"zones/<zone-id>/<ruleset-id>"`. Do not create a competing entry point or
   replace the rules list with only this rule. If the API confirms absence,
   the resource can create the entry point without an import.
4. Run `just check-changed` and `just fmt-check`, then `just ship`. Review the
   saved Cloudflare plan: only the new country block should change behavior;
   tunnel ingress and existing WAF rules must be preserved.
5. Read the deployed entry point back and compare the expression, action,
   enabled flag and existing rules. Probe a personal hostname from US, Indian
   and other-country exits: only the other-country request should receive the country block.
   Probe public and integration endpoints from the other-country exit as well.

Recovery: disable only `personal_apps_us_only` in source and ship it; preserve
all other rules. `prevent_destroy` protects the shared entry point from removal.

References: [country allowlist expression](https://developers.cloudflare.com/waf/custom-rules/use-cases/allow-traffic-from-specific-countries/),
[existing entry point handling](https://developers.cloudflare.com/waf/custom-rules/custom-rulesets/).

## `pod.rupan.dev` (owner desk)

The pod-agent dashboard is the only host here that is not a public site, and it
is not a public one either: it can approve proposals, which publishes products
to a live storefront. It sits behind **two** independent gates, and both must
be in place before the hostname serves anything useful.

1. Cloudflare Access application `pod-agent-dashboard`, hostname
   `pod.rupan.dev`, with an **Allow** policy on the owner email. Do not give it
   a Bypass policy the way the public website and Flux webhook applications have one:
   Bypass on this hostname would put the storefront on the public internet.
2. `DASHBOARD_TOKEN` (`POD_AGENT_DASHBOARD_TOKEN` in
   `gitops/secrets/homelab-values.sops.yaml`, hex 32) is already
   set on the Deployment, and `serve_forever` refuses a non-loopback bind
   without it. Every request still needs it, so the Access login is followed
   by a token prompt. First visit with
   `https://pod.rupan.dev/?token=$POD_AGENT_DASHBOARD_TOKEN`; the page sets the
   `dashboard_token` cookie for the browser session.

Access is the outer gate and the token is the inner one, deliberately. A
wildcard `*` Access app or a mis-scoped policy change cannot publish a
product on its own, and a leaked token still only works
from behind an authenticated Access session.

Origin reachability is restricted in-cluster by
`gitops/pod-agent/network-policy.yaml`: only pods in the `cloudflare`
namespace may open a connection to the dashboard container port. A
compromised workload elsewhere in the cluster has no path to the origin at
all, so the hostname is the only way in.

## `sovereign.rupan.dev` (private concept site)

The Sovereign concept site is not a public launch: it exists for owner review
and early customer discovery. It stays behind a dedicated Cloudflare Access
application declared in `tofu/cloudflare-access/` (see [Access](cloudflare-access.md)):

1. Access application `sovereign`, hostname `sovereign.rupan.dev`, with an
   **Allow** policy on the owner email only. No Bypass policy: Bypass on this
   hostname would put the pre-launch site on the public internet. The wildcard
   `*` app must not gain a Bypass covering it either.
2. DNS `CNAME sovereign.rupan.dev ->
   0f08d8c5-6f2c-409e-ba80-dc0601e0227e.cfargotunnel.com`, created by hand in
   the dashboard once, like every other hostname here.
3. The tunnel rule itself (`gitops/cloudflare/ingress-config.yaml`) is applied
   by `cloudflare-apply` like any other hostname; Access sits in front of it
   at the edge, so an unauthenticated visitor never reaches the origin.

The producer repository (`JEFF7712/sovereign`) is private.

## Tunnel configuration source

The Cloudflare API reports `config_src=cloudflare` and `remote_config=true`, and
that stays true: the connectors are remote-configured and always have been.
What changed on 2026-09-29 is who writes that remote config. It is
`tofu/cloudflare`, not a person in the dashboard.

The `config_src` value is unrelated to *where the ingress list is edited*.
Supplying `--credentials-file` and a local `--config` file never made the local
file authoritative, and the Deployment's Reloader annotation only restarts
connector pods. Both statements were true before this stack existed and neither
is how the rules reach the edge now.

History, kept because it explains the failure modes this stack is meant to
remove:

- 2026-09-23, v75 to v76: the remote config had 25 rules against 26 in the
  mirror. Every rule that existed matched, but Jellyfin was missing remotely, so
  the catch-all returned 404 until it was added.
- 2026-09-29, v81 to v82: `pod.rupan.dev` appended ahead of the catch-all, 43
  rules to 44, prior rules diffed byte-identical afterwards.
- 2026-09-29: stack added. Both failures above were parity failures between two
  copies of one list, which is the class of bug `yamldecode` removes.

## Access policy organization

Access applications are declared in `tofu/cloudflare-access/`, separately
from the tunnel stack; see [Access management](cloudflare-access.md). The inventory below was read back on 2026-10-28.

All 14 bypass applications reference the single reusable `Bypass` policy
(`7015eaad-fad5-462b-905c-43d74bd648aa`): Include Everyone, no Require or
Exclude conditions. Four identical application-scoped bypass rules were replaced
with this policy. Application IDs, destinations, cookies, and session settings
were preserved; this cleanup did not change who can reach a hostname.

| Application | Destinations |
| --- | --- |
| `Bypass - Requests and music tools` | `seerr.rupan.dev` |
| `Bypass - Tally tracker endpoints` | `tally.rupan.dev/t.js`, `tally.rupan.dev/api/send` |
| `Bypass - Woodpecker CI` | `ci.rupan.dev` |
| `Bypass - UWagent` | `uwagent.rupan.dev` |
| `Bypass - Authentik issuer` | `auth.rupan.dev` (direct identity provider, see [identity](identity.md)) |
| `Bypass - Vaultwarden` | `vault.rupan.dev` (added 2026-11-21; Vaultwarden's own login gates it) |
| `Bypass - AnkiBase` | `anki.rupan.dev` (added 2027-01-01; AnkiBase's own login and sync server need direct access) |
| `Bypass - Arcade controller` | `arcade.rupan.dev` |
| `Bypass - Music Assistant` | `ma.rupan.dev` |
| `Bypass - Flux webhook` | `flux-wh-33b0c8004348.rupan.dev` |
| `Bypass - Websites and automation` | `demo.rupan.dev`, `ntfy.rupan.dev`, `nix-agent.rupan.dev`, `photo.rupan.dev`, `majorfinder.rupan.dev`, `unfolded.rupan.dev`, `gpu-demo.rupan.dev`, `poolhouse-demo.rupan.dev`, `poolhouse.rupan.dev`, `www.rupan.dev`, `rupan.dev` |
| `Bypass - Home Assistant` | `ha.rupan.dev` |
| `Bypass - Notes and project sites` | `rupanism.rupan.dev`, `ism.rupan.dev`, `notes.rupan.dev`, `pulse.rupan.dev`, `spatia.rupan.dev` |
| `Bypass - Photos, files and dashboards` | `books.rupan.dev`, `grafana.rupan.dev`, `photos.rupan.dev`, `media.rupan.dev`, `jellyfin.rupan.dev`, `audiobooks.rupan.dev` |
| `Bypass - Music, sync and tools` | `music.rupan.dev`, `nix.rupan.dev`, `soluble.rupan.dev`, `obsidian.rupan.dev` |

Music Studio (`music-studio.rupan.dev`) uses the same `Roommates` Allow policy as Forgejo. Keep the room model behind Access.

LedFx (`ledfx.rupan.dev`) inherits the wildcard owner-only `Main - Rupan`
Allow policy. It has no origin user authentication, so never add it to a public
bypass. Its local Home Assistant integrations use the internal service address.

Lidarr (`lidarr.rupan.dev`) also inherits the wildcard owner-only policy, like
Sonarr, Radarr, Prowlarr and Bazarr; its public bypass was removed on
2026-11-12. Its in-cluster consumers (Spotify sync, soularr, queue hygiene and
the arr secret sync) use the `lidarr.media` service address.

The separate `Tally - owner dashboard` application uses the owner-only
`Main - Rupan` policy. The two tracker paths above bypass that hostname's login.
The wildcard `*.rupan.dev` application also uses `Main - Rupan`; dedicated
applications override it for their destinations. Games and Forgejo retain their
named-user Allow policies. Grafana and Immich retain separate owner-only OIDC
login applications even though their public hostnames bypass the Access gate.
`Canvas MCP - owner` (`canvas-mcp.rupan.dev`, added 2026-11-30) also uses
`Main - Rupan`. It enables managed OAuth so ChatGPT can sign the owner in
without a browser cookie, and its dynamic client registration accepts only
ChatGPT's connector redirect.

### Maintenance

- Name bypass applications `Bypass - <service or purpose>`. Name authenticated
  applications for the service and intended audience, as with Tally's dashboard.
- Attach the existing reusable `Bypass` policy instead of copying an inline rule.
  Its meaning is public access through Access; origin authentication and WAF
  restrictions still apply independently.
- Review the destination list before attaching a policy. Keep endpoint-only
  exceptions in separate applications, like Tally's tracker paths.
- Do not change the shared policy to restrict one service: change that service's
  application attachment. A shared policy edit affects all 12 applications.
- Read back the application and policy, compare destination and session settings,
  then check an anonymous request. Update this inventory with every Access change.
  This table is a readable inventory; the OpenTofu configuration owns desired state.

The existing destination groups include some historical aliases and mixed uses.
Keep them explicit in this inventory until each alias is reviewed against DNS,
tunnel routes, and clients; removing a destination can change which Access
application handles it.

## Known gaps

DNS records remain dashboard managed. Access applications and policies have a
separate declarative stack; see [Access management](cloudflare-access.md).

- DNS spans at least five zones including apexes (`rupan.dev`,
  `distrojeff.com`, `apollinestore.com`, `darkbitapparel.com`,
  `pulseagent.dev`). The resource is `cloudflare_dns_record` in provider v5,
  where the `cname` convenience attribute was removed, so each target is built
  as `<tunnel-id>.cfargotunnel.com`. Worth doing, but zone by zone, and not
  before the tunnel config is boring.
- Access remains outside the tunnel/WAF state and credentials. Its dedicated
  stack imports existing resources and checks policy attachments before apply;
  an empty policy list is rejected instead of detaching policies at the edge.
