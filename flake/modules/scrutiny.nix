# Scrutiny drive-health history (docs/runbooks/scrutiny.md). Every fleet host
# runs the collector, which reads SMART data daily and posts it to the hub on
# homelab-01 over the infrastructure VLAN. The hub keeps its InfluxDB on
# localhost; only the web/API port is reachable, and only from the
# infrastructure network and pods (cloudflared serves scrutiny.rupan.dev
# behind owner-only Access). Scrutiny keeps the trends; Prometheus alerts come
# from the smartctl exporter, which also runs on every host: while only nas-01
# had it, homelab-04's SSD passed its rated life unnoticed (2026-12-24).
{
  config,
  lib,
  pkgs,
  fleetInventory,
  ...
}:
let
  cfg = config.homelab.scrutiny;
  hubHost = "homelab-01";
  isHub = config.networking.hostName == hubHost;
in
{
  options.homelab.scrutiny = {
    port = lib.mkOption {
      type = lib.types.port;
      default = 8080;
      description = "Port of the Scrutiny web UI and collector API on the hub.";
    };
    endpoint = lib.mkOption {
      type = lib.types.str;
      default = "http://${fleetInventory.hosts.${hubHost}.address}:${toString cfg.port}";
      readOnly = true;
      description = "Hub API endpoint the collectors post to.";
    };
  };

  config = lib.mkMerge [
    {
      services.scrutiny.collector = {
        enable = true;
        settings = {
          api.endpoint = cfg.endpoint;
          host.id = config.networking.hostName;
        };
      };
      # The collector must never queue behind a down hub; the daily timer
      # (Persistent) retries the next day.
      systemd.services.scrutiny-collector.serviceConfig.TimeoutStartSec = "10min";

      services.prometheus.exporters.smartctl = {
        enable = true;
        port = 9633;
        listenAddress = "0.0.0.0";
        maxInterval = "10m";
      };
      # The module grants NVMe access through udev when the device appears, so
      # a host that gains the exporter without a reboot needs it here.
      systemd.services.prometheus-smartctl-exporter.serviceConfig.ExecStartPre =
        "+${pkgs.writeShellScript "smartctl-exporter-nvme-access" ''
          for device in /dev/nvme[0-9]; do
            [ -e "$device" ] || continue
            ${pkgs.acl}/bin/setfacl -m g:smartctl-exporter-access:rw "$device"
          done
        ''}";
      networking.firewall.extraInputRules = lib.mkAfter ''
        ip saddr { ${fleetInventory.networks.infrastructure.cidr}, 10.42.0.0/16 } tcp dport 9633 accept
      '';
    }
    (lib.mkIf isHub {
      services.scrutiny = {
        enable = true;
        settings.web = {
          listen = {
            host = "0.0.0.0";
            inherit (cfg) port;
          };
          influxdb.host = "127.0.0.1";
        };
      };
      services.influxdb2.settings.http-bind-address = "127.0.0.1:8086";

      systemd.services.scrutiny.serviceConfig.MemoryMax = "256M";
      systemd.services.influxdb2.serviceConfig = {
        MemoryHigh = "384M";
        MemoryMax = "768M";
      };

      networking.firewall.extraInputRules = ''
        ip saddr { ${fleetInventory.networks.infrastructure.cidr}, 10.42.0.0/16 } tcp dport ${toString cfg.port} accept
      '';

      # / is tmpfs on the k3s nodes; keep the history and Scrutiny's device
      # database across reboots. DynamicUser keeps state under /var/lib/private.
      environment.persistence."/persist".directories = [
        "/var/lib/influxdb2"
        "/var/lib/private/scrutiny"
      ];
    })
  ];
}
