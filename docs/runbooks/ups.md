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

Before enabling shutdown, measure the rack's usable runtime and confirm
which hosts and switches use battery-backed outlets. Stage shutdown so
k3s workloads and the AdGuard host's backup services finish before the NAS
stops NFS and shuts down. Keep homelab-04 and homelab-05 outside the
shutdown group. Test recovery with utility power returning both during and
after shutdown, including UPS output cycling and each host's AC-restore
behavior.
