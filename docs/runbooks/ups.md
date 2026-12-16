# Rack UPS

`nas-01` reads the APC Back-UPS XS 1500M over USB using NUT's
`usbhid-ups` driver. The NUT data server listens on `127.0.0.1:3493`.
The NUT exporter uses the NAS metrics network allowlist. Prometheus
scrapes it under `job="nas-01-ups"`.

From the NAS, run `upsc apc@127.0.0.1` to read status, charge, estimated
runtime, load, and other values the UPS reports. In Prometheus, check
`network_ups_tools_battery_runtime{job="nas-01-ups"}` and
`network_ups_tools_ups_status{job="nas-01-ups"}`. The exporter serves UPS
readings at `/ups_metrics` and process metrics at `/metrics`.
On utility power expect an `OL` status token. A controlled test that briefly
disconnects utility input to the UPS should show `OB`, then `OL` after
utility power returns. Record the load and runtime estimate under the rack's
normal load and verify the switch stays reachable on battery power.

## Power and cost

The Grafana dashboard [Rack UPS Power & Cost](https://grafana.rupan.dev/d/homelab-ups-energy)
estimates output watts from the APC's reported load percentage and 900 W
rating. The estimate covers equipment powered by the UPS. It excludes UPS
conversion losses, battery charging, and equipment powered separately.
Use a wall-side energy meter to measure actual consumption at the outlet.

The 30-day projection uses the average of the available samples from the
past 24 hours. The default rate is $0.18433/kWh for MGE Rg-1, the sum of
$0.06255/kWh distribution and $0.12178/kWh electricity service, verified
December 5, 2026. Edit the dashboard rate for a different flat tariff.
The projection excludes fixed charges, taxes, and bill adjustments. The
dashboard uses Prometheus's existing seven days of history.
[MGE residential rates](https://www.mge.com/my-account/rates/electric-rates/residential-electric-rates)

## Emergency shutdown

The `rack-ups-shutdown` controller on `nas-01` requests shutdown after
ten minutes of valid on-battery readings, or earlier if the UPS reports low
battery or no more than 30 minutes of runtime. The rack draws about 10% load
and the UPS estimates over an hour of runtime, so brief outages ride through
without any shutdown. A return to utility power clears the request.

Hosts that already requested poweroff finish their shutdown. Their outlets
never lose power, so BIOS AC-restore does not start them. Instead, when
utility power returns after a shutdown request, the controller broadcasts
Wake-on-LAN packets to homelab-01 through homelab-03 every 30 seconds for
40 minutes, which also reaches a host still draining when power returned.
`rack-ups-wake-on-lan` arms each compute NIC (`ethtool -s <nic> wol g`) at
boot. Wake-on-LAN must also be enabled in each host's BIOS; homelab-03 loses
its BIOS settings on power loss (see `HARDWARE.md`). A host that stays off
after an outage still needs a manual start.

`rack-ups-client` on homelab-01 through homelab-03 requests a graceful
kubelet and systemd shutdown. The kubelet can allow up to 30 minutes for
ordinary pods and two more minutes for critical pods. The shutdown hook
reports closure after k3s exits, container shims stop, and network filesystems
unmount. The AdGuard host stops its Immich backup timers and services and
resumes the previously active timers after authenticated utility status
returns. Its DNS and NetBird services stay up.

The NAS shuts down early only after all four clients acknowledge the
current outage and established NFS connections are gone. Homelab-04 and
homelab-05 keep their own power and their NFS connections count toward that
check. If confirmations are missing, the UPS low-battery flag or five minutes
of remaining runtime triggers the NAS fallback. The controller allows up to
15 seconds for clients to pick up a new emergency request. At one minute or
less it requests NAS poweroff immediately.

The clients use the NAS's pinned SSH host key and their existing SSH host
keys for authentication. The NAS account exposes a forced command bound to
each client's address and identity. This command reads fresh status and accepts
an acknowledgement for that client and the current outage. Host-key rotations
must update the pins in `flake/modules/ups-shutdown.nix`.

Read decisions with `journalctl -u rack-ups-shutdown` on the NAS and
`journalctl -u rack-ups-client -u rack-ups-client-ack` on the clients.
For a scoped rollout, use
`just ship --resume <main-sha> --deploy deploy-ups-compute,deploy-switch-runtime`.
These operations use the fleet deployer and target the three k3s clients,
then the AdGuard and NAS appliances.
Test shutdown ordering and restart in a maintenance window. The UPS continues
to manage its own outlets. After a controlled shutdown, check each host's
power state and start any hosts still off, beginning with the NAS.

### Dry run

The `rack-ups-shutdown-dry-run` service polls NUT on `nas-01` every five
seconds and records its decisions in the system journal. Read the events with
`journalctl -u rack-ups-shutdown-dry-run`. The service starts a ten-minute
grace period on battery and clears it when utility power returns. Low battery
or a reported runtime below five minutes skips the grace period. A lost or
ambiguous UPS reading restarts any pending timer when valid readings return.
After logging the proposed sequence, the service waits for utility power
before logging a new decision. The dry run only reads UPS data and writes logs.

To repeat the physical dry run without triggering host shutdown, stop the
`rack-ups-shutdown` controller while utility power is present. Confirm
utility status and wait 20 seconds for the last status to expire before
removing utility power. Start the controller again once utility power has
returned. Test UPS output cycling and AC-restore behavior separately.
