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
  rupanDomain = builtins.readFile ../../../config/agent-workspaces/rupan-nixos.xml;
  rupanValue = pattern: builtins.head (builtins.match ".*<${pattern}>([0-9]+)</.*" rupanDomain);
  rupanVcpus = rupanValue "vcpu placement=\"static\"";
  rupanCpuQuota = rupanValue "global_quota";
in
{
  imports = [
    ./hardware-configuration.nix
    ./compute-pilot.nix
    ../../modules/common-base.nix
    ../../modules/kubernetes-ci-credentials.nix
    ../../modules/disko-single-disk.nix
    ../../modules/k3s-server.nix
    ../../modules/kiosk.nix
    ../../modules/workshop-display.nix
    ../../modules/persist-capacity.nix
    ../../modules/moonlight-client.nix
    ../../modules/nvidia.nix
    ../../modules/woodpecker.nix
    ../../modules/woodpecker-backup-source.nix
    ../../modules/approvals.nix
    ../../modules/merge-policy.nix
    ../../modules/platform-backup.nix
    ../../modules/repo-monitor.nix
    ../../modules/release-mirror.nix
    ../../modules/agent-workspaces.nix
    ../../modules/agent-workspace-backup.nix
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

  # The compute pilot uses local rootless Podman with the existing NVIDIA CDI
  # spec. Woodpecker keeps Docker and no Podman API socket is needed.
  virtualisation.podman.enable = true;
  virtualisation.podman.dns.openFirewall = false;
  systemd.sockets.podman.enable = false;
  systemd.user.sockets.podman.enable = false;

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

  # /persist is shared by CI, agent VMs and the Nix store; see
  # docs/runbooks/nixos-host-deployment.md (Disk capacity on homelab-04).
  homelab.persistCapacity.enable = true;

  homelab.disk.device = "/dev/disk/by-id/nvme-PC_SN810_NVMe_WDC_1024GB_230907801780";

  homelab.k3s = {
    enable = true;
    role = "agent";
    primaryInterface = "enp0s31f6";
    nodeIp = fleetInventory.hosts.homelab-04.address;
    serverAddress = fleetInventory.k3sEndpoint;
    # The image filesystem is the shared 953 GiB /persist (the stopped
    # Monero node's chain, agent workspaces, Woodpecker), above 70% for
    # reasons image GC cannot fix: the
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
    # Rupan's 6 CPUs plus Sam's 1, beside CI's 10 of the host's 20 threads.
    aggregateCpuPercent = 700;
  };
  systemd.services.agent-rupan-cpu = {
    description = "Apply the declared CPU allocation to the agent-rupan domain";
    wantedBy = [ "multi-user.target" ];
    requires = [ "agent-workspace-domains.service" ];
    after = [ "agent-workspace-domains.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    path = [
      config.virtualisation.libvirtd.package
      pkgs.gnused
    ];
    # The quota applies to the running guest. The vCPU count is fixed while it
    # runs and takes effect at the next cold start.
    script = ''
      set -euo pipefail
      export LC_ALL=C
      uuid=a73b5b41-f1b1-5719-a045-94a0fd2cce92
      test "$(virsh domuuid agent-rupan)" = "$uuid"
      virsh setvcpus "$uuid" ${rupanVcpus} --maximum --config
      virsh setvcpus "$uuid" ${rupanVcpus} --config
      virsh schedinfo "$uuid" --config --set global_quota=${rupanCpuQuota}
      if [ "$(virsh domstate "$uuid")" = running ]; then
        virsh schedinfo "$uuid" --live --set global_quota=${rupanCpuQuota}
      fi
      sed -i -E \
        -e 's|(<vcpu[^>]*>)[0-9]+(</vcpu>)|\1${rupanVcpus}\2|' \
        -e 's|(<global_quota>)[0-9]+(</global_quota>)|\1${rupanCpuQuota}\2|' \
        /persist/agent-workspaces/rupan/control/domain.xml
    '';
  };
  systemd.services.agent-rupan-disk = {
    description = "Grow the live agent-rupan system disk to 256 GiB";
    wantedBy = [ "multi-user.target" ];
    requires = [ "agent-workspace-domains.service" ];
    after = [ "agent-workspace-domains.service" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    path = [
      config.virtualisation.libvirtd.package
      pkgs.gawk
    ];
    script = ''
      set -euo pipefail
      export LC_ALL=C
      uuid=a73b5b41-f1b1-5719-a045-94a0fd2cce92
      disk=/persist/agent-workspaces/rupan/disks/nixos.qcow2
      target=$((256 * 1024**3))
      test "$(virsh domuuid agent-rupan)" = "$uuid"
      test "$(virsh domstate "$uuid")" = running
      test "$(virsh domblklist "$uuid" | awk '$1 == "vda" {print $2}')" = "$disk"
      capacity() {
        virsh domblkinfo "$uuid" "$disk" | awk '$1 == "Capacity:" {print $2}'
      }
      current=$(capacity)
      if [ "$current" -ge "$target" ]; then
        exit 0
      fi
      test "$current" -eq $((96 * 1024**3))
      virsh blockresize "$uuid" "$disk" "$((target / 1024))"
      test "$(capacity)" -eq "$target"
    '';
  };
  homelab.agentWorkspaceBackup.enable = true;
  services.agent-workspace-network = {
    enable = true;
    # Mosh data plane for the laptop's interactive agent sessions
    # (docs/runbooks/remote-agent-sessions.md). Bootstrap stays on TCP 22.
    udpIngressPorts.rupan = [ "60000-61000" ];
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
      {
        # Sam's gaming PC, wired then Wi-Fi: the `homelab` account that sets it
        # up as a GPU pool node. Reservations and the router rule are in
        # tofu/opnsense/inventory.nix.
        address = "10.0.20.135";
        ports = [ 22 ];
      }
      {
        address = "10.0.20.210";
        ports = [ 22 ];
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
    # Forgejo Git over SSH, with Sam's own key. Not the API: Sam opens and
    # merges pull requests in the browser.
    tcpEgress.sam = [
      {
        address = fleetInventory.hosts.nas-01.address;
        ports = [ 2222 ];
      }
    ];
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
