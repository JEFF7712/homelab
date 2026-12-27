{
  pkgs,
  tofunix,
  nixosConfigurations,
  remoteHosts,
}:
let
  inherit (pkgs) lib;
  load =
    module:
    import ./. {
      inherit lib;
      extraModules = [ module ];
    };
  inventory = import ./. { inherit lib; };
  # A host-backed record with every view; list merging puts later modules'
  # records (such as the LAN gateway's) first, so select it by name.
  firstDNS = lib.findFirst (
    record: record.name == "registry.rupan.dev"
  ) (throw "registry.rupan.dev record missing") inventory.dns.records;
  replaceDNS = record: load { dns = lib.mkForce [ record ]; };
  movedNAS = load { hosts.nas-01.address = lib.mkForce "10.0.30.21"; };
  movedCI = load { hosts.homelab-04.address = lib.mkForce "10.0.30.24"; };
  movedBroker = load { hosts.adguard-netbird-01.address = lib.mkForce "10.0.30.30"; };
  brokerConfig =
    (nixosConfigurations.adguard-netbird-01.extendModules {
      specialArgs.fleetInventory = movedBroker;
    }).config;
  rejects = value: !(builtins.tryEval (builtins.deepSeq value true)).success;
  moved = load { hosts.homelab-02.address = lib.mkForce "10.0.30.22"; };
  movedRouter = load { networks.infrastructure.gateway = lib.mkForce "10.0.30.254"; };
  rendered =
    (import ../tofu/opnsense {
      inherit pkgs tofunix;
      fleetInventory = moved;
    }).terraform;
  senderAliases = (builtins.head rendered.resource.opnsense_firewall_alias).managed;
  namedHosts = lib.filterAttrs (
    name: host: name == host.config.networking.hostName
  ) nixosConfigurations;
  # Remote NetBird hosts have no LAN address and stay out of the inventory.
  hosts = removeAttrs namedHosts remoteHosts;
  checks = {
    remoteHostsAreConfigured = builtins.all (name: namedHosts ? ${name}) remoteHosts;
    remoteHostsStayOutOfInventory = builtins.all (name: !(inventory.hosts ? ${name})) remoteHosts;
    serviceManifestSet =
      builtins.attrNames inventory.serviceManifests == [
        "approvals"
        "forgejo"
        "scrutiny"
        "uptime"
        "woodpecker"
      ];
    serviceManifestsMatch = builtins.all (
      name:
      inventory.serviceManifests.${name}
      == builtins.readFile (../gitops/cloudflare + "/${name}-service.yaml")
    ) (builtins.attrNames inventory.serviceManifests);
    movedNASServiceManifests =
      movedNAS.serviceManifests == inventory.serviceManifests
      // {
        forgejo =
          builtins.replaceStrings [ "10.0.30.20" ] [ "10.0.30.21" ]
            inventory.serviceManifests.forgejo;
      };
    movedCIServiceManifests =
      movedCI.serviceManifests == inventory.serviceManifests
      // (lib.genAttrs [ "approvals" "woodpecker" ] (
        name: builtins.replaceStrings [ "10.0.30.14" ] [ "10.0.30.24" ] inventory.serviceManifests.${name}
      ));
    missingCoreDNSMirror = rejects (
      replaceDNS (
        firstDNS
        // {
          adguardOrder = null;
          unboundOrder = null;
        }
      )
    );
    invalidCoreDNSServer = rejects (
      replaceDNS (
        firstDNS
        // {
          coredns.server = "unknown";
          coredns.order = 1;
        }
      )
    );
    invalidCoreDNSOrder = rejects (
      replaceDNS (
        firstDNS
        // {
          coredns.server = "registry";
          coredns.order = 0;
        }
      )
    );
    duplicateCoreDNSOrder = rejects (load {
      dns = lib.mkForce [
        firstDNS
        (
          firstDNS
          // {
            name = "other.internal";
            adguardOrder = 99;
            unboundOrder = 99;
          }
        )
      ];
    });
    movedCoreDNSAddress = (builtins.head movedNAS.dns.corednsServers.registry).answer == "10.0.30.21";
    disabledCoreDNSRecord =
      (replaceDNS (firstDNS // { enabled = false; })).dns.corednsServers.registry == [ ];
    corednsManifestMatches =
      inventory.dns.corednsManifest == builtins.readFile ../gitops/platform/coredns-custom.yaml;
    preservedCoreDNSViews =
      builtins.mapAttrs (_: records: map (record: record.domain) records) inventory.dns.corednsServers
      == {
        registry = [
          "registry.rupan.dev"
          "git.rupan.dev"
        ];
        internal = [
          "git.internal"
          "s3.internal"
          "ci.internal"
        ];
      };
    unknownDNSHost = rejects (replaceDNS (firstDNS // { host = "missing"; }));
    invalidDNSAddress = rejects (
      replaceDNS (
        firstDNS
        // {
          host = null;
          address = "999.0.0.1";
        }
      )
    );
    ambiguousDNSTarget = rejects (replaceDNS (firstDNS // { address = "192.0.2.1"; }));
    missingDNSTarget = rejects (
      replaceDNS (
        firstDNS
        // {
          host = null;
          address = null;
        }
      )
    );
    invalidDNSName = rejects (replaceDNS (firstDNS // { name = "bad_label.internal"; }));
    missingDNSView = rejects (
      replaceDNS (
        firstDNS
        // {
          adguardOrder = null;
          unboundOrder = null;
          coredns = null;
        }
      )
    );
    missingDNSMirror = rejects (replaceDNS (firstDNS // { unboundOrder = null; }));
    duplicateDNSName = rejects (load {
      dns = lib.mkForce [
        firstDNS
        (
          firstDNS
          // {
            name = lib.toUpper firstDNS.name;
            coredns = null;
            adguardOrder = 99;
            unboundOrder = 99;
          }
        )
      ];
    });
    duplicateDNSViewOrder = rejects (load {
      dns = lib.mkForce [
        firstDNS
        (
          firstDNS
          // {
            name = "other.internal";
            coredns = null;
          }
        )
      ];
    });
    unboundOnlyVIPs =
      builtins.all
        (
          name:
          builtins.any (record: "${record.hostname}.${record.domain}" == name) inventory.dns.unboundOverrides
          && !(builtins.any (record: lib.toLower record.domain == name) inventory.dns.adguardRewrites)
        )
        [
          "grafana.homelab"
          "ntfy.homelab"
        ];
    lanGatewayRecords =
      builtins.length (
        builtins.filter (record: record.server == "10.0.40.19") inventory.dns.unboundOverrides
      ) == builtins.length (lib.importJSON ../config/lan-gateway.json).hosts;
    lanGatewayNameCollision = rejects (load {
      dns = [
        {
          name = "photos.rupan.dev";
          address = "10.0.40.16";
          description = "collides with a LAN gateway record";
          unboundOrder = 98;
        }
      ];
    });
    movedNASDNS =
      (builtins.head (
        builtins.filter (record: record.domain == "registry.rupan.dev") movedNAS.dns.adguardRewrites
      )).answer == "10.0.30.21"
      && (builtins.head movedNAS.dns.unboundOverrides).server == "10.0.30.21";
    adguardModelMatchesSettings =
      hosts.adguard-netbird-01.config.services.adguardhome.settings.filtering.rewrites
      == inventory.dns.adguardRewrites;
    movedBrokerBindings =
      brokerConfig.services.adguardhome.settings.http.address == "10.0.30.30:3000"
      && brokerConfig.services.adguardhome.settings.dns.bind_hosts == [ "10.0.30.30" ]
      && (builtins.head brokerConfig.services.mosquitto.listeners).address == "10.0.30.30"
      && brokerConfig.services.zigbee2mqtt.settings.mqtt.server == "mqtt://10.0.30.30:1883";
    registryHostMapping = builtins.all (
      name:
      let
        names = hosts.${name}.config.networking.hosts.${inventory.hosts.nas-01.address};
      in
      builtins.elem "registry.rupan.dev" names && builtins.elem "npm.rupan.dev" names
    ) inventory.k3sHosts;
    duplicateDeploymentOrder = rejects (load {
      hosts.homelab-02.deploymentOrder = lib.mkForce 3;
    });
    inconsistentDeploymentType = rejects (load {
      hosts.homelab-02.deploymentType = lib.mkForce "appliance-dns";
    });
    movedDeployerAddress = moved.deployment.homelab-02.ip == "10.0.30.22";
    duplicateAddress = rejects (load {
      hosts.homelab-02.address = lib.mkForce "10.0.30.11";
    });
    invalidAddress = rejects (load {
      hosts.homelab-02.address = lib.mkForce "999.0.30.12";
    });
    invalidCIDR = rejects (load {
      networks.infrastructure.cidr = lib.mkForce "10.0.30.0/99";
    });
    unknownNetwork = rejects (load {
      hosts.homelab-02.network = lib.mkForce "missing";
    });
    addressOutsideNetwork = rejects (load {
      hosts.homelab-02.address = lib.mkForce "10.0.20.12";
    });
    networkAddress = rejects (load {
      hosts.homelab-02.address = lib.mkForce "10.0.30.0";
    });
    gatewayAddress = rejects (load {
      hosts.homelab-02.address = lib.mkForce "10.0.30.1";
    });
    broadcastAddress = rejects (load {
      hosts.homelab-02.address = lib.mkForce "10.0.30.255";
    });
    duplicateVLAN = rejects (load {
      networks.clients.tag = lib.mkForce 30;
    });
    overlappingNetworks = rejects (load {
      networks.clients.cidr = lib.mkForce "10.0.30.0/24";
      networks.clients.gateway = lib.mkForce "10.0.30.2";
    });
    invalidBootstrap = rejects (load {
      bootstrapHost = lib.mkForce "missing";
    });
    nonMemberBootstrap = rejects (load {
      bootstrapHost = lib.mkForce "nas-01";
    });
    movedHostCIDR = moved.hostCIDRs.homelab-02 == "10.0.30.22/24";
    movedHostAlias =
      builtins.elem "10.0.30.22" rendered.locals.firewall_aliases.spotify_matrix_senders.content
      && !(builtins.elem "10.0.30.12" rendered.locals.firewall_aliases.spotify_matrix_senders.content);
    movedRouterDNS = builtins.elem "10.0.30.254" movedRouter.networks.infrastructure.dhcp.dns_servers;
    preservedResourceIdentity = senderAliases.for_each == "\${local.firewall_aliases}";
    canonicalHostSet = builtins.attrNames hosts == builtins.attrNames inventory.hosts;
    hostSettingsMatchInventory = builtins.all (
      name:
      let
        config = hosts.${name}.config;
        declared = inventory.hosts.${name};
      in
      config.systemd.network.networks."30-infrastructure".networkConfig.Address
      == inventory.hostCIDRs.${name}
      &&
        config.systemd.network.networks."30-infrastructure".networkConfig.Gateway
        == inventory.networks.${declared.network}.gateway
      && (config.homelab.k3s.enable or false) == declared.k3s
      && (
        !declared.k3s
        || (
          config.homelab.k3s.nodeIp == declared.address
          && config.homelab.k3s.clusterInit == (name == inventory.bootstrapHost)
          && (name == inventory.bootstrapHost || config.homelab.k3s.serverAddress == inventory.k3sEndpoint)
        )
      )
    ) (builtins.attrNames inventory.hosts);
  };
in
assert lib.assertMsg (builtins.all (value: value) (
  builtins.attrValues checks
)) "Shared inventory regression failures: ${builtins.toJSON checks}";
pkgs.writeText "fleet-inventory-checks.json" (builtins.toJSON checks)
