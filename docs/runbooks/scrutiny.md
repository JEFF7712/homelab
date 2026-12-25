# Scrutiny

Drive-health history for every fleet disk at `https://scrutiny.rupan.dev`
(owner-only wildcard Access). Owned by `flake/modules/scrutiny.nix`, imported
for every fleet host through `flake/modules/common-base.nix`.

## Architecture

- **Hub:** the NixOS `services.scrutiny` web app on homelab-01, port 8080, with
  its InfluxDB 2 bound to `127.0.0.1:8086`. The nas-01 hub was rejected
  because nas-01 runs with about 1.5 GiB of free memory. Memory is capped
  (Scrutiny 256 MiB, InfluxDB 768 MiB). State persists in
  `/persist/var/lib/influxdb2` and `/persist/var/lib/private/scrutiny`.
- **Firewall:** 8080 accepts only the infrastructure VLAN (collectors) and the
  pod network (cloudflared through the `cloudflare/scrutiny` Service rendered
  from `inventory/service-manifests.nix`).
- **Collectors:** every host that imports `common-base.nix` (homelab-01..05,
  nas-01, adguard-netbird-01) runs `scrutiny-collector.service` daily
  (persistent timer), labelled with its hostname, posting to
  `http://10.0.30.11:8080`. home-pc-01 is NetBird-only and not covered.
- **Alerting:** Scrutiny has no Prometheus metrics and sends no notifications.
  The same module runs the smartctl exporter (port 9633) on every host, and the
  `Smart*` rules in `cluster-rules.yaml` alert on it, including
  `SmartNvmeWearHigh` above 80% of an SSD's rated life. Use Scrutiny for trends.

History is not backed up. Losing it costs only trend data; the next collector
run repopulates current values.

## Checks

```sh
ssh agent-observer@10.0.30.11 systemctl is-active scrutiny influxdb2
ssh agent-observer@10.0.30.20 systemctl status scrutiny-collector.service
curl -fsS http://10.0.30.11:8080/api/summary | jq '.data.summary | keys'
```

To collect immediately after a deploy, start the collector on each host
through a CI operation or the operator; the agent observer cannot start units.
Otherwise the daily timer fills the dashboard within 24 hours.
