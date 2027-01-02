{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.agent-workspace-network;
  manifest = builtins.fromJSON (builtins.readFile cfg.manifestFile);
  recoveryManifest = cfg.recoveryManifest;
  enabledWorkspaces = builtins.filter (
    workspace: workspace.enabled && workspace.host == config.networking.hostName
  ) (manifest.workspaces ++ recoveryManifest.workspaces);
  safeInterface = value: builtins.match "[a-zA-Z0-9_.-]{1,15}" value != null;
  safeIPv4 = value: builtins.match "[0-9.]+" value != null;
  safeIPv4CIDR = value: builtins.match "[0-9.]+/[0-9]+" value != null;
  safeWorkspace =
    workspace:
    safeInterface workspace.network.bridge
    && safeInterface workspace.network.tap
    && safeInterface workspace.network.uplink
    && safeIPv4CIDR workspace.network.segment
    && safeIPv4CIDR workspace.network.address
    && safeIPv4 workspace.network.gateway
    && (workspace.network.ha_api == null || safeIPv4 workspace.network.ha_api)
    && ((workspace.network.kubernetes_api or null) == null || safeIPv4 workspace.network.kubernetes_api)
    && builtins.all safeIPv4 workspace.network.dns
    && builtins.all safeIPv4 workspace.network.ntp
    && builtins.all safeIPv4CIDR workspace.network.ingress_sources;
  privateRanges = "{ 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16, 198.18.0.0/15, 224.0.0.0/4, 240.0.0.0/4 }";
  # Grants apply in both chains: a grant naming one of this host's own
  # addresses (e.g. Woodpecker on the hypervisor) arrives on input, not forward.
  tcpEgressRules =
    workspace:
    lib.concatMapStringsSep "\n" (destination: ''
      iifname "${workspace.network.bridge}" ip daddr ${destination.address} tcp dport { ${
        lib.concatMapStringsSep ", " toString destination.ports
      } } ct state new accept
    '') (cfg.tcpEgress.${workspace.id} or [ ]);
  guestAddress = workspace: builtins.head (lib.splitString "/" workspace.network.address);
  sshPeersOf = workspace: cfg.sshPeers.${workspace.id} or [ ];
  sshPeerRules =
    workspace:
    lib.concatMapStringsSep "\n" (peer: ''
      iifname "${workspace.network.bridge}" ip daddr ${peer} tcp dport 22 ct state new accept
      oifname "${workspace.network.bridge}" ip saddr ${peer} ip daddr ${guestAddress workspace} tcp dport 22 ct state new accept
    '') (sshPeersOf workspace);
  # Peers see the guest's own address, so the other host can admit one guest
  # instead of everything masqueraded behind this host.
  sshPeerNatRules =
    workspace:
    lib.concatMapStringsSep "\n" (peer: ''
      ip saddr ${guestAddress workspace} ip daddr ${peer} accept
    '') (sshPeersOf workspace);
  workspaceInputRules = workspace: ''
    iifname "${workspace.network.bridge}" ether saddr != ${workspace.network.mac} counter drop
    iifname "${workspace.network.bridge}" ip6 saddr ::/0 counter drop
    iifname "${workspace.network.bridge}" ip saddr != ${builtins.head (lib.splitString "/" workspace.network.address)} counter drop
    iifname "${workspace.network.bridge}" ct state established,related accept
    ${tcpEgressRules workspace}
    iifname "${workspace.network.bridge}" counter drop
  '';
  udpIngressRules =
    workspace:
    lib.optionalString ((cfg.udpIngressPorts.${workspace.id} or [ ]) != [ ]) (''
      oifname "${workspace.network.bridge}" ip daddr ${builtins.head (lib.splitString "/" workspace.network.address)} ip saddr { ${lib.concatStringsSep ", " workspace.network.ingress_sources} } udp dport { ${
        lib.concatMapStringsSep ", " toString cfg.udpIngressPorts.${workspace.id}
      } } ct state new accept
    '');
  workspaceRules = workspace: ''
    iifname "${workspace.network.bridge}" ether saddr != ${workspace.network.mac} counter drop
    iifname "${workspace.network.bridge}" ip6 saddr ::/0 counter drop
    iifname "${workspace.network.bridge}" ip saddr != ${builtins.head (lib.splitString "/" workspace.network.address)} counter drop
    iifname "${workspace.network.bridge}" ct state established,related accept
    ${tcpEgressRules workspace}
    ${sshPeerRules workspace}
    ${lib.optionalString (workspace.network.ha_api != null)
      ''iifname "${workspace.network.bridge}" ip daddr ${workspace.network.ha_api} tcp dport 443 ct state new accept''
    }
    ${lib.optionalString ((workspace.network.kubernetes_api or null) != null)
      ''iifname "${workspace.network.bridge}" ip daddr ${workspace.network.kubernetes_api} tcp dport 6443 ct state new accept''
    }
    ${lib.optionalString (workspace.network.dns != [ ])
      ''
        iifname "${workspace.network.bridge}" ip daddr { ${lib.concatStringsSep ", " workspace.network.dns} } udp dport 53 ct state new accept
            iifname "${workspace.network.bridge}" ip daddr { ${lib.concatStringsSep ", " workspace.network.dns} } tcp dport 53 ct state new accept''
    }
    ${lib.optionalString (workspace.network.ntp != [ ])
      ''iifname "${workspace.network.bridge}" ip daddr { ${lib.concatStringsSep ", " workspace.network.ntp} } udp dport 123 ct state new accept''
    }
    iifname "${workspace.network.bridge}" ip daddr ${privateRanges} counter drop
    iifname "${workspace.network.bridge}" oifname "${workspace.network.uplink}" ct state new accept
    iifname "${workspace.network.bridge}" counter drop
    oifname "${workspace.network.bridge}" ct state established,related accept
    oifname "${workspace.network.bridge}" ip daddr ${builtins.head (lib.splitString "/" workspace.network.address)} ip saddr { ${lib.concatStringsSep ", " workspace.network.ingress_sources} } tcp dport { 22, 443 } ct state new accept
    ${udpIngressRules workspace}
    oifname "${workspace.network.bridge}" counter drop
  '';
in
{
  options.services.agent-workspace-network = {
    enable = lib.mkEnableOption "host-owned isolated agent workspace networks";
    tcpEgress = lib.mkOption {
      type = lib.types.attrsOf (
        lib.types.listOf (
          lib.types.submodule {
            options = {
              address = lib.mkOption {
                type = lib.types.strMatching "([0-9]{1,3}\\.){3}[0-9]{1,3}";
                description = "Destination IPv4 address.";
              };
              ports = lib.mkOption {
                type = lib.types.listOf lib.types.port;
                description = "Permitted destination TCP ports.";
              };
            };
          }
        )
      );
      default = { };
      description = "Host-owned destination TCP grants indexed by workspace ID, before private-network denial. A grant to one of the host's own addresses also admits the traffic on host input, including through the NixOS firewall.";
    };
    sshPeers = lib.mkOption {
      type = lib.types.attrsOf (lib.types.listOf (lib.types.strMatching "([0-9]{1,3}\\.){3}[0-9]{1,3}"));
      default = { };
      description = "Guest IPv4 addresses on other hosts that may open SSH to each workspace and that it may open SSH to, indexed by workspace ID. This traffic is not masqueraded; the host needs a route to each peer.";
    };
    udpIngressPorts = lib.mkOption {
      type = lib.types.attrsOf (lib.types.listOf (lib.types.strMatching "[0-9]{1,5}-[0-9]{1,5}"));
      default = { };
      description = "UDP destination port ranges admitted from each workspace's declared ingress sources to the guest, indexed by workspace ID. Return traffic rides conntrack established,related.";
    };
    manifestFile = lib.mkOption {
      type = lib.types.path;
      default = ../../config/agent-workspaces/workspaces.json;
      description = "Validated agent workspace manifest used to derive bridges and firewall policy.";
    };
    recoveryManifest = lib.mkOption {
      type = lib.types.attrs;
      default = {
        schema_version = 1;
        workspaces = [ ];
      };
      description = "Optional network-only recovery definitions for existing guest disks; entries do not enroll workspaces.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = manifest.schema_version == 1;
        message = "Agent workspace network manifest schema_version must be 1.";
      }
      {
        assertion = recoveryManifest.schema_version == 1;
        message = "Agent workspace recovery network manifest schema_version must be 1.";
      }
      {
        assertion = builtins.all safeWorkspace enabledWorkspaces;
        message = "Agent workspace network fields contain unsafe values; run workspace-validate.";
      }
      {
        assertion = builtins.all (id: builtins.any (workspace: workspace.id == id) enabledWorkspaces) (
          builtins.attrNames cfg.tcpEgress
        );
        message = "Agent workspace TCP grants must reference an enabled workspace on this host.";
      }
      {
        assertion = builtins.all (
          destinations: builtins.all (destination: destination.ports != [ ]) destinations
        ) (builtins.attrValues cfg.tcpEgress);
        message = "Agent workspace TCP grants must include destination ports.";
      }
      {
        assertion = builtins.all (id: builtins.any (workspace: workspace.id == id) enabledWorkspaces) (
          builtins.attrNames cfg.sshPeers
        );
        message = "Agent workspace SSH peers must reference an enabled workspace on this host.";
      }
      {
        assertion = builtins.all (id: builtins.any (workspace: workspace.id == id) enabledWorkspaces) (
          builtins.attrNames cfg.udpIngressPorts
        );
        message = "Agent workspace UDP ingress grants must reference an enabled workspace on this host.";
      }
      {
        assertion = builtins.all (
          ranges:
          builtins.all (
            range:
            let
              parts = lib.splitString "-" range;
              start = builtins.fromJSON (builtins.head parts);
              end = builtins.fromJSON (builtins.elemAt parts 1);
            in
            start >= 1 && end <= 65535 && start <= end
          ) ranges
        ) (builtins.attrValues cfg.udpIngressPorts);
        message = "Agent workspace UDP ingress ranges must be within 1-65535 with start at most end.";
      }
      {
        assertion = config.networking.useNetworkd;
        message = "Agent workspace networking requires networking.useNetworkd.";
      }
    ];

    boot.kernel.sysctl = {
      "net.ipv4.ip_forward" = 1;
      "net.ipv6.conf.all.forwarding" = 0;
    };

    systemd.network.netdevs = builtins.listToAttrs (
      map (workspace: {
        name = "40-${workspace.id}";
        value.netdevConfig = {
          Kind = "bridge";
          Name = workspace.network.bridge;
        };
      }) enabledWorkspaces
    );
    systemd.network.networks = builtins.listToAttrs (
      map (workspace: {
        name = "40-${workspace.id}";
        value = {
          matchConfig.Name = workspace.network.bridge;
          address = [
            "${workspace.network.gateway}/${builtins.elemAt (lib.splitString "/" workspace.network.segment) 1}"
          ];
          networkConfig = {
            DHCP = "no";
            IPv6AcceptRA = false;
            LinkLocalAddressing = "no";
            ConfigureWithoutCarrier = true;
          };
          linkConfig.RequiredForOnline = "no";
        };
      }) enabledWorkspaces
    );

    # The NixOS firewall is a separate input chain with a drop policy, so a
    # host-local grant must be admitted there too; other grants never reach input.
    networking.firewall.extraInputRules = lib.concatMapStringsSep "\n" tcpEgressRules enabledWorkspaces;

    networking.nftables.tables.agent-workspaces = {
      family = "inet";
      content = ''
        chain input {
          type filter hook input priority -5; policy accept;
          ${lib.concatMapStringsSep "\n" workspaceInputRules enabledWorkspaces}
        }
        chain forward {
          type filter hook forward priority -5; policy accept;
          ct state invalid drop
          ${lib.concatMapStringsSep "\n" workspaceRules enabledWorkspaces}
        }
        chain postrouting {
          type nat hook postrouting priority srcnat; policy accept;
          ${lib.concatMapStringsSep "\n" sshPeerNatRules enabledWorkspaces}
          ${lib.concatMapStringsSep "\n" (workspace: ''
            ip saddr ${workspace.network.segment} oifname "${workspace.network.uplink}" masquerade
          '') enabledWorkspaces}
        }
      '';
    };

    systemd.services.libvirtd = {
      requires = [
        "nftables.service"
        "systemd-networkd.service"
      ];
      after = [
        "nftables.service"
        "systemd-networkd.service"
      ];
    };
    # The host's root is ephemeral and /etc/libvirt is not persisted, so a
    # reboot forgets the domains; the saved XML under /persist is their source
    # of truth. Define any missing domain from it and start it once the
    # firewall and bridges that libvirtd requires are up.
    systemd.services.agent-workspace-domains = {
      description = "Define and start agent workspace domains from persisted XML";
      wantedBy = [ "multi-user.target" ];
      requires = [ "libvirtd.service" ];
      after = [
        "libvirtd.service"
        "nftables.service"
        "systemd-networkd.service"
      ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
      };
      path = [ config.virtualisation.libvirtd.package ];
      script = lib.concatMapStringsSep "\n" (workspace: ''
        domain="agent-${workspace.id}"
        xml="/persist/agent-workspaces/${workspace.id}/control/domain.xml"
        if [ -f "$xml" ]; then
          virsh dominfo "$domain" >/dev/null 2>&1 || virsh define "$xml"
          virsh domstate "$domain" | grep -q running || virsh start "$domain"
        else
          echo "$domain: no persisted definition at $xml" >&2
        fi
      '') enabledWorkspaces;
    };
    systemd.services.nftables.preStop = lib.concatMapStringsSep "\n" (workspace: ''
      domain="agent-${workspace.id}"
      tap="${workspace.network.tap}"
      if ${pkgs.iproute2}/bin/ip link show dev "$tap" >/dev/null 2>&1; then
        ${pkgs.iproute2}/bin/ip link set dev "$tap" down
      fi
      ${pkgs.coreutils}/bin/timeout 10 ${config.virtualisation.libvirtd.package}/bin/virsh destroy "$domain" >/dev/null 2>&1 || true
    '') enabledWorkspaces;
  };
}
