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

## Coordinated shutdown

The `rack-ups-shutdown-dry-run` service polls NUT on `nas-01` every five
seconds and records its decisions in the system journal. Read the events with
`journalctl -u rack-ups-shutdown-dry-run`. The service starts a 60-second
grace period on battery and clears it when utility power returns. Low battery
or a reported runtime below five minutes skips the grace period. A lost or
ambiguous UPS reading restarts any pending timer when valid readings return.
After logging the proposed sequence, the service waits for utility power
before logging a new decision. The dry run only reads UPS data and writes logs.

Before enabling shutdown, measure the rack's usable runtime and confirm
which hosts and switches use battery-backed outlets. Stage shutdown so
k3s workloads and the AdGuard host's backup services finish before the NAS
stops NFS and shuts down. Keep homelab-04 and homelab-05 outside the
shutdown group. Test recovery with utility power returning both during and
after shutdown, including UPS output cycling and each host's AC-restore
behavior.
