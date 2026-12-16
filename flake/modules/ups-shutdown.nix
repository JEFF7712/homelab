{
  config,
  lib,
  pkgs,
  fleetInventory,
  ...
}:
let
  host = config.networking.hostName;
  nas = fleetInventory.hosts.nas-01.address;
  backup = host == "adguard-netbird-01";
  compute = lib.elem host [
    "homelab-01"
    "homelab-02"
    "homelab-03"
  ];
  hostKeys = {
    adguard-netbird-01 = "AAAAC3NzaC1lZDI1NTE5AAAAILljH4QOiAAugeFZwc5pMjB3Lj6fwiiDNA81OIaAgqkR";
    homelab-01 = "AAAAC3NzaC1lZDI1NTE5AAAAIORsIz/OxVGnwGCaVTCpA3hGNHQCpFMxOS4qoQ9tsS3m";
    homelab-02 = "AAAAC3NzaC1lZDI1NTE5AAAAIMdBycmzrCPvWWuHJoySTJNaA2Jm9Tl8K18xaE6PZiuu";
    homelab-03 = "AAAAC3NzaC1lZDI1NTE5AAAAIPaLKiJo7dbQnkXx8xDwng/5sPWFY/hSyrugmH+BMXyC";
  };
  # Wake-on-LAN targets on VLAN 30, verified from each host's primary interface.
  computeMacs = [
    "18:60:24:28:7d:1a" # homelab-01
    "00:50:ac:93:01:b0" # homelab-02
    "00:50:ac:93:02:d6" # homelab-03
  ];
  nasKnownHost = pkgs.writeText "nas-ups-known-hosts" ''
    ${nas} ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILmHU+GOXCzFU9I9gbkcDROg0SZSk0ZfLbrQ4LpV8g/C
  '';
  scripts = pkgs.runCommandLocal "rack-ups-shutdown-scripts" { } ''
    mkdir -p "$out"
    cp ${./ups_shutdown.py} "$out/ups_shutdown.py"
    cp ${./ups_shutdown_dry_run.py} "$out/ups_shutdown_dry_run.py"
  '';
  command = "${pkgs.python3}/bin/python3 ${scripts}/ups_shutdown.py";
  systemctl = "${config.systemd.package}/bin/systemctl";
  sshClient = pkgs.writeShellScript "rack-ups-ssh" ''
    exec ${pkgs.openssh}/bin/ssh -nT -F /dev/null -o BatchMode=yes -o ConnectTimeout=4 \
      -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${nasKnownHost} \
      -o GlobalKnownHostsFile=/dev/null -o HostKeyAlgorithms=ssh-ed25519 \
      -o IdentitiesOnly=yes -i /persist/etc/ssh/ssh_host_ed25519_key \
      rack-ups@${nas} "$@"
  '';
  sandbox = {
    NoNewPrivileges = true;
    ProtectSystem = "strict";
    ProtectHome = true;
    PrivateDevices = true;
    RestrictAddressFamilies = [
      "AF_INET"
      "AF_INET6"
      "AF_UNIX"
      "AF_NETLINK"
    ];
  };
  restart = {
    Restart = "on-failure";
    RestartSec = "5s";
  };
in
{
  config = lib.mkMerge [
    (lib.mkIf (host == "nas-01") {
      users.groups.rack-ups = { };
      users.users.rack-ups = {
        isSystemUser = true;
        group = "rack-ups";
        shell = pkgs.runtimeShellPackage;
        openssh.authorizedKeys.keys = lib.mapAttrsToList (
          name: key:
          ''restrict,from="${
            fleetInventory.hosts.${name}.address
          }",command="${command} reply ${name}" ssh-ed25519 ${key}''
        ) hostKeys;
      };
      systemd.tmpfiles.rules = [
        "d /run/rack-ups-shutdown 0755 root root -"
        "d /run/rack-ups-shutdown/acks 0755 rack-ups rack-ups -"
      ];
      systemd.services.rack-ups-shutdown = {
        description = "Coordinate graceful rack shutdown on UPS battery";
        wantedBy = [ "multi-user.target" ];
        after = [
          "upsd.service"
          "upsdrv.service"
          "systemd-tmpfiles-setup.service"
        ];
        serviceConfig =
          sandbox
          // restart
          // {
            ExecStart = "${command} controller ${config.power.ups.package}/bin/upsc ${systemctl} ${pkgs.iproute2}/bin/ss ${lib.escapeShellArgs computeMacs}";
            ReadWritePaths = [ "/run/rack-ups-shutdown" ];
            IPAddressDeny = "any";
            IPAddressAllow = [
              "localhost"
              "255.255.255.255"
            ];
          };
      };
    })
    (lib.mkIf (compute || backup) {
      systemd.tmpfiles.rules = [ "d /run/rack-ups-client 0700 root root -" ];
      systemd.services.rack-ups-client = {
        description = "React locally to the authenticated rack UPS status";
        wantedBy = [ "multi-user.target" ];
        after = [
          "network-online.target"
          "systemd-tmpfiles-setup.service"
        ]
        ++ lib.optional compute "rack-ups-client-ack.service";
        wants = [ "network-online.target" ];
        serviceConfig =
          sandbox
          // restart
          // {
            ExecStart = "${command} client ${sshClient} ${systemctl} ${config.systemd.package}/bin/busctl ${
              if backup then "backup" else "compute"
            }";
            ReadWritePaths = [ "/run/rack-ups-client" ];
            IPAddressDeny = "any";
            IPAddressAllow = nas;
          };
      };
    })
    (lib.mkIf compute {
      services.k3s.gracefulNodeShutdown = {
        enable = true;
        shutdownGracePeriod = "32m";
        shutdownGracePeriodCriticalPods = "2m";
      };
      services.logind.settings.Login.InhibitDelayMaxSec = "32min";
      # The NAS wakes compute hosts after an outage; the NIC must arm before poweroff.
      systemd.services.rack-ups-wake-on-lan = {
        description = "Arm Wake-on-LAN for UPS outage recovery";
        wantedBy = [ "multi-user.target" ];
        after = [ "network-online.target" ];
        wants = [ "network-online.target" ];
        serviceConfig = {
          Type = "oneshot";
          RemainAfterExit = true;
          # A NIC without WoL support must not fail the unit and the deploy.
          ExecStart = "-${pkgs.ethtool}/bin/ethtool -s ${config.homelab.k3s.primaryInterface} wol g";
        };
      };
      systemd.services.rack-ups-client-ack = {
        description = "Confirm that Kubernetes and its storage clients have stopped";
        wantedBy = [ "multi-user.target" ];
        after = [ "network-online.target" ];
        # Reverse order on shutdown keeps the network up after k3s exits.
        before = [ "k3s.service" ];
        serviceConfig = sandbox // {
          Type = "oneshot";
          RemainAfterExit = true;
          ExecStart = "${pkgs.coreutils}/bin/true";
          ExecStop = "${command} ack ${sshClient} ${systemctl}";
          TimeoutStopSec = "40s";
          IPAddressDeny = "any";
          IPAddressAllow = nas;
        };
      };
    })
  ];
}
