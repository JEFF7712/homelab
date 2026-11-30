{
  config,
  fleetInventory,
  pkgs,
  ...
}:
let
  workspaces = config.services.agent-workspaces;
  reservedCpu = 1 + workspaces.aggregateCpuPercent / 100;
  # Typical concurrent CI (one validation and one operation) in the ci.slice
  # from woodpecker.nix, so GPU pods are not scheduled into CI memory.
  ciReservedMemoryMiB = 8192;
  reservedMemoryMiB = 2048 + workspaces.aggregateMemoryMaxMiB + ciReservedMemoryMiB;
in
{
  imports = [
    ./hardware-configuration.nix
    ../../modules/common-base.nix
    ../../modules/kubernetes-ci-credentials.nix
    ../../modules/disko-single-disk.nix
    ../../modules/k3s-server.nix
    ../../modules/kiosk.nix
    ../../modules/workshop-display.nix
    ../../modules/monero.nix
    ../../modules/persist-capacity.nix
    ../../modules/moonlight-client.nix
    ../../modules/nvidia.nix
    ../../modules/woodpecker.nix
    ../../modules/woodpecker-backup-source.nix
    ../../modules/approvals.nix
    ../../modules/merge-policy.nix
    ../../profiles/projectctl-pilot.nix
    ../../modules/platform-backup.nix
    ../../modules/repo-monitor.nix
    ../../modules/release-mirror.nix
    ../../modules/agent-workspaces.nix
    ../../modules/agent-workspace-network.nix
  ];

  networking.hostName = "homelab-04";

  # Bind i915 in initrd so it claims the Intel iGPU before simpledrm creates
  # a firmware-framebuffer card0. Otherwise the stale
  # pci-*-platform-simple-framebuffer.0-card by-path symlink survives the
  # handoff and containerd fails every i915 pod with
  # 'failed to mkdir ...: file exists' (jellyfin outage 2026-10-19).
  boot.initrd.kernelModules = [ "i915" ];

  homelab.kubernetesCiCredentials.client = true;

  # A boot service avoids restarting networkd and its dependent guests.
  systemd.services.onboard-ethernet-offloads = {
    description = "Disable segmentation offloads after the e1000e transmit hang";
    wantedBy = [ "multi-user.target" ];
    requires = [ "sys-subsystem-net-devices-enp0s31f6.device" ];
    after = [
      "local-fs.target"
      "sys-subsystem-net-devices-enp0s31f6.device"
    ];
    before = [
      "network-pre.target"
      "shutdown.target"
    ];
    conflicts = [ "shutdown.target" ];
    unitConfig = {
      DefaultDependencies = false;
      ConditionPathExists = "/sys/bus/pci/drivers/e1000e/0000:00:1f.6/net/enp0s31f6";
    };
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${pkgs.ethtool}/bin/ethtool -K enp0s31f6 tso off gso off";
    };
  };

  sops.defaultSopsFile = ../../../secrets/hosts/homelab-04.sops.yaml;
  sops.secrets.kiosk-ha-token.restartUnits = [ "workshop-display.service" ];

  security.rtkit.enable = true;
  services.pipewire = {
    enable = true;
    alsa.enable = true;
    alsa.support32Bit = true;
    pulse.enable = true;
  };

  homelab.workshopDisplay.enable = true;

  homelab.kiosk = {
    enable = true;
    compositor = "sway";
    frameWatchdog = true;
    drmDevice = "/dev/dri/card1";
    scaleFactor = "1.0";
    swayExtraConfig = ''
      # Keybinding: Mod4 (Super) + m toggles or launches moonlight-session
      bindsym Mod4+m exec ${pkgs.writeShellScript "toggle-moonlight" ''
        if ${pkgs.procps}/bin/pgrep -x moonlight >/dev/null 2>&1; then
          ${pkgs.procps}/bin/pkill -x moonlight
        else
          ${config.homelab.moonlight.sessionPackage}/bin/moonlight-session &
        fi
      ''}
    '';
  };

  homelab.moonlight = {
    enable = true;
    users = [
      "kiosk"
      "rupan"
    ];
    autostart = false;
  };

  homelab.woodpecker.enable = true;
  homelab.approvals.enable = true;
  homelab.mergePolicy.enable = true;
  homelab.platformBackup.enable = true;

  homelab.releaseMirror = {
    enable = true;
    repository = "JEFF7712/nix-agent";
    minimumVersion = "0.13.0";
  };

  # CI-driven mirror: the homelab GitHub branch carries GitHub-only commits,
  # so only ancestry of the Forgejo head is verified, not SHA equality.
  homelab.repoMonitor = {
    enable = true;
    # The approvals dashboard runs on this host (port 8020).
    approvalsUrl = "http://127.0.0.1:8020";
    specialMirrors = [
      {
        repository = "JEFF7712/homelab";
        githubRepository = "JEFF7712/homelab";
        defaultBranch = "main";
      }
    ];
  };

  # /persist is shared by Monero, CI, agent VMs and the Nix store; see
  # docs/runbooks/nixos-host-deployment.md (Disk capacity on homelab-04).
  homelab.persistCapacity.enable = true;

  homelab.monero.enable = true;
  homelab.monero.tor.enable = true;
  # The building's upstream router never forwards WAN 18080, so clearnet
  # inbound cannot arrive; peers reach the node through the onion listener.
  homelab.monero.openP2P = false;
  environment.persistence."/persist".directories = [ "/var/lib/tor" ];
  # monerod peaked at about 1 GiB, mostly reclaimable LMDB pages; the 8G
  # default left that room to CI. Tor runs in its own unit.
  homelab.monero.memoryHigh = "1536M";
  homelab.monero.memoryMax = "2G";

  # System partition (ESP is part1) holding the btrfs /persist subvolume.
  homelab.monero.ioDevice = "/dev/disk/by-id/nvme-PC_SN810_NVMe_WDC_1024GB_230907801780-part2";

  homelab.disk.device = "/dev/disk/by-id/nvme-PC_SN810_NVMe_WDC_1024GB_230907801780";

  homelab.k3s = {
    enable = true;
    role = "agent";
    primaryInterface = "enp0s31f6";
    nodeIp = fleetInventory.hosts.homelab-04.address;
    serverAddress = fleetInventory.k3sEndpoint;
    # The image filesystem is the shared 953 GiB /persist (Monero, agent
    # workspaces, Woodpecker), above 70% for reasons image GC cannot fix: the
    # kubelet owns only about 10 GiB of images. Start image GC at 95% (about
    # 48 GiB free), before the Nix store's 32 GiB min-free and the 15 GiB
    # imagefs eviction threshold (98.4%).
    imageGc = {
      highThreshold = 95;
      lowThreshold = 90;
    };
  };

  services.k3s.extraFlags = [
    "--kubelet-arg=system-reserved=cpu=${toString reservedCpu},memory=${toString reservedMemoryMiB}Mi"
    "--kubelet-arg=kube-reserved=cpu=500m,memory=1Gi"
  ];

  services.agent-workspaces = {
    enable = true;
    aggregateMemoryMaxMiB = 14336;
  };
  services.agent-workspace-network = {
    enable = true;
    # Rupan's personal VM is a full development environment: Forgejo Git and
    # API, the signed niks3 cache, Woodpecker and approvals, the Kubernetes API
    # (kubernetes_api below), and SSH to every fleet host, as
    # `just doctor --live` and `just ship` require.
    tcpEgress.rupan = [
      {
        address = fleetInventory.hosts.nas-01.address;
        ports = [
          22
          2222
          3000
          8090
        ];
      }
      {
        address = fleetInventory.hosts.homelab-04.address;
        ports = [
          22
          8000
          8020
        ];
      }
      {
        address =
          (builtins.head (
            builtins.filter (record: record.name == "OPNsense.internal") fleetInventory.dns.records
          )).address;
        ports = [ 443 ];
      }
      {
        # home-pc-01-ssh relay: read-only agent-observer access to the remote
        # desktop (docs/runbooks/home-pc-01.md).
        address = fleetInventory.hosts.adguard-netbird-01.address;
        ports = [ 2201 ];
      }
    ]
    ++
      map
        (name: {
          address = fleetInventory.hosts.${name}.address;
          ports = [ 22 ];
        })
        (
          builtins.filter (name: name != "nas-01" && name != "homelab-04") (
            builtins.attrNames fleetInventory.hosts
          )
        );
    recoveryManifest = {
      schema_version = 1;
      workspaces = [
        {
          id = "rupan";
          enabled = true;
          host = "homelab-04";
          network = {
            segment = "172.31.10.0/30";
            address = "172.31.10.2/30";
            gateway = "172.31.10.1";
            bridge = "aw-rupan-br";
            tap = "aw-rupan-tap";
            mac = "02:00:00:10:00:02";
            uplink = "enp0s31f6";
            ha_api = null;
            kubernetes_api = fleetInventory.hosts.${fleetInventory.bootstrapHost}.address;
            dns = [ "1.1.1.1" ];
            ntp = [ ];
            ingress_sources = [
              fleetInventory.networks.management.cidr
              fleetInventory.networks.clients.cidr
              "${fleetInventory.hosts.adguard-netbird-01.address}/32"
              "100.94.191.33/32"
            ];
          };
        }
        {
          id = "sam";
          enabled = true;
          host = "homelab-04";
          network = {
            segment = "172.31.10.4/30";
            address = "172.31.10.6/30";
            gateway = "172.31.10.5";
            bridge = "aw-sam-br";
            tap = "aw-sam-tap";
            mac = "02:00:00:10:00:06";
            uplink = "enp0s31f6";
            ha_api = null;
            kubernetes_api = fleetInventory.hosts.${fleetInventory.bootstrapHost}.address;
            dns = [ "1.1.1.1" ];
            ntp = [ ];
            ingress_sources = [
              fleetInventory.networks.management.cidr
              fleetInventory.networks.clients.cidr
              "${fleetInventory.hosts.adguard-netbird-01.address}/32"
              "100.94.191.33/32"
            ];
          };
        }
      ];
    };
  };
}
