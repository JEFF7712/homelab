{
  config,
  lib,
  fleetInventory,
  ...
}:
let
  sshKeys = import ./fleet-ssh-keys.nix;
  # Legacy deployment access is root-equivalent through passwordless sudo.
  # Keep its network origin limited independently of operator workstation keys.
  deploySources = [
    fleetInventory.hosts.homelab-04.address
    fleetInventory.hosts.nas-01.address
  ];
  # Only this host runs the trusted deploy tier. Docker bridge sources are
  # visible for self-deployment; remote targets see the host's LAN address.
  ciDeploySources = [
    fleetInventory.hosts.homelab-04.address
  ]
  ++ lib.optionals (config.networking.hostName == "homelab-04") (
    map (octet: "172.${toString octet}.0.0/16") (lib.range 17 30)
  );
  # The agent workspace VM (agent-rupan, 172.31.10.2 behind homelab-04) gets a
  # read-only observer login, never root. Sources observed in sshd journals on
  # 2026-11-16: homelab-04 sees the VM's own address; every other host sees
  # homelab-04's masqueraded LAN address.
  inherit (sshKeys)
    observerKey
    observerKey2
    observerKey3
    laptopObserverKey
    ;
  observerSources =
    if config.networking.hostName == "homelab-04" then
      [ "172.31.10.2" ]
    else
      [ fleetInventory.hosts.homelab-04.address ];
  # agent-rupan2, 172.31.10.10 behind homelab-05, by the same rule.
  observerSources2 =
    if config.networking.hostName == "homelab-05" then
      [ "172.31.10.10" ]
    else
      [ fleetInventory.hosts.homelab-05.address ];
  # agent-rupan3, a NetBird peer on homelab-06: the routing peer sees its mesh
  # address and masquerades it to every other host.
  observerSources3 =
    if config.networking.hostName == "adguard-netbird-01" then
      [ "100.94.219.189" ]
    else
      [ fleetInventory.hosts.adguard-netbird-01.address ];
  # Operator workstation sessions (`just doctor --live`, interactive agents on
  # laptop-nixos) use a separate read-only observer key bounded to client/VPN
  # subnets rather than falling back to passwordless wheel access.
  # NetBird peers arrive directly as 100.64.0.0/10 on adguard-netbird-01 and are
  # masqueraded by adguard-netbird-01 (10.0.30.10) to the rest of the fleet.
  laptopObserverSources = [
    fleetInventory.networks.management.cidr
    fleetInventory.networks.clients.cidr
    "100.64.0.0/10"
  ]
  ++ lib.optionals (config.networking.hostName != "adguard-netbird-01") [
    fleetInventory.hosts.adguard-netbird-01.address
  ];
in
{
  imports = [
    ./mcp-host-reader.nix
    ./host-secrets.nix
    ./scrutiny.nix
  ];

  options.homelab.base = {
    tmpfsSize = lib.mkOption {
      type = lib.types.str;
      default = "4G";
      description = "Size of the tmpfs root filesystem. adguard-netbird-01 overrides to 2G.";
    };
  };

  config = {
    sops.secrets.ci-fleet-deploy-key = lib.mkIf (config.networking.hostName == "homelab-04") {
      sopsFile = ../../secrets/ci-fleet-deploy.sops.json;
      format = "json";
      key = "private_key";
      mode = "0400";
      owner = "root";
      group = "root";
    };

    boot.loader.grub.configurationLimit = lib.mkDefault 10;
    boot.loader.systemd-boot.configurationLimit = lib.mkDefault 10;

    hardware.enableRedistributableFirmware = lib.mkDefault true;
    time.timeZone = lib.mkDefault "America/Chicago";

    networking.useNetworkd = lib.mkDefault true;
    networking.nftables.enable = lib.mkDefault true;

    fileSystems."/" = {
      device = "none";
      fsType = "tmpfs";
      options = [
        "defaults"
        "mode=755"
        "size=${config.homelab.base.tmpfsSize}"
      ];
    };
    fileSystems."/persist".neededForBoot = lib.mkDefault true;

    # Age out unused /tmp and /var/tmp contents daily. / is a small tmpfs and
    # a forgotten multi-GB build checkout in /tmp (2026-10-09 homelab-04)
    # otherwise counts against kubelet ephemeral-storage until reboot.
    # The upstream service unit already ships in the base set; only the
    # timer is defined here (same daily schedule as upstream).
    systemd.timers.systemd-tmpfiles-clean = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "15min";
        OnUnitActiveSec = "1d";
      };
    };

    services.openssh = {
      enable = true;
      openFirewall = false;
      hostKeys = [
        {
          path = "/persist/etc/ssh/ssh_host_ed25519_key";
          type = "ed25519";
        }
        {
          bits = 4096;
          path = "/persist/etc/ssh/ssh_host_rsa_key";
          type = "rsa";
        }
      ];
      settings = {
        KbdInteractiveAuthentication = false;
        PasswordAuthentication = false;
        PermitRootLogin = "no";
      };
    };

    users = {
      mutableUsers = false;
      users.rupan = {
        isNormalUser = true;
        extraGroups = [ "wheel" ];
        openssh.authorizedKeys.keys = sshKeys.operatorKeys ++ [
          ''restrict,from="${lib.concatStringsSep "," ciDeploySources}" ${lib.fileContents ../../config/ci/fleet-deploy.pub}''
          ''restrict,from="${lib.concatStringsSep "," deploySources}" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFWt07ttKX2X+E5CbwL4To1AuwuwuIaKWUePIrAwGrK0 homelab-nas-deploy''
        ];
      };
      # Unprivileged and read-only: no wheel, no sudo rule, no group with
      # write or device access. systemd-journal lets journalctl read every
      # unit's logs; unit states, df and file listings need no group. Its own
      # primary group keeps it out of `users`, which owns shared NAS data.
      # The home lives on the tmpfs root and is recreated at boot.
      groups.agent-observer = { };
      users.agent-observer = {
        isNormalUser = true;
        group = "agent-observer";
        extraGroups = [ "systemd-journal" ];
        openssh.authorizedKeys.keys = [
          ''restrict,pty,from="${lib.concatStringsSep "," observerSources}" ${observerKey}''
          ''restrict,pty,from="${lib.concatStringsSep "," observerSources2}" ${observerKey2}''
          ''restrict,pty,from="${lib.concatStringsSep "," observerSources3}" ${observerKey3}''
          ''restrict,pty,from="${lib.concatStringsSep "," laptopObserverSources}" ${laptopObserverKey}''
        ];
      };
    };
    security.sudo.wheelNeedsPassword = false;

    services.smartd = {
      enable = true;
      autodetect = true;
    };

    nix = {
      gc = {
        automatic = true;
        dates = "weekly";
        options = "--delete-older-than 30d";
      };
      settings = {
        auto-optimise-store = true;
        experimental-features = [
          "nix-command"
          "flakes"
        ];
        extra-substituters = [
          "http://${fleetInventory.hosts.nas-01.address}:8090"
        ];
        extra-trusted-public-keys = [
          "homelab-niks3-1:LXFpoJ6mA2PYYca5dMeXCu+I2Qqt6i8WeOlh5qTUhec="
        ];
        trusted-users = [
          "root"
          "@wheel"
        ];
      };
    };

    zramSwap = {
      enable = true;
      memoryPercent = 25;
    };

    system.stateVersion = "26.05";
  };
}
