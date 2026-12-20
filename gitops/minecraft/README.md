# goops server

Join from Minecraft Java Edition at `mc.rupan.dev` using the default port.
The multiplayer list displays the MOTD from `server.properties`. Players
choose their own saved server name. Flux restarts the server when this
configuration changes. The world stays on the `world` claim.

Cloudflare DNS holds a DNS-only CNAME for `mc.rupan.dev` pointing to
`stalling-cornwall.tun.ply.gg`. The SRV record at
`_minecraft._tcp.mc.rupan.dev` points to that Playit hostname on port
39673 with priority 1 and weight 1. If the Playit allocation changes,
update both records and verify a Java status request through the new target.
The agent forwards to 127.0.0.1 on port 25565 inside the pod.
