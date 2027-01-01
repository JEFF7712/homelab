{ pkgs, fleetInventory, ... }:
let
  inherit (fleetInventory) hosts networks;
  switchManagementAddresses = [
    "10.0.10.2/32"
    "10.0.10.3/32"
  ];
in
{
  imports = [
    ./adguard-netbird/adguard.nix
    ./adguard-netbird/netbird.nix
    ./adguard-netbird/mosquitto.nix
    ./adguard-netbird/zigbee2mqtt.nix
    ./adguard-netbird/roku-bridge.nix
    ./adguard-netbird/ledfx-roku-bridge.nix
    ./adguard-netbird/backups.nix
  ];

  boot = {
    loader = {
      efi.canTouchEfiVariables = true;
      systemd-boot.enable = true;
    };
  };

  # Box firewall. Port owners live in the service modules:
  # adguard.nix (53, 3000, 9100 via node exporter below), netbird.nix (51820),
  # mosquitto.nix (1883), ledfx-roku-bridge.nix (9000/udp from homelab-05 and
  # nas-01, the two LedFx instances that stream music frames);
  # 22 is base SSH access.
  networking = {
    useDHCP = false;
    firewall = {
      enable = true;
      allowedUDPPorts = [ 51820 ];
      extraInputRules = ''
        # Easy Smart switches broadcast native management replies to a fixed port.
        ip saddr { 10.0.10.2, 10.0.10.3 } udp sport 29808 udp dport 29809 accept
        ip saddr ${networks.management.cidr} tcp dport { 22, 3000 } accept
        ip saddr ${networks.management.cidr} tcp dport 53 accept
        ip saddr ${networks.management.cidr} udp dport 53 accept
        ip saddr { ${hosts.homelab-04.address}, ${hosts.homelab-05.address}, ${hosts.nas-01.address} } tcp dport 22 accept
        ip saddr ${networks.infrastructure.cidr} tcp dport 53 accept
        ip saddr ${networks.infrastructure.cidr} udp dport 53 accept
        ip saddr { 10.0.20.120, ${hosts.homelab-01.address}, ${hosts.homelab-02.address}, ${hosts.homelab-03.address}, ${hosts.homelab-04.address}, ${hosts.homelab-05.address} } tcp dport 1883 accept
        ip saddr { ${hosts.homelab-05.address}, ${hosts.nas-01.address} } udp dport 9000 accept
        ip saddr ${networks.infrastructure.cidr} tcp dport 9100 accept
        iifname "wt0" tcp dport { 22, 53, 3000 } accept
        iifname "wt0" udp dport 53 accept
      '';
    };
  };

  systemd.network = {
    enable = true;
    netdevs."20-netbird-vlan".netdevConfig = {
      Kind = "vlan";
      Name = "netbird-vlan";
    };
    netdevs."20-netbird-vlan".vlanConfig.Id = 60;
    networks = {
      "30-infrastructure" = {
        matchConfig.Name = "enp1s0";
        networkConfig = {
          Address = fleetInventory.hostCIDRs.adguard-netbird-01;
          DNS = fleetInventory.networks.infrastructure.gateway;
          Gateway = fleetInventory.networks.infrastructure.gateway;
          VLAN = "netbird-vlan";
        };
        routes = [
          {
            Destination = "172.31.10.2/32";
            Gateway = fleetInventory.hosts.homelab-04.address;
          }
          {
            Destination = "172.31.10.6/32";
            Gateway = fleetInventory.hosts.homelab-04.address;
          }
          {
            Destination = "172.31.10.10/32";
            Gateway = fleetInventory.hosts.homelab-05.address;
          }
        ]
        ++ map (destination: {
          Destination = destination;
          Scope = "link";
          Table = 29808;
          PreferredSource = fleetInventory.hosts.adguard-netbird-01.address;
        }) switchManagementAddresses;
        # ESCP session traffic needs the direct L2 path; keep HTTP via VLAN 60.
        routingPolicyRules = map (destination: {
          To = destination;
          IPProtocol = "udp";
          DestinationPort = 29808;
          Table = 29808;
          # NetBird's main-table lookup has priority 105.
          Priority = 100;
        }) switchManagementAddresses;
        linkConfig.RequiredForOnline = "routable";
      };
      "60-netbird-policy" = {
        matchConfig.Name = "netbird-vlan";
        networkConfig.Address = "10.0.60.2/24";
        # Use the existing NetBird management permission for these two switches.
        # The infrastructure default gateway intentionally blocks VLAN 10.
        routes = map (destination: {
          Destination = destination;
          Gateway = fleetInventory.networks.netbird.gateway;
          PreferredSource = "10.0.60.2";
        }) switchManagementAddresses;
      };
    };
  };

  systemd.tmpfiles.rules = [
    "d /var/lib/private 0700 root root -"
    "d /persist/etc/ssh 0700 root root -"
    "d /persist/secrets 0700 root root -"
    "d /var/lib/node-exporter-textfile 0755 root root -"
  ];

  environment.persistence."/persist" = {
    hideMounts = true;
    directories = [
      "/var/lib/nixos"
      "/var/lib/systemd"
    ];
    files = [ "/etc/machine-id" ];
  };

  environment.systemPackages = with pkgs; [
    btrfs-progs
    cryptsetup
    curl
    ethtool
    tcpdump
  ];

  services.prometheus.exporters.node = {
    enable = true;
    port = 9100;
    listenAddress = "0.0.0.0";
    openFirewall = false;
    enabledCollectors = [
      "filesystem"
      "systemd"
      "textfile"
    ];
    extraFlags = [
      "--collector.systemd.unit-include=(adguardhome|netbird|roku-bridge|ledfx-roku-bridge|mosquitto|immich-external-backup.*)\\.(service|timer)"
      "--collector.textfile.directory=/var/lib/node-exporter-textfile"
    ];
  };
}
