{
  config,
  fleetInventory,
  lib,
  pkgs,
  ...
}:
let
  # Jarvis is disabled and its QuadCast microphone removed (2026-12-06). Set
  # true together with the gitops/voice replica patch to bring Jarvis back.
  jarvisMicrophone = false;
  ci = config.homelab.woodpeckerSandbox;
  workspaces = config.services.agent-workspaces;
  reservedCpu = 1 + workspaces.aggregateCpuPercent / 100 + (if ci.enable then 3 else 0);
  # Typical CI, not the ci.slice's 10 GiB cap: with the agent VM, reserving the
  # cap leaves less than the pods request.
  reservedMemoryMiB = 2048 + workspaces.aggregateMemoryMaxMiB + (if ci.enable then 6144 else 0);
in
{
  imports = [
    ./hardware-configuration.nix
    ../../modules/common-base.nix
    ../../modules/disko-single-disk.nix
    ../../modules/k3s-server.nix
    ../../modules/nvidia.nix
    ../../modules/kiosk.nix
    ../../modules/moonlight-client.nix
    ../../modules/tv-airplay.nix
    ../../modules/jarvis-spectrum.nix
    ../../modules/sendspin-player.nix
    ../../modules/soundbar-eq.nix
    ../../modules/apollo-ble-bridge.nix
    ../../modules/woodpecker-sandbox.nix
    ../../modules/agent-workspaces.nix
    ../../modules/agent-workspace-backup.nix
    ../../modules/persist-capacity.nix
    ../../modules/agent-workspace-network.nix
  ];

  networking.hostName = "homelab-05";

  # Retained local Prometheus TSDB, Loki store and ntfy databases; their PVs
  # bind only on this host. Loki runs as 10001:10001 and ntfy as 1000:1000
  # (chart pod security contexts). ntfy's SQLite files moved off NFS, where
  # its file locking stalled publishes with "database is locked".
  systemd.tmpfiles.rules = [
    "d /persist/postgres/cnpg/identity-postgres-2 0700 26 26 -"
    "d /persist/prometheus 0750 1000 2000 -"
    "d /persist/prometheus/prometheus-db 0750 1000 2000 -"
    "d /persist/loki 0750 10001 10001 -"
    "d /persist/ntfy 0750 1000 1000 -"
    # Jellyfin config (local PV jellyfin-config-nvme-05), moved from homelab-04.
    "d /persist/jellyfin 0750 1000 1000 -"
    "d /persist/jellyfin/config 0750 1000 1000 -"
    # Lidarr config (local PV lidarr-config-nvme-05); its SQLite database
    # corrupted twice on NFS.
    "d /persist/lidarr 0750 1000 1000 -"
    # Navidrome data (local PV navidrome-data-nvme-05); its SQLite database
    # corrupted on NFS.
    "d /persist/navidrome 0750 1000 1000 -"
    # GPU hub database and files (local PV gpu-hub-data-05).
    "d /persist/gpu-hub 0700 1000 1000 -"
    # Compute pool database and files (local PV compute-pool-data-05).
    "d /persist/compute-pool 0700 1000 1000 -"
  ];

  # The e1000e transmit queue hung on 2026-10-16 and never recovered.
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

  homelab.woodpeckerSandbox.enable = true;

  # Rupan's second agent VM (docs/runbooks/agent-workspaces.md).
  services.agent-workspaces = {
    enable = true;
    aggregateCpuPercent = 400;
    aggregateMemoryMaxMiB = 9728;
  };
  environment.etc."agent-workspaces/rupan2.xml".source =
    ../../../config/agent-workspaces/rupan2-nixos.xml;
  systemd.network.networks."30-infrastructure".routes = [
    {
      Destination = "172.31.10.2/32";
      Gateway = fleetInventory.hosts.homelab-04.address;
    }
  ];
  homelab.agentWorkspaceBackup = {
    enable = true;
    startAt = "08:10";
  };
  # The backup reports through its host metrics exporter.
  homelab.persistCapacity.enable = true;
  services.agent-workspace-network = {
    enable = true;
    udpIngressPorts.rupan2 = [ "60000-61000" ];
    tcpEgress.rupan2 = import ../../modules/operator-workspace-egress.nix fleetInventory;
    # Rupan's other agent VM, on homelab-04.
    sshPeers.rupan2 = [ "172.31.10.2" ];
    recoveryManifest = {
      schema_version = 1;
      workspaces = [
        {
          id = "rupan2";
          enabled = true;
          host = "homelab-05";
          network = {
            segment = "172.31.10.8/30";
            address = "172.31.10.10/30";
            gateway = "172.31.10.9";
            bridge = "aw-rupan2-br";
            tap = "aw-rupan2-tap";
            mac = "02:00:00:10:00:0a";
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

  homelab.disk.device = "/dev/disk/by-id/nvme-KXG70ZNV1T02_NVMe_KIOXIA_1024GB_42MFC3FQFTC5";

  homelab.k3s = {
    enable = true;
    role = "agent";
    primaryInterface = "enp0s31f6";
    nodeIp = fleetInventory.hosts.homelab-05.address;
    serverAddress = fleetInventory.k3sEndpoint;
  };

  services.k3s.extraFlags = [
    "--kubelet-arg=system-reserved=cpu=${toString reservedCpu},memory=${toString reservedMemoryMiB}Mi"
    "--kubelet-arg=kube-reserved=cpu=500m,memory=1Gi"
  ];

  # Bluetooth support for Sabrent BT-UB40 (CSR8510 A10) adapter
  hardware.bluetooth = {
    enable = true;
    powerOnBoot = true;
    settings = {
      General = {
        Experimental = true;
        AutoEnable = true;
      };
    };
  };

  # Persist Bluetooth pairing keys across reboots
  environment.persistence."/persist".directories = [
    "/var/lib/bluetooth"
  ];

  # The root filesystem is ephemeral. Keep the optical sink gain and default
  # route across boots; WirePlumber otherwise starts sinks at 40% volume,
  # independently of the satellite's Home Assistant / Music Assistant slider.
  environment.persistence."/persist".users.${config.homelab.kiosk.user}.directories = [
    ".local/state/wireplumber"
  ];

  environment.systemPackages = [
    pkgs.bluez
    pkgs.bluez-tools
  ];

  sops.defaultSopsFile = ../../../secrets/hosts/homelab-05.sops.yaml;
  sops.secrets = {
    jarvis-kiosk-ha-token.restartUnits = [ "kiosk-ha-token-seed.service" ];
    # Apollo publishes as the roku-bridge broker user on adguard-netbird-01.
    mosquitto-roku-bridge-password = {
      sopsFile = ../../../secrets/shared/mqtt-roku-bridge.sops.yaml;
      restartUnits = [
        "controller-pairer.service"
      ]
      ++ (map (device: "apollo-ble-bridge-${device}.service") (
        builtins.attrNames config.homelab.apollo-ble-bridge.devices
      ));
    };
  };

  homelab.apollo-ble-bridge = {
    enable = true;
    passwordFile = config.sops.secrets.mosquitto-roku-bridge-password.path;
    devices = {
      living-room = {
        mac = "01:05:46:00:3A:71";
        name = "Apollo LED Strip";
        objectId = "apollo_led_strip";
        area = "Living Room";
        udpPort = 21324;
      };
      kitchen = {
        mac = "E4:63:64:3C:16:48";
        name = "Kitchen LED Strip";
        objectId = "kitchen_led_strip";
        area = "Kitchen";
        udpPort = 21325;
      };
    };
  };

  security.rtkit.enable = true;
  services.pipewire = {
    enable = true;
    alsa.enable = true;
    alsa.support32Bit = true;
    pulse.enable = true;
    wireplumber.extraConfig = {
      "10-device-priorities" = {
        "monitor.alsa.rules" = [
          # Always prioritize the HyperX QuadCast USB microphone as default input.
          # A single QuadCast substring covers the usb-Kingston_HyperX_QuadCast_S
          # node name and survives USB ID renames (e.g. 4100-00 suffix changes).
          {
            matches = [
              { "node.name" = "~alsa_input.*QuadCast.*"; }
            ];
            actions = {
              update-props = {
                "priority.driver" = 3500;
                "priority.session" = 3500;
              };
            };
          }
          # Keep sink monitor nodes from outranking physical microphone inputs.
          {
            matches = [
              { "node.name" = "~.*monitor.*"; }
            ];
            actions = {
              update-props = {
                "priority.driver" = 100;
                "priority.session" = 100;
              };
            };
          }
          # Deprioritize onboard PCI audio input
          {
            matches = [
              { "node.name" = "~alsa_input.pci.*"; }
            ];
            actions = {
              update-props = {
                "priority.driver" = 500;
                "priority.session" = 500;
              };
            };
          }
          # Fallback onboard line-out audio
          {
            matches = [
              { "node.name" = "~alsa_output.pci-0000_00_1f.3.*"; }
            ];
            actions = {
              update-props = {
                "priority.driver" = 1000;
                "priority.session" = 1000;
              };
            };
          }
          # Pin the USB SPDIF optical adapter as the default output. It feeds
          # the LG soundbar over Toslink (measured 2026-09-23: node
          # alsa_output.usb-Generic_USB_SPDIF_Adapter_202110200032-00.analog-stereo,
          # USB 0bda:4e27). The usb-*SPDIF* substring survives USB bus-path
          # renames. Placed after the generic onboard rule so it wins the
          # priority for this one node. Keep session.suspend-timeout-seconds at 0
          # so the optical transmitter carrier stays active 24/7 and does not
          # trigger the soundbar's auto-sleep timer.
          {
            matches = [
              { "node.name" = "~alsa_output.usb-.*SPDIF.*"; }
            ];
            actions = {
              update-props = {
                "priority.driver" = 3000;
                "priority.session" = 3000;
                "session.suspend-timeout-seconds" = 0;
              };
            };
          }
          # Deprioritize QuadCast headphone jack so output doesn't route to the mic
          {
            matches = [
              { "node.name" = "~alsa_output.*QuadCast.*"; }
            ];
            actions = {
              update-props = {
                "priority.driver" = 500;
                "priority.session" = 500;
              };
            };
          }
        ];
      };
    };
  };

  homelab.jarvis-spectrum.enable = true;

  # Music Assistant plays here over Sendspin, its native protocol, instead of
  # through Home Assistant and the satellite's mpv: skip/pause act on one
  # persistent stream, and the satellite ducks it via pactl.
  homelab.sendspin-player = {
    enable = true;
    name = "Homelab 05 Speaker";
  };

  # Adjustable EQ in front of the optical output, controlled from Home
  # Assistant (presets and per-band sliders); see docs/runbooks/jarvis-voice.md.
  homelab.soundbar-eq = {
    enable = true;
    outputNode = "alsa_output.usb-Generic_USB_SPDIF_Adapter_202110200032-00.analog-stereo";
    passwordFile = config.sops.secrets.mosquitto-roku-bridge-password.path;
  };

  homelab.kiosk = {
    enable = true;
    compositor = "sway";
    output = "HDMI-A-2";
    # Boot version only: the face navigates itself to newer face_version
    # values, so this may lag config.json but never lead it.
    url = "http://10.0.40.13:8123/local/jarvis/index.html?v=23";
    haTokenFile = config.sops.secrets.jarvis-kiosk-ha-token.path;
    drmDevice = "/dev/dri/card1";
    scaleFactor = "1.0";
  };

  homelab.moonlight = {
    enable = true;
    # This controller's HID usages disagree with its measured physical buttons.
    controllerMappings = [
      "0500b0124c6963332050726f20436f00,Lic3 Pro Controller,a:b0,b:b1,x:b2,y:b3,back:b8,guide:b12,start:b9,leftstick:b10,rightstick:b11,leftshoulder:b4,rightshoulder:b5,lefttrigger:b6,righttrigger:b7,leftx:a0,lefty:a1,rightx:a2,righty:a3,dpup:h0.1,dpdown:h0.4,dpleft:h0.8,dpright:h0.2,platform:Linux,"
    ];
    users = [
      "kiosk"
      "rupan"
    ];
    autostart = true;
    autostartHost = "10.0.20.135";
    autostartApp = "Steam Big Picture";
    output = "HDMI-A-1";
    controllerPairer = {
      enable = true;
      passwordFile = config.sops.secrets.mosquitto-roku-bridge-password.path;
    };
  };

  # Re-apply ALSA unmute whenever the QuadCast USB microphone is connected/re-enumerated
  services.udev.extraRules = lib.mkIf jarvisMicrophone ''
    ACTION=="add", SUBSYSTEM=="sound", KERNEL=="controlC*", ATTRS{idVendor}=="0951", ATTRS{idProduct}=="171d", RUN+="${pkgs.systemd}/bin/systemctl --no-block restart satellite-alsa-restore.service"
  '';

  networking.firewall.extraInputRules = ''
    ip saddr { 10.0.0.0/16, 10.42.0.0/16, 100.64.0.0/10 } tcp dport 6053 accept
    ip saddr { 10.0.0.0/16, 10.42.0.0/16, 100.64.0.0/10 } tcp dport { 8095, 8097, 38801, 38802, 38803, 38804, 38805, 38806, 38807, 38808, 38809, 38810, 38901, 38902, 38903, 38904, 38905, 38906, 38907, 38908, 38909, 38910 } accept
    ip saddr { 10.0.0.0/16, 10.42.0.0/16, 100.64.0.0/10 } udp dport 5353 accept
    # Spotify Connect over IPv6: go-librespot advertises this host's ULA, and
    # phones that connect to it hung on "connecting" (2026-12-07). The LAN's
    # ULAs are fd42:<vlan>::/64.
    ip6 saddr fd42::/16 tcp dport { 38801, 38802, 38803, 38804, 38805, 38806, 38807, 38808, 38809, 38810, 38901, 38902, 38903, 38904, 38905, 38906, 38907, 38908, 38909, 38910 } accept
    # Music Assistant AirPlay/RAOP timing and control use dynamically negotiated
    # UDP ports, so this rule is port-agnostic and narrowed by source instead:
    # speakers and players on the clients and infrastructure VLANs, plus pods.
    # The guest/IoT VLAN only gets the TCP party view and LedFx ports above.
    meta l4proto udp ip saddr { ${fleetInventory.networks.clients.cidr}, ${fleetInventory.networks.infrastructure.cidr}, 10.42.0.0/16 } accept
  '';

  systemd.services.satellite-alsa-restore = lib.mkIf jarvisMicrophone {
    description = "Unmute QuadCast microphone for Jarvis satellite";
    after = [ "sound.target" ];
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    path = [
      pkgs.alsa-utils
      pkgs.gawk
    ];
    script = ''
      # Keep the QuadCast capture path unmuted for the satellite.
      # Select the mic card by its stable ALSA ID, not its USB-dependent index.
      for card in $(awk -F'[][]' '/[Qq]uad[Cc]ast|[Hh]yper[Xx]/ { gsub(/ /, "", $2); print $2 }' /proc/asound/cards); do
        if amixer -c "$card" scontrols | grep -Fq "Simple mixer control 'Mic',0"; then
          amixer -c "$card" set Mic unmute 100%
        fi
      done
    '';
  };
}
