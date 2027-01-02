{
  config,
  lib,
  pkgs,
  fleetInventory,
  ...
}:
let
  cfg = config.homelab.k3s;
  network = fleetInventory.networks.${fleetInventory.hosts.${config.networking.hostName}.network};
  inherit (fleetInventory.networks)
    management
    clients
    infrastructure
    load-balancers
    guest-iot
    ;
  # Sam's PC, a GPU node outside the fleet (docs/runbooks/sams-pc.md): its
  # reservations in tofu/opnsense/inventory.nix.
  guestNodes = "10.0.20.135, 10.0.20.210";
  auditPolicy = {
    apiVersion = "audit.k8s.io/v1";
    kind = "Policy";
    omitStages = [ "RequestReceived" ];
    rules = [
      {
        level = "None";
        nonResourceURLs = [
          "/healthz*"
          "/livez*"
          "/readyz*"
        ];
      }
      # Metadata records identity and resource access without Secret bodies,
      # TokenRequest responses, or application request contents.
      { level = "Metadata"; }
    ];
  };
in
{
  options.homelab.k3s = {
    enable = lib.mkEnableOption "the homelab k3s server role";

    primaryInterface = lib.mkOption {
      type = lib.types.str;
      description = "Physical interface attached to infrastructure VLAN 30.";
    };

    role = lib.mkOption {
      type = lib.types.enum [
        "server"
        "agent"
      ];
      default = "server";
      description = "Run k3s in server or agent (worker) mode.";
    };

    nodeIp = lib.mkOption {
      type = lib.types.str;
      description = "Stable VLAN 30 address used by this k3s server.";
    };

    clusterInit = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Initialize the embedded-etcd k3s cluster on this server.";
    };

    serverAddress = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Existing k3s API endpoint for joining this server.";
    };

    tokenFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = if cfg.clusterInit then null else config.sops.secrets.k3s-token.path;
      defaultText = lib.literalExpression "null for the cluster-init server, else the shared k3s-token sops secret";
      description = "Runtime file containing the k3s cluster token.";
    };

    imageGc = {
      highThreshold = lib.mkOption {
        type = lib.types.ints.between 1 100;
        default = 70;
        description = ''
          Image filesystem usage percent at which the kubelet starts deleting
          unused images. The kubelet can free only its own images, so on a
          filesystem shared with other data keep this below the
          `imagefs.available<15Gi` eviction threshold but above the usage those
          other consumers cause, or image GC fails every five minutes.
        '';
      };
      lowThreshold = lib.mkOption {
        type = lib.types.ints.between 0 99;
        default = 60;
        description = "Image filesystem usage percent the kubelet's image GC deletes down to.";
      };
    };

    bootstrapCilium = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Bootstrap the pinned Cilium CNI through the k3s Helm controller.";
    };

    registry = {
      configFile = lib.mkOption {
        type = lib.types.str;
        default = "/persist/secrets/k3s-registries.yaml";
        description = "Runtime-provisioned k3s registries.yaml containing node pull credentials.";
      };

      embeddedRegistry = lib.mkOption {
        type = lib.types.bool;
        default = true;
        description = "Enable k3s embedded distributed registry (Spegel) peer-to-peer image caching on servers.";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    # No restartUnits: rotating the cluster token is a coordinated cluster
    # operation, not something activation should trigger node by node.
    sops.secrets.k3s-token = lib.mkIf (!cfg.clusterInit) {
      sopsFile = ../../secrets/shared/k3s.sops.yaml;
    };

    assertions = [
      {
        assertion = cfg.imageGc.lowThreshold < cfg.imageGc.highThreshold;
        message = "homelab.k3s.imageGc.lowThreshold must be below highThreshold.";
      }
      {
        # k3s stops parsing flags at the first bare word, so an unquoted space
        # silently drops every later flag.
        assertion = builtins.all (
          flag: builtins.match ".*[[:space:]].*" flag == null || builtins.match "\"[^\"]*\"" flag != null
        ) (lib.flatten config.services.k3s.extraFlags);
        message = "k3s extraFlags containing whitespace must be wrapped in double quotes.";
      }
      {
        assertion = cfg.clusterInit || (cfg.serverAddress != null && cfg.tokenFile != null);
        message = "Joining k3s servers require serverAddress and tokenFile.";
      }
      {
        assertion = !(cfg.clusterInit && cfg.serverAddress != null);
        message = "The k3s cluster-init server must not join another server.";
      }
      {
        assertion = !cfg.bootstrapCilium || (cfg.role == "server" && cfg.clusterInit);
        message = "Cilium bootstrap must run only on the cluster-init server.";
      }
      {
        assertion = !(cfg.role == "agent" && cfg.clusterInit);
        message = "An agent node cannot initialize a cluster.";
      }
    ];

    boot = {
      loader = {
        efi.canTouchEfiVariables = true;
        systemd-boot.enable = true;
      };
    };

    networking = {
      useDHCP = false;
      nftables = {
        tables = lib.mkIf (cfg.role == "agent") {
          k3s-agent-proxy = {
            family = "ip";
            content = ''
              chain output {
                type nat hook output priority -100; policy accept;
                ip daddr 127.0.0.1 tcp dport 6443 redirect to :6444
              }
            '';
          };
        };
      };
      firewall = {
        enable = true;
        extraReversePathFilterRules = "ip saddr 10.42.0.0/16 accept";
        extraInputRules = ''
          ip saddr ${management.cidr} tcp dport 22 accept
          ip saddr ${management.cidr} tcp dport 6443 accept
          ip saddr ${infrastructure.cidr} tcp dport { 22, 179, 2379, 2380, 5001, 6443, 6444, 9100, 10250, 4240 } accept
          ip saddr { ${infrastructure.cidr}, ${guestNodes} } udp dport 8472 accept
          ip saddr 10.42.0.0/16 tcp dport { 6443, 9100, 10250 } accept
          ip saddr { ${clients.cidr}, ${infrastructure.cidr}, ${load-balancers.cidr}, 10.42.0.0/16 } tcp dport { 8123, 21063 } accept
          ip saddr { ${management.cidr}, ${clients.cidr}, ${infrastructure.cidr}, ${load-balancers.cidr}, ${guest-iot.cidr}, 10.42.0.0/16 } tcp dport 8888 accept
          ip saddr ${infrastructure.cidr} udp dport 5353 accept
          ip saddr ${clients.cidr} udp dport 4002 accept
          ip6 saddr { fd42:20::/64, fd42:30::/64 } udp dport { 5353, 5540 } accept
        ''
        + lib.optionalString (cfg.role == "server") ''
          ip saddr { ${guestNodes} } tcp dport 6443 accept
        ''
        # etcd metrics (plain HTTP, --etcd-expose-metrics) for Prometheus only.
        # Its TSDB is a local PV pinned to homelab-05
        # (gitops/observability/kube-prometheus-stack/local-storage.yaml), and
        # Cilium masquerades pod traffic to another node's address as the
        # sending node's address, so every scrape arrives from homelab-05.
        + lib.optionalString (cfg.role == "server") ''
          ip saddr ${fleetInventory.hosts.homelab-05.address} tcp dport 2381 accept
        '';
      };
    };

    systemd.network = {
      enable = true;
      networks."30-infrastructure" = {
        matchConfig.Name = cfg.primaryInterface;
        networkConfig = {
          Address = "${cfg.nodeIp}/${lib.last (lib.splitString "/" network.cidr)}";
          DNS = [
            fleetInventory.hosts.adguard-netbird-01.address
            network.gateway
          ];
          Gateway = network.gateway;
          IPv6AcceptRA = true;
        };
        linkConfig.RequiredForOnline = "routable";
      };
    };

    # Uncached pulls must not depend on the AdGuard rewrite. The secondary
    # resolver (OPNsense at 10.0.30.1) has no override and answers with the
    # public Cloudflare addresses, which route through the tunnel and fail
    # large layers. Pin the registry and the npm cache to the NAS in
    # /etc/hosts so containerd and producer builds resolve them even when
    # AdGuard is down or slow.
    networking.hosts = {
      ${fleetInventory.hosts.nas-01.address} = [
        "registry.rupan.dev"
        "npm.rupan.dev"
      ];
    };

    services.k3s = {
      enable = true;
      role = cfg.role;
      clusterInit = if cfg.role == "server" then cfg.clusterInit else false;
      inherit (cfg) tokenFile;
      serverAddr = lib.mkIf (cfg.serverAddress != null) cfg.serverAddress;
      extraFlags =
        (
          if cfg.role == "server" then
            [
              "--node-ip=${cfg.nodeIp}"
              "--advertise-address=${cfg.nodeIp}"
              "--flannel-backend=none"
              "--disable-network-policy"
              "--cluster-cidr=10.42.0.0/16"
              "--service-cidr=10.43.0.0/16"
              "--disable-kube-proxy"
              "--disable=servicelb"
              "--disable=traefik"
              "--disable=local-storage"
              "--secrets-encryption"
              "--kube-apiserver-arg=audit-policy-file=/etc/rancher/k3s/audit-policy.json"
              "--kube-apiserver-arg=audit-log-path=/persist/k3s-audit/audit.log"
              "--kube-apiserver-arg=audit-log-maxage=7"
              "--kube-apiserver-arg=audit-log-maxbackup=5"
              "--kube-apiserver-arg=audit-log-maxsize=50"
            ]
          else
            [
              "--node-ip=${cfg.nodeIp}"
            ]
        )
        ++ [
          "--kubelet-arg=container-log-max-size=10Mi"
          "--kubelet-arg=container-log-max-files=5"
          "--kubelet-arg=image-gc-high-threshold=${toString cfg.imageGc.highThreshold}"
          "--kubelet-arg=image-gc-low-threshold=${toString cfg.imageGc.lowThreshold}"
          "--kubelet-arg=eviction-hard=memory.available<500Mi,nodefs.available<2Gi,imagefs.available<15Gi"
        ]
        ++ lib.optionals (cfg.role == "server") [
          "--etcd-snapshot-dir=/persist/etcd-snapshots"
          "--etcd-snapshot-retention=14"
          # The unit joins flags unescaped, so quote the whole word for systemd.
          "\"--etcd-snapshot-schedule-cron=0 3 * * *\""
          # Adds http://<node-ip>:2381 beside the loopback metrics listener.
          "--etcd-expose-metrics"
          # Commit etcd's backend every second, not every 100 ms. On btrfs each
          # commit rewrites metadata too, and this cut disk writes by 65% in a
          # replay of our write rate; the small control-plane SSDs wear out on
          # it. The WAL still syncs every write. Nanoseconds: k3s passes "1s"
          # through as a string, and etcd then refuses to start.
          "--etcd-arg=backend-batch-interval=1000000000"
        ]
        # Images come only from the local registry; registries.yaml rewrites
        # every upstream to it, so no default endpoint is a fallback.
        ++ [ "--disable-default-registry-endpoint" ]
        ++ lib.optional (cfg.role == "server" && cfg.registry.embeddedRegistry) "--embedded-registry";
    };

    environment.etc."rancher/k3s/audit-policy.json" = lib.mkIf (cfg.role == "server") {
      text = builtins.toJSON auditPolicy;
      mode = "0600";
    };

    systemd.services.k3s = {
      unitConfig.ConditionPathExists = lib.optional (!cfg.clusterInit) cfg.tokenFile ++ [
        cfg.registry.configFile
      ];
      serviceConfig.LoadCredential = "registries.yaml:${cfg.registry.configFile}";
      preStart = ''
        install -d -m 0700 /etc/rancher/k3s
        install -m 0600 "$CREDENTIALS_DIRECTORY/registries.yaml" /etc/rancher/k3s/registries.yaml
      '';
    };

    services.k3s.manifests = lib.mkIf (cfg.role == "server" && cfg.bootstrapCilium) {
      cilium.content = {
        apiVersion = "helm.cattle.io/v1";
        kind = "HelmChart";
        metadata = {
          name = "cilium";
          namespace = "kube-system";
        };
        spec = {
          bootstrap = true;
          chart = "cilium";
          createNamespace = false;
          repo = "https://helm.cilium.io";
          targetNamespace = "kube-system";
          version = "1.20.6";
          # operator.replicas stays at the chart default (2): the image
          # overrides used to replace the whole operator attribute set.
          valuesContent = builtins.toJSON {
            bgpControlPlane.enabled = true;
            envoy.image.override = "registry.rupan.dev/upstream/quay.io/cilium/cilium-envoy@sha256:1e8c95f83ea8b4837790e8277d0cacf585e8dfca29bcb0807967bc1a2c6e8411";
            image.override = "registry.rupan.dev/upstream/quay.io/cilium/cilium@sha256:1c74d06a0214bb81b427a4b1f975834664348aad8519b0a1b070b90a0db6fee7";
            ipam.operator.clusterPoolIPv4PodCIDRList = [ "10.42.0.0/16" ];
            ipv4NativeRoutingCIDR = "10.42.0.0/16";
            k8sServiceHost = "127.0.0.1";
            k8sServicePort = 6443;
            kubeProxyReplacement = true;
            operator.image.override = "registry.rupan.dev/upstream/quay.io/cilium/operator-generic@sha256:f921e4fa5085f5b9f4d58778e41abe523c67ddc06903968c28554506fb37ad6c";
            securityContext.capabilities.ciliumAgent = [
              "CHOWN"
              "KILL"
              "NET_ADMIN"
              "NET_RAW"
              "IPC_LOCK"
              "SYS_MODULE"
              "SYS_ADMIN"
              "SYS_RESOURCE"
              "DAC_OVERRIDE"
              "FOWNER"
              "SETGID"
              "SETUID"
              "SYSLOG"
              "NET_BIND_SERVICE"
            ];
          };
        };
      };
      bgp-peer.content = {
        apiVersion = "cilium.io/v2alpha1";
        kind = "CiliumBGPPeerConfig";
        metadata.name = "homelab-peer-config";
        spec.families = [
          {
            afi = "ipv4";
            safi = "unicast";
            advertisements.matchLabels.advertise = "bgp";
          }
        ];
      };
      bgp-cluster.content = {
        apiVersion = "cilium.io/v2alpha1";
        kind = "CiliumBGPClusterConfig";
        metadata.name = "homelab-opnsense";
        spec = {
          nodeSelector.matchExpressions = [
            {
              key = "node-role.kubernetes.io/control-plane";
              operator = "In";
              values = [ "true" ];
            }
          ];
          bgpInstances = [
            {
              name = "homelab";
              localASN = 64512;
              localPort = 179;
              peers = [
                {
                  name = "opnsense-vlan30";
                  peerAddress = network.gateway;
                  peerASN = 64513;
                  peerConfigRef.name = "homelab-peer-config";
                }
              ];
            }
          ];
        };
      };
      bgp-advertisement.content = {
        apiVersion = "cilium.io/v2alpha1";
        kind = "CiliumBGPAdvertisement";
        metadata = {
          name = "homelab-lb";
          labels.advertise = "bgp";
        };
        spec.advertisements = [
          {
            advertisementType = "Service";
            service.addresses = [ "LoadBalancerIP" ];
            selector.matchLabels.bgp-advertise = "true";
          }
        ];
      };
      lb-pool.content = {
        apiVersion = "cilium.io/v2alpha1";
        kind = "CiliumLoadBalancerIPPool";
        metadata.name = "vlan40-pool";
        # The VLAN 40 firewall rules and OPNsense BGP already cover the whole
        # /24; .10-.19 was full by 2026-11-23, so the pool runs to .99 and
        # leaves .100 and up unallocated.
        spec = {
          blocks = [
            {
              start = "10.0.40.10";
              stop = "10.0.40.99";
            }
          ];
        };
      };
      bgp-canary.content = {
        apiVersion = "v1";
        kind = "List";
        items = [
          {
            apiVersion = "apps/v1";
            kind = "Deployment";
            metadata = {
              name = "bgp-canary";
              namespace = "default";
            };
            spec = {
              replicas = 1;
              selector.matchLabels.app = "bgp-canary";
              template = {
                metadata.labels.app = "bgp-canary";
                spec.containers = [
                  {
                    name = "web";
                    image = "registry.rupan.dev/upstream/docker.io/library/nginx@sha256:65645c7bb6a0661892a8b03b89d0743208a18dd2f3f17a54ef4b76fb8e2f2a10";
                    ports = [ { containerPort = 80; } ];
                  }
                ];
              };
            };
          }
          {
            apiVersion = "v1";
            kind = "Service";
            metadata = {
              name = "bgp-canary";
              namespace = "default";
              labels.bgp-advertise = "true";
            };
            spec = {
              type = "LoadBalancer";
              loadBalancerClass = "io.cilium/bgp-control-plane";
              selector.app = "bgp-canary";
              ports = [ { port = 80; } ];
            };
          }
        ];
      };
    };

    systemd.tmpfiles.rules = [
      "d /persist/etc/ssh 0700 root root -"
      "d /persist/secrets 0700 root root -"
      "d /persist/etcd-snapshots 0700 root root -"
    ]
    ++ lib.optional (cfg.role == "server") "d /persist/k3s-audit 0700 root root -";

    environment.persistence."/persist" = {
      hideMounts = true;
      directories = [
        "/etc/rancher/node"
        "/var/lib/nixos"
        "/var/lib/rancher/k3s"
        # Kubelet root must live on disk, not the 4G tmpfs /. With it on
        # tmpfs, nodefs capacity is 4Gi and a single multi-GB write to
        # /root or /tmp (2026-10-09 woodpecker backups on homelab-04)
        # triggers DiskPressure evictions of every pinned pod.
        "/var/lib/kubelet"
        "/var/lib/systemd"
      ];
      files = [ "/etc/machine-id" ];
    };

    environment.systemPackages = with pkgs; [
      btrfs-progs
      curl
      ethtool
      kubectl
      nfs-utils
      tcpdump
    ];
  };
}
