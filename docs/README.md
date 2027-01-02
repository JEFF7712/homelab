# Documentation index

Start with [README](../README.md) for the system overview and [Agent Map](../AGENT_MAP.md)
for owning source, checks and runbooks. [AGENTS.md](../AGENTS.md) owns the operating
and authorization contract; runbooks describe procedures within that contract.
Source declarations establish desired state; only fresh runtime observations
establish what is deployed or healthy.

## Workflow reference

- [Agent tooling](agent-workflow.md): hooks, mutation guard, skills, check selection and delivery access.
- [Agent tooling review](research/2027-01-02-agent-tooling-review.md): why the tooling has its current shape.
- [Topology](../flake/topology/README.md): generate declared infrastructure diagrams.

## Runbooks

These are maintained procedures. Read the one matching the task and inspect its
owning source before applying changes. Dated observations inside a runbook are
evidence from that time, not permanent health or capacity guarantees.

### Workflow and delivery

- [Switch configuration](runbooks/switches.md)
- [Shipping changes](runbooks/ship.md)
- [Merge policy](runbooks/merge-policy.md)
- [Approvals dashboard](runbooks/approvals.md)
- [Local development](runbooks/local-development.md)
- [Remote interactive coding sessions](runbooks/remote-agent-sessions.md)
- [Agent workspace operations](runbooks/agent-workspaces.md)
- [Registry node credential rotation](runbooks/registry-node-rotation.md)
- [Agent environment and access](runbooks/agent-environment.md)
- [Forgejo MCP](runbooks/forgejo-mcp.md)
- [Homelab MCP](runbooks/homelab-mcp.md)
- [Homelab operations MCP](runbooks/homelab-ops.md)

### CI, releases and recovery

- [CI pipelines](runbooks/ci-pipelines.md)
- [Dedicated fleet CI SSH identity](runbooks/fleet-ci-identity.md)
- [Application CI](runbooks/application-ci.md)
- [Forgejo automation runtime](runbooks/forgejo-automation-runtime.md)
- [Forgejo organization teams](runbooks/forgejo-organization.md)
- [Local container registry operations](runbooks/local-registry.md)
- [Node supply](runbooks/node-supply.md)
- [Matrix releases](runbooks/matrix-release.md)
- [NixOS host deployment](runbooks/nixos-host-deployment.md)
- [Planned lab shutdown and startup](runbooks/lab-shutdown.md)
- [NixOS artifact publication](runbooks/nixos-publication.md)
- [GitHub release synchronization](runbooks/release-mirror.md)
- [Repository health monitor](runbooks/repo-monitor.md)
- [Forgejo deployment and disaster recovery](runbooks/forgejo-disaster-recovery.md)
- [Independent platform recovery](runbooks/sovereign-platform-recovery.md)
- [External backup and disaster recovery](runbooks/external-backup-recovery.md)
- [Short-lived Home Assistant CI credentials](runbooks/kubernetes-ci-credentials.md)

### Network and platform

- [Shared fleet inventory](runbooks/fleet-inventory.md)
- [Tofunix rendering](runbooks/tofunix.md): typed switch and Cloudflare configuration, generated outputs, and parity checks.
- [OPNsense configuration](runbooks/opnsense-configuration.md)
- [Read-only OPNsense access for agents](runbooks/opnsense-agent-access.md)
- [OPNsense BGP Proof](runbooks/opnsense-bgp-proof.md)
- [OPNsense Recovery](runbooks/opnsense-recovery.md)
- [NetBird management API for agents](runbooks/netbird.md)
- [Cloudflare Tunnel `homelab`](runbooks/cloudflare-tunnel.md)
- [Cloudflare Access](runbooks/cloudflare-access.md)
- [LAN gateway](runbooks/lan-gateway.md)
- [Network outage monitor](runbooks/network-monitor.md)
- [Host journal shipping](runbooks/host-log-shipping.md)
- [Prometheus memory](runbooks/prometheus-memory.md)
- [Prometheus local storage migration](runbooks/prometheus-storage.md)
- [homelab-04 Ethernet transmit hang](runbooks/homelab04-network.md)
- [homelab-05 Ethernet transmit hang](runbooks/homelab05-network.md)
- [Pod Security](runbooks/pod-security.md)
- [Secret handling](runbooks/secrets.md)
- [PostgreSQL Disaster Recovery](runbooks/postgres-disaster-recovery.md)
- [home-pc-01, the remote gaming desktop](runbooks/home-pc-01.md)
- [homelab-06, the future rack host](runbooks/homelab-06.md)
- [K3s secret encryption and audit logs](runbooks/k3s-secret-encryption.md)
- [NAS NFS access](runbooks/nfs-access.md)
- [Identity](runbooks/identity.md)
- [Rack UPS](runbooks/ups.md)
- [Outside-in uptime monitor](runbooks/uptime-monitor.md)

### Applications and devices

- [Home Assistant Configuration and UI Adoption Runbook](runbooks/home-assistant-configuration.md)
- [Home Assistant Automation Best Practices](runbooks/home-assistant-automation-best-practices.md)
- [Jarvis voice runbook](runbooks/jarvis-voice.md)
- [Kiosk display](runbooks/kiosk-display.md)
- [Poolhouse deployment](runbooks/poolhouse.md)
- [uwagent events key and grade refresh](runbooks/uwagent.md)
- [Roku Bulb Bridge Architecture](runbooks/roku-bridge-architecture.md)
- [Shared music mode](runbooks/shared-music-mode.md)
- [Soundbar EQ](runbooks/soundbar-eq.md)
- [Song timelines](runbooks/song-timeline.md)
- [Canvas cache and MCP server](runbooks/canvas.md)
- [Shared inference server](runbooks/inference.md)
- [GPU jobs](runbooks/gpu-jobs.md)
- [Sam's PC as a GPU node](runbooks/sams-pc.md)
- [GPU hub (friends' pool)](runbooks/gpu-hub.md)
- [Compute pool](runbooks/compute-pool.md)
- [GPU terminal notebook](runbooks/gpu-notebook.md)
- [Windows GPU lending](runbooks/gpu-hub-windows.md)
- [GPU reel renders](runbooks/reels.md)
- [Web analytics (Umami)](runbooks/analytics.md)
- [Vaultwarden password manager](runbooks/vaultwarden.md)
- [Atuin shell-history sync](runbooks/atuin.md)
- [AnkiBase study app](runbooks/ankibase.md)
- [Learning MCP server and card inbox](runbooks/learning.md)
- [Scrutiny drive health](runbooks/scrutiny.md)
- [Media download-chain credentials](runbooks/arr-credentials.md)
- [Lidarr queue hygiene](runbooks/arr-queue-hygiene.md)
- [Nightly beets tagging](runbooks/beets.md)
- [Media memory management](runbooks/media-memory.md)
- [Book downloads: Bookshelf, qBittorrent and Calibre](runbooks/books.md)
- [Bookshelf state backup and recovery](runbooks/bookshelf-recovery.md)
- [Game downloads and library](runbooks/games.md)
- [Offline library (Kiwix and maps)](runbooks/offline-library.md); for using it through a long outage, see the [doomsday guide](DOOMSDAY.md)
- [NAS game share](runbooks/nas-game-share.md)
- [pod-agent on the homelab](runbooks/pod-agent.md)
- [GPU pool Python SDK and MCP server](runbooks/gpu-sdk.md)
- [GPU job alerts on mobile](runbooks/gpu-pool-mobile.md)
- [Distributed GPU training](runbooks/gpu-training.md)
- [Private GPU workspaces](runbooks/gpu-workspace.md)
- [Jellyfin playback](runbooks/jellyfin-playback.md)
- [Karakeep and RomM](runbooks/karakeep-romm.md)
- [Moonlight controller input](runbooks/moonlight.md)
- [Outreach delivery](runbooks/outreach.md)
- [Spotify Connect on Music Assistant](runbooks/spotify-connect.md)

## Network references and code pitfalls

- [Switch port map](network/switch-port-map.md): physical connections.
- [Outbound NAT](network/opnsense-nat.md): mode prerequisite and reconciled rules.
- [Nix heredoc indentation](gotchas/nix-heredoc-indentation.md): runtime Python indentation failures.
- [Govee LAN control](gotchas/govee-lan-control.md): device protocol observations.

## Architecture and historical records

- [Music-to-light project plan](architecture/music-to-light.md) tracks AI choreography, song analysis and physical playback.

- `docs/research/`: dated investigations and acceptance evidence, including [pod-agent release history](research/2026-10-07-pod-agent-release-history.md).
- [Persistent agent RFC](research/2026-10-22-persistent-agent-pi-workers-rfc.md) and [audit](research/2026-10-22-persistent-agent-audit.md): retired on 2026-12-27, not to be implemented.
- `docs/agent-tasks/`: point-in-time acceptance records and reviews.

Historical records can contain superseded paths, commands, approvals and proposed
work. They do not override current source, the operating contract or runbooks.
Retrieve removed obsolete guidance from Git history when investigating an old incident.
