# goops server

Join from Minecraft Java Edition at `mc.rupan.dev` using the default port.
The multiplayer list displays the MOTD from `server.properties`. Players
choose their own saved server name. Flux restarts the server when this
configuration changes.

## Server and storage

The server runs Fabric with Fabric API, Lithium, FerriteCore and Chunky.
They are server-side only, so unmodified Java clients still join. `install.py`
pins every download by SHA-256 and replaces `/data/mods` on each start. The
Fabric launcher fetches the vanilla jar and its libraries into `/data` on
first boot.

The live world is on the `world-nvme` local volume at
`homelab-01:/persist/minecraft`. The original NFS `world` claim stays mounted
at `/backup`. An empty NVMe volume is seeded from it on startup. Every six hours
`game.py` turns autosave off, flushes, mirrors `world/` and the JSON lists into
`/backup`, then turns autosave back on. It skips 00:00-02:30 CST. The NAS
snapshots that claim (48 hourly, 30 daily, 12 monthly). `backup-complete`
holds the time of the last finished copy. To restore, scale the deployment to
zero, empty `/persist/minecraft` and start it again.

To start a new world, change `WORLD` in `world.py`. The next start renames the
old world to `world-before-<id>` on both volumes and generates a random seed.
The allowlist stays. Delete old copies by hand when nobody wants them.

On the first start of a world `game.py` asks Chunky to pregenerate a circle with a
3,000-block radius around spawn. It pauses while players are online and resumes
after restarts. `.pregen-done` in the world volume marks completion. Empty-server
pausing is disabled because it stalls pregeneration.

## Bedrock Edition

Bedrock players add `edu-assessment.tun.ply.gg` with port 19132. The `bridge`
container runs ViaProxy with Geyser as its plugin. Geyser speaks Java 26.3 and
ViaProxy translates that to the server's 26.4.1. Once Geyser supports the
server's Java version, replace the container with the Geyser Fabric mod. A bridge
crash does not affect Java players. Bedrock clients update themselves, so a
Bedrock release can lock those players out until the Geyser pin is raised.

Floodgate accepts Xbox sign-ins in place of a Java account. Geyser encrypts the
identity with `/data/config/floodgate/key.pem`. Anyone holding that key can join
as any player. It is generated on first start and is not in the backup.
Bedrock names start with a dot, replace spaces with underscores and are cut to
16 characters. Chat signing is not enforced because Bedrock players have no key.

Bedrock uses NetherNet. Geyser registers with Playit's signaling service using
the token in `minecraft-playit-bedrock`, and the existing Playit agent carries
the UDP traffic to port 19132. If Playit reallocates the tunnel, update
`geyser.yml`, the token and the join page. Check
`kubectl -n minecraft logs deploy/minecraft -c bridge` for "Registered with the
external signaling service". The outage worker checks the Java route only.

Approving a Bedrock request needs the Xbox ID. The server learns it from any
join attempt since its last start, including refused ones, and otherwise asks
the GeyserMC API, which only knows players it has seen before. If approval
reports an unknown Xbox ID, have the friend try to join once and approve again.

## Join requests

The public form at https://mc.rupan.dev uses a separate Deployment without
world access. Cloudflare Access protects https://mc-requests.rupan.dev
with the owner wildcard policy. The private port accepts only tunnel traffic.
Approve looks up the Java account, writes its UUID into `whitelist.json`
and sends `whitelist reload`. Vanilla `whitelist add` repeated that lookup on
the game thread and stalled the server for about five seconds. Reject clears a request without changing access.
Confirm the username with your friend before approving. The checked-in
whitelist seeds new volumes only. The active list lives on the world claim.
The game service accepts status and allowlist calls from the join pod only.

The goops-mail worker in observability polls the internal notification
port every 30 seconds. It emails the owner via Resend and marks delivered
requests on the persistent queue. Bursts are batched for five minutes.
The worker reuses the existing alert sender secret within observability.
Check `kubectl -n observability logs deploy/goops-mail` for delivery failures.

The same worker checks the server from outside every minute. It resolves the
public SRV record over DNS-over-HTTPS and sends a Java status ping through
Playit. It also fetches `https://mc.rupan.dev/status`. After five consecutive
failed checks it emails the owner once, and again on recovery. Short restarts
during deploys stay quiet. This does not depend on the home-pc-01 Gatus
monitor. Playit resets connections whose handshake names any host other than
its tunnel hostname. Clients send that hostname after the SRV lookup, so
probes must send it as well.

The private inbox shows TPS, tick time, p95 tick time, container memory and
pregeneration progress from a console `tick query` every 10 seconds. These
responses are left out of the console log. The public status omits them.

The public status panel refreshes every 15 seconds and displays online
names, player count and time since the game process started. The leaderboard
uses vanilla statistics and completed non-recipe advancements under
`world/players` for allowlisted profiles with saved stats. The 64 × 64
`icon.png.b64` is shared between the status panel and the game server.

Cloudflare DNS proxies the web CNAME to the homelab tunnel. Keep the DNS-only
SRV record at `_minecraft._tcp.mc.rupan.dev` pointing directly to
`stalling-cornwall.tun.ply.gg` port 39673 with priority 1 and weight 1.
If Playit reallocates the tunnel, update the SRV target and port and verify a
Java status request. The Playit agent forwards to 127.0.0.1 port 25565.

## Link previews

The join page serves a 1200 × 630 PNG of the pixel landscape for Open Graph
and large Twitter cards. Use a new versioned filename when replacing the
artwork so cached previews can pick up the new image.

Flux excludes PNG files from source archives. Store the preview as Base64
text in the ConfigMap and decode it when serving the image.
