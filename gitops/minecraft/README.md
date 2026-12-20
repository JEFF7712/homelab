# goops server

Join from Minecraft Java Edition at `mc.rupan.dev` using the default port.
The multiplayer list displays the MOTD from `server.properties`. Players
choose their own saved server name. Flux restarts the server when this
configuration changes. The world stays on the `world` claim.

## Join requests

The public form at https://mc.rupan.dev uses a separate Deployment without
world access. Cloudflare Access protects https://mc-requests.rupan.dev
with the owner wildcard policy. The private port accepts only tunnel traffic.
The requests volume stores the submitted names and submission times until
dismissed. The public form cannot prove account ownership. Confirm requests
with friends and resolve each Java name to its Mojang UUID before adding it
to `whitelist.json` through Git. Dismissing a request leaves access unchanged.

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
