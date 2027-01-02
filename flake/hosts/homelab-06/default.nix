# Future rack host, for now at another house and reached over NetBird. Not an
# inventory host until it moves: it has no LAN address, DHCP lease or firewall
# alias. Disk and persistence match the LAN fleet, so the move needs no
# reinstall. Deployed by deploy-homelab-06 (docs/runbooks/homelab-06.md).
{ pkgs, ... }:
{
  imports = [
    ./hardware-configuration.nix
    ../../modules/disko-single-disk.nix
    ../../modules/host-secrets.nix
    ../../modules/remote-host-access.nix
    ../../modules/agent-workspaces.nix
    ../../modules/agent-workspace-network.nix
  ];

  networking.hostName = "homelab-06";
  homelab.disk.device = "/dev/disk/by-id/nvme-Samsung_SSD_980_PRO_500GB_S5NYNG0R803348D";

  boot.loader.systemd-boot = {
    enable = true;
    configurationLimit = 10;
  };
  boot.loader.efi.canTouchEfiVariables = true;
  hardware.enableRedistributableFirmware = true;
  time.timeZone = "America/Chicago";

  fileSystems."/" = {
    device = "none";
    fsType = "tmpfs";
    options = [
      "defaults"
      "mode=755"
      "size=4G"
    ];
  };
  fileSystems."/persist".neededForBoot = true;
  environment.persistence."/persist" = {
    hideMounts = true;
    directories = [
      "/var/lib/netbird"
      "/var/lib/nixos"
      "/var/lib/systemd"
    ];
    files = [ "/etc/machine-id" ];
  };

  networking.useNetworkd = true;
  networking.nftables.enable = true;
  # Same I219-V as homelab-05, whose transmit queue hung on 2026-10-16.
  systemd.network.links."10-onboard-ethernet" = {
    matchConfig = {
      Path = "pci-0000:00:1f.6";
      Driver = "e1000e";
    };
    linkConfig = {
      Name = "enp0s31f6";
      TCPSegmentationOffload = false;
      TCP6SegmentationOffload = false;
      GenericSegmentationOffload = false;
    };
    extraConfig = ''
      [EnergyEfficientEthernet]
      Enable=no
    '';
  };

  services.openssh.hostKeys = [
    {
      path = "/persist/etc/ssh/ssh_host_ed25519_key";
      type = "ed25519";
    }
  ];
  services.netbird.clients.default = {
    name = "netbird";
    port = 51820;
    interface = "wt0";
    autoStart = true;
  };

  # Rupan's third agent VM (docs/runbooks/agent-workspaces.md). It gets only the
  # public internet from here: the guest is its own NetBird peer, so homelab
  # access follows that peer's policies and this host needs none itself.
  services.agent-workspaces = {
    enable = true;
    aggregateCpuPercent = 1200;
    aggregateMemoryMaxMiB = 23552;
  };
  environment.etc."agent-workspaces/rupan3.xml".source =
    ../../../config/agent-workspaces/rupan3-nixos.xml;
  services.agent-workspace-network = {
    enable = true;
    recoveryManifest = {
      schema_version = 1;
      workspaces = [
        {
          id = "rupan3";
          enabled = true;
          host = "homelab-06";
          network = {
            segment = "172.31.10.12/30";
            address = "172.31.10.14/30";
            gateway = "172.31.10.13";
            bridge = "aw-rupan3-br";
            tap = "aw-rupan3-tap";
            mac = "02:00:00:10:00:0e";
            uplink = "enp0s31f6";
            ha_api = null;
            dns = [ "1.1.1.1" ];
            ntp = [ ];
            # laptop-nixos. SSH through this host as a jump needs no grant.
            ingress_sources = [ "100.94.191.33/32" ];
          };
        }
      ];
    };
  };

  # Nobody is at the keyboard: reset on hangs and never sleep.
  boot.kernel.sysctl = {
    "kernel.softlockup_panic" = 1;
    "kernel.hardlockup_panic" = 1;
    "kernel.panic" = 10;
  };
  systemd.settings.Manager = {
    RuntimeWatchdogSec = "30s";
    RebootWatchdogSec = "5min";
  };
  systemd.targets = {
    sleep.enable = false;
    suspend.enable = false;
    hibernate.enable = false;
    hybrid-sleep.enable = false;
    suspend-then-hibernate.enable = false;
  };

  users.mutableUsers = false;
  users.users.rupan = {
    isNormalUser = true;
    extraGroups = [ "wheel" ];
  };

  services.smartd.enable = true;
  zramSwap = {
    enable = true;
    memoryPercent = 25;
  };
  environment.systemPackages = with pkgs; [
    ethtool
    git
    htop
    nvme-cli
    pciutils
    smartmontools
  ];

  nix.settings = {
    auto-optimise-store = true;
    experimental-features = [
      "nix-command"
      "flakes"
    ];
  };
  nix.gc = {
    automatic = true;
    dates = "weekly";
    options = "--delete-older-than 30d";
  };

  system.stateVersion = "26.05";
}
