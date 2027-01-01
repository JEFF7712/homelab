{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.homelab.woodpecker;
  python = pkgs.python313.withPackages (p: [
    p.pyyaml
    p.cryptography
  ]);
  # Publish operations reach this host only through this forced command, so
  # their key runs the deployed worker and nothing else, never root.
  serviceReleaseSource = pkgs.runCommand "service-release-source" { } ''
    mkdir -p $out/scripts/ci
    cp ${../../scripts/ci/service_release.py} $out/scripts/ci/service_release.py
    touch $out/scripts/__init__.py $out/scripts/ci/__init__.py
  '';
  serviceReleaseWorker = pkgs.writeShellScript "service-release-worker" ''
    export PATH=/run/current-system/sw/bin
    cd /persist/service-release-ci
    exec env PYTHONPATH=${serviceReleaseSource} ${pkgs.python3}/bin/python3 -m scripts.ci.service_release worker
  '';
  # Deploy-tier jobs take their catalog group's lock from this service
  # (scripts/ci/oplock.py); only their Docker network may reach it.
  oplockSource = pkgs.runCommand "woodpecker-oplock-source" { } ''
    mkdir -p $out/scripts/ci
    cp ${../../scripts/ci/oplock.py} $out/scripts/ci/oplock.py
    touch $out/scripts/__init__.py $out/scripts/ci/__init__.py
  '';
  # The authority baseline records every protected path and .nix file
  # (snapshot() in scripts/ci/deployment_risk.py). Its input holds only those
  # files, so a commit that touches neither leaves this host's system
  # unchanged. The prefixes are read from the tuples snapshot() itself uses,
  # and snapshot() selects within this set, so the baseline is the same.
  pythonTuple =
    file: name:
    let
      lines = lib.splitString "\n" (builtins.readFile file);
      start = lib.lists.findFirstIndex (line: line == "${name} = (") null lines;
      rest = lib.drop (start + 1) lines;
      end = lib.lists.findFirstIndex (line: line == ")") null rest;
      entry =
        line:
        let
          literal = builtins.match " *\"([^\"]+)\", *" line;
        in
        if literal != null then
          literal
        else if builtins.match " *(#.*)?" line != null then
          [ ]
        else
          throw "woodpecker.nix: cannot read ${name} line '${line}' in ${baseNameOf file}";
    in
    if start == null || end == null then
      throw "woodpecker.nix: ${name} tuple not found in ${baseNameOf file}"
    else
      lib.concatMap entry (lib.take end rest);
  authorityPrefixes =
    pythonTuple ../../scripts/ci/deployment_risk.py "RUNTIME_PATHS"
    ++ pythonTuple ../../scripts/verifier/enforcement.py "ENFORCEMENT_PATHS"
    ++ pythonTuple ../../scripts/verifier/enforcement.py "DATA_PATHS";
  authoritySource =
    let
      root = ../..;
      relative = path: lib.removePrefix (toString root + "/") (toString path);
    in
    lib.fileset.toSource {
      inherit root;
      fileset = lib.fileset.fromSource (
        lib.cleanSourceWith {
          src = root;
          name = "authority-source";
          filter =
            path: type:
            !(builtins.elem (baseNameOf path) [
              ".git"
              ".worktrees"
              ".agent-state"
              "__pycache__"
            ])
            && (
              type == "directory"
              || lib.hasSuffix ".nix" (relative path)
              || lib.any (prefix: lib.hasPrefix prefix (relative path)) authorityPrefixes
            );
        }
      );
    };
  deployNetwork = "ci-deploy";
  deployBridge = "br-cideploy";
  ensureDeployNetwork = ''
    docker network inspect ${deployNetwork} >/dev/null 2>&1 || docker network create \
      --driver bridge --subnet 10.255.31.0/24 --gateway 10.255.31.1 \
      -o com.docker.network.bridge.name=${deployBridge} ${deployNetwork}
  '';
  oplockPort = 8031;
  policySource = pkgs.runCommand "woodpecker-policy-source" { } ''
    mkdir -p $out/scripts/ci $out/scripts/verifier $out/config/ci
    cp ${../../scripts/verifier/enforcement.py} $out/scripts/verifier/enforcement.py
    cp ${../../scripts/verifier/freshness.py} $out/scripts/verifier/freshness.py
    cp ${../../config/ci/projectctl-contracts.json} $out/config/ci/projectctl-contracts.json
    cp ${../../scripts/ci/policy.py} $out/scripts/ci/policy.py
    cp ${../../scripts/ci/deployment_source.py} $out/scripts/ci/deployment_source.py
    cp ${../../config/ci/ship-routes.json} $out/config/ci/ship-routes.json
    cp ${../../config/ci/schedules.json} $out/config/ci/schedules.json
    cp ${../../scripts/ci/deployment_risk.py} $out/scripts/ci/deployment_risk.py
    PYTHONPATH=$out ${python}/bin/python -m scripts.ci.deployment_risk ${authoritySource} > $out/authority-baseline.json
    cp ${../../scripts/ci/applications.py} $out/scripts/ci/applications.py
    cp ${../../scripts/ci/build_users.py} $out/scripts/ci/build_users.py
    cp ${../../scripts/ci/development_projects.py} $out/scripts/ci/development_projects.py
    cp ${../../scripts/ci/static_site.py} $out/scripts/ci/static_site.py
    cp ${../../scripts/ci/static_release.py} $out/scripts/ci/static_release.py
    cp ${../../scripts/ci/python_service.py} $out/scripts/ci/python_service.py
    cp ${../../scripts/ci/dotnet_service.py} $out/scripts/ci/dotnet_service.py
    cp ${../../scripts/ci/node_service.py} $out/scripts/ci/node_service.py
    cp ${../../scripts/ci/nixos_config.py} $out/scripts/ci/nixos_config.py
    cp ${../../scripts/ci/firmware.py} $out/scripts/ci/firmware.py
    cp ${../../scripts/ci/dockerfile_supply.py} $out/scripts/ci/dockerfile_supply.py
    cp ${../../scripts/ci/container_release.py} $out/scripts/ci/container_release.py
    cp ${../../scripts/ci/node_release.py} $out/scripts/ci/node_release.py
    cp ${../../scripts/ci/dotnet_release.py} $out/scripts/ci/dotnet_release.py
    touch $out/scripts/__init__.py $out/scripts/ci/__init__.py $out/scripts/verifier/__init__.py
    PYTHONPATH=$out ${python}/bin/python -c ${lib.escapeShellArg ''
      from pathlib import Path
      from scripts.ci.applications import load_catalog, configuration

      applications = load_catalog(Path("${../../config/ci/applications.json}"))
      for app in applications:
          if app.woodpecker_repository_id is None:
              continue
          owner, name = app.repository.split("/")
          request = {
              "repo": {"id": app.woodpecker_repository_id, "owner": owner, "name": name},
              "pipeline": {
                  "event": "push",
                  "ref": "refs/heads/" + app.default_branch,
                  "commit": "0" * 40,
                  "number": 1,
                  "from_fork": False,
              },
          }
          generated = configuration(request, applications)
          if app.release_kind != "none":
              assert any(item["name"] == "application-release.yaml" for item in generated["configs"]), app.id

      from scripts.ci.development_projects import load_development_projects
      load_development_projects(Path("${../../config/ci/projects.json}"))
    ''}
  '';
  sandboxModule = config.homelab.woodpeckerSandbox;
  capacity = (import ./woodpecker-capacity.nix).homelab-04;
  agent = tier: count: cpus: {
    enable = true;
    package = sandboxModule.agentPackage;
    extraGroups = [ "docker" ];
    environment = {
      WOODPECKER_SERVER = "127.0.0.1:9000";
      WOODPECKER_BACKEND = "docker";
      DOCKER_HOST = "unix:///run/docker.sock";
      WOODPECKER_AGENT_LABELS = "tier=${tier},type=docker,platform=linux/amd64${
        lib.optionalString (tier == "sandbox") ",backstop=true"
      }";
      WOODPECKER_MAX_WORKFLOWS = toString count;
      WOODPECKER_HEALTHCHECK = "false";
      WOODPECKER_BACKEND_DOCKER_LIMIT_MEM = "8589934592";
      WOODPECKER_BACKEND_DOCKER_LIMIT_CPU_QUOTA = toString (cpus * 100000);
    };
    environmentFile = [ config.sops.secrets."woodpecker-agent-${tier}.env".path ];
  };
  # Pipeline retention: every repository keeps 30 days of pipelines, and
  # always its newest 50 (woodpecker_retention.py).
  retention = {
    olderThan = "720h";
    keepMin = 50;
    # Seconds for a whole run; the unit's start timeout is an hour above it.
    deadline = 5 * 3600;
    runtimeDirectory = "/run/woodpecker-retention";
    # The host node exporter's textfile collector (persist-capacity.nix).
    textfileDirectory = "/var/lib/persist-usage-metrics";
  };
  moduleHistory = "${retention.textfileDirectory}/woodpecker_modules.json";
  publishRetentionMetrics = pkgs.writeShellScript "woodpecker-retention-publish" ''
    set -eu
    ${pkgs.coreutils}/bin/install -m 0644 ${retention.runtimeDirectory}/woodpecker_retention.prom \
      ${retention.textfileDirectory}/.woodpecker_retention.prom.tmp
    ${pkgs.coreutils}/bin/mv -f ${retention.textfileDirectory}/.woodpecker_retention.prom.tmp \
      ${retention.textfileDirectory}/woodpecker_retention.prom
  '';
in
{
  imports = [ ./woodpecker-sandbox.nix ];

  options.homelab.woodpecker = {
    enable = lib.mkEnableOption "Woodpecker CI with server-owned container execution policy";
    authority = lib.mkOption {
      type = lib.types.raw;
      readOnly = true;
      internal = true;
      default = {
        prefixes = authorityPrefixes;
        source = authoritySource;
      };
      description = "Protected prefixes and the narrowed source the authority baseline is computed from.";
    };
  };

  config = lib.mkIf cfg.enable {
    homelab.woodpeckerSandbox.acceptTunnel = true;
    # 22G on a 32G host with agent VMs and GPU pods hit MemoryMax millions
    # of times and swapped. The kubelet reserves typical CI use (8G); the
    # rest of this cap overlaps pod memory only when both peak.
    systemd.slices.ci.sliceConfig = {
      MemoryHigh = "10G";
      MemoryMax = "12G";
      CPUQuota = "1000%";
      CPUWeight = 50;
    };
    virtualisation.docker = {
      enable = true;
      daemon.settings."cgroup-parent" = "ci.slice";
      daemon.settings."data-root" = "/persist/docker";
      # Every other host keeps OPNsense as the second resolver; with AdGuard
      # alone, an AdGuard outage took name resolution from every CI job.
      daemon.settings.dns = [
        "10.0.30.10"
        "10.0.30.1"
      ];
      # Containers have no IPv6, so AAAA answers are never used. Under
      # concurrent lookups the parallel AAAA query is intermittently lost and
      # glibc waits out a 4s timeout per lookup; A-only lookups never stall.
      daemon.settings."dns-opts" = [ "no-aaaa" ];
      # Docker pushes each layer as one PUT and then waits for zot, which
      # hashes and dedupes the blob on nas-01's single-HDD pool before it
      # answers. Five large layers at once took longer than Docker waits for
      # the response headers (song-timeline, pipelines 23041 and 23064);
      # one at a time each answer comes back in seconds.
      daemon.settings."max-concurrent-uploads" = 1;
      # Without --all, system prune only drops dangling images, so tagged CI
      # build images accumulated to ~90G on the shared /persist disk.
      autoPrune = {
        enable = true;
        dates = "daily";
        flags = [
          "--all"
          "--filter"
          "until=48h"
        ];
      };
    };
    sops.secrets =
      lib.listToAttrs (
        map (
          tier:
          lib.nameValuePair "woodpecker-agent-${tier}.env" {
            restartUnits = [ "woodpecker-agent-${tier}.service" ];
          }
        ) (builtins.attrNames config.services.woodpecker-agents.agents)
      )
      // {
        "woodpecker-server.env".restartUnits = [ "woodpecker-server.service" ];
        "woodpecker-clone.env" = {
          sopsFile = ../../secrets/woodpecker-clone.sops.env;
          format = "dotenv";
          key = "";
          restartUnits = [ "woodpecker-server.service" ];
        };
        "woodpecker-policy.env".restartUnits = [ "woodpecker-policy.service" ];
        # Personal token of woodpecker-retention, a Woodpecker admin that is
        # not an operator: listing every repository needs Woodpecker admin
        # and deleting a pipeline needs repo admin. See ci-pipelines.md.
        woodpecker-retention-token = { };
      };
    assertions = [
      {
        assertion = lib.elem "--collector.textfile.directory=${retention.textfileDirectory}" config.services.prometheus.exporters.node.extraFlags;
        message = "woodpecker-retention publishes to ${retention.textfileDirectory}, which the node exporter's textfile collector must read (homelab.persistCapacity).";
      }
    ];
    users.users.woodpecker = {
      isSystemUser = true;
      group = "woodpecker";
      home = "/persist/woodpecker";
    };
    users.groups.woodpecker = { };
    users.users.service-release = {
      isSystemUser = true;
      group = "service-release";
      extraGroups = [ "docker" ];
      home = "/persist/service-release-ci";
      shell = pkgs.bash;
      openssh.authorizedKeys.keys = [
        "restrict,command=\"${serviceReleaseWorker}\" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBwyZ04cW036w14eDJ4QHjRrVxYfp0bvSzVumZdVWK8C service-release-ci"
      ];
    };
    users.groups.service-release = { };
    systemd.tmpfiles.rules = [
      "d /persist/woodpecker 0750 woodpecker woodpecker -"
      "d /persist/woodpecker/server-data 0700 woodpecker woodpecker -"
      "d /persist/woodpecker/manual-backups 0700 root root -"
      "d /persist/service-release-ci 0700 service-release service-release -"
    ];
    services.woodpecker-server = {
      enable = true;
      package = pkgs.woodpecker-server.overrideAttrs (old: {
        # Woodpecker 3.21 requires cgo and the sqlite tag for its sqlite3 driver.
        tags = (old.tags or [ ]) ++ [ "sqlite" ];
        env = (old.env or { }) // {
          CGO_ENABLED = "1";
        };
        patches = (old.patches or [ ]) ++ [
          ../patches/woodpecker-deployment-policy.patch
          ../patches/woodpecker-clone-identity.patch
          ../patches/woodpecker-forgejo-visibility.patch
        ];
        postCheck = (old.postCheck or "") + ''
          go test -tags sqlite ./server/forge/gitea -run '^(TestNetrcCloneAccount|TestForgejoVisibilityReconciliation)$'
          go test -tags sqlite ./server/store/datastore -run '^TestCreatePipelineRetriesSQLiteLocks$'
        '';
      });
      environment = {
        WOODPECKER_HOST = "http://ci.internal:8000";
        WOODPECKER_SERVER_ADDR = ":8000";
        WOODPECKER_GRPC_ADDR = "127.0.0.1:9000";
        WOODPECKER_GITEA = "true";
        WOODPECKER_GITEA_URL = "https://git.rupan.dev";
        WOODPECKER_GITEA_CLIENT = "0b07d9b0-bd0a-4634-a0d3-a47f8c2229fb";
        WOODPECKER_OPEN = "false";
        WOODPECKER_STATUS_CONTEXT = "ci/woodpecker";
        WOODPECKER_STATUS_CONTEXT_FORMAT = "{{ .context }}/{{ .workflow }}";
        WOODPECKER_ADMIN = "rupan";
        WOODPECKER_DATABASE_DRIVER = "sqlite3";
        WOODPECKER_DATABASE_DATASOURCE = "/persist/woodpecker/server-data/woodpecker.sqlite";
        WOODPECKER_CONFIG_EXTENSION_ENDPOINT = "http://127.0.0.1:8010/config";
        WOODPECKER_CONFIG_EXTENSION_EXCLUSIVE = "true";
        WOODPECKER_CONFIG_EXTENSION_NETRC = "true";
        WOODPECKER_DEFAULT_CLONE_PLUGIN = "registry.rupan.dev/upstream/docker.io/woodpeckerci/plugin-git@sha256:b8d2401997be68ec25d62bd753fe5d30236e029fe007a5e823177e0e485ae205";
        WOODPECKER_EXTENSIONS_ALLOWED_HOSTS = "loopback";
      };
      environmentFile = [
        config.sops.secrets."woodpecker-server.env".path
        config.sops.secrets."woodpecker-clone.env".path
      ];
    };
    systemd.services.woodpecker-server.serviceConfig = {
      DynamicUser = lib.mkForce false;
      User = "woodpecker";
      Group = "woodpecker";
      Slice = "ci.slice";
      ReadWritePaths = [ "/persist/woodpecker" ];
      WorkingDirectory = lib.mkForce "/persist/woodpecker";
    };
    systemd.services.woodpecker-policy = {
      wantedBy = [ "multi-user.target" ];
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      environment.PYTHONPATH = toString policySource;
      environment.CI_MODULE_HISTORY = moduleHistory;
      path = [ pkgs.git ];
      serviceConfig = {
        ExecStart = "${python}/bin/python -m scripts.ci.policy --catalog ${../../config/ci/operations.json} --applications ${../../config/ci/applications.json} --projects ${../../config/ci/projects.json} --public-key %d/signature-public.pem --mirror %S/woodpecker-policy/homelab.git --authority-baseline ${policySource}/authority-baseline.json";
        StateDirectory = "woodpecker-policy";
        LoadCredential = "signature-public.pem:/persist/woodpecker/signature-public.pem";
        EnvironmentFile = config.sops.secrets."woodpecker-policy.env".path;
        DynamicUser = true;
        Restart = "on-failure";
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        NoNewPrivileges = true;
      };
    };
    # Slot counts and CPUs live in woodpecker-capacity.nix, which agents tune.
    services.woodpecker-agents.agents = {
      # Validation and cache-publish build NixOS VM checks, so both tiers get
      # KVM.
      sandbox = lib.recursiveUpdate (agent "sandbox" capacity.sandbox.slots capacity.sandbox.cpus) {
        environment.WOODPECKER_BACKEND_DOCKER_DEVICES = sandboxModule.kvmDevice;
      };
      trusted = lib.recursiveUpdate (agent "trusted" capacity.trusted.slots capacity.trusted.cpus) {
        environment.WOODPECKER_BACKEND_DOCKER_DEVICES = sandboxModule.kvmDevice;
      };
      # Deploy containers join the deploy network, the only one that reaches
      # the operation lock service.
      deploy = lib.recursiveUpdate (agent "deploy" capacity.deploy.slots capacity.deploy.cpus) {
        environment.WOODPECKER_BACKEND_DOCKER_NETWORK = deployNetwork;
      };
    };
    systemd.services.woodpecker-agent-sandbox.serviceConfig.Restart = lib.mkForce "always";
    systemd.services.woodpecker-agent-trusted.serviceConfig.Restart = lib.mkForce "always";
    systemd.services.woodpecker-agent-deploy = {
      serviceConfig.Restart = lib.mkForce "always";
      requires = [ "ci-deploy-network.service" ];
      after = [ "ci-deploy-network.service" ];
    };
    systemd.services.ci-deploy-network = {
      description = "Docker network for deploy-tier CI containers";
      requires = [ "docker.service" ];
      after = [ "docker.service" ];
      path = [ config.virtualisation.docker.package ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
      };
      script = ensureDeployNetwork;
    };
    # Catch up on activation without waiting until midnight. Keep Docker volumes.
    systemd.timers.docker-prune.timerConfig.OnActiveSec = "2min";
    # The daily system prune deletes every network without a container,
    # including an idle deploy network, and the oneshot above stays active, so
    # nothing recreated it and deploy jobs failed to start (2026-11-23).
    systemd.services.docker-prune = {
      path = [ config.virtualisation.docker.package ];
      postStart = ensureDeployNetwork;
    };
    # Woodpecker cannot limit a catalog group to one running operation, so
    # operations hold the group's lock here for the life of a connection.
    systemd.services.woodpecker-oplock = {
      description = "Per-group locks for CI operations";
      wantedBy = [ "multi-user.target" ];
      after = [ "network.target" ];
      environment.PYTHONPATH = toString oplockSource;
      serviceConfig = {
        ExecStart = "${python}/bin/python -m scripts.ci.oplock --port ${toString oplockPort}";
        DynamicUser = true;
        Restart = "always";
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        NoNewPrivileges = true;
      };
    };
    systemd.timers.woodpecker-latency = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "2min";
        OnUnitInactiveSec = "5min";
      };
    };
    systemd.services.woodpecker-latency = {
      description = "Collect branch validation latency and module estimates";
      after = [ "woodpecker-server.service" ];
      serviceConfig = {
        Type = "oneshot";
        DynamicUser = true;
        RuntimeDirectory = "woodpecker-latency";
        RuntimeDirectoryPreserve = "yes";
        LoadCredential = "woodpecker-token:${config.sops.secrets.woodpecker-retention-token.path}";
        ExecStart = "${pkgs.python3}/bin/python3 ${./woodpecker_latency.py} %d/woodpecker-token";
        ExecStartPost = "+${pkgs.writeShellScript "publish-ci-latency" ''
          set -eu
          cd ${retention.textfileDirectory}
          # DynamicUser hides the preserved runtime directory from the policy service.
          ${pkgs.coreutils}/bin/install -m 0644 /run/woodpecker-latency/modules.json .modules.tmp
          ${pkgs.coreutils}/bin/mv -f .modules.tmp ${moduleHistory}
          ${pkgs.coreutils}/bin/install -m 0644 /run/woodpecker-latency/latency.prom .latency.tmp
          ${pkgs.coreutils}/bin/mv -f .latency.tmp woodpecker_latency.prom
        ''}";
        TimeoutStartSec = "2min";
        MemoryMax = "384M";
        Nice = 15;
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        IPAddressAllow = "localhost";
        IPAddressDeny = "any";
        RestrictAddressFamilies = [ "AF_INET" ];
      };
    };

    # Woodpecker 3 keeps every pipeline's logs forever; this purges pipelines
    # older than 30 days in every repository it knows, keeping each
    # repository's newest 50 whatever their age. The server refuses to delete
    # running, pending or blocked pipelines. A failed purge never fails the
    # unit (a failed unit makes switch-to-configuration exit 4 and blocks
    # deployment): homelab_woodpecker_retention_success reports it instead.
    systemd.services.woodpecker-retention = {
      description = "Purge Woodpecker pipelines older than 30 days";
      after = [ "woodpecker-server.service" ];
      # A deploy during a long first run must not cut it short.
      restartIfChanged = false;
      serviceConfig = {
        Type = "oneshot";
        ExecStart =
          "-"
          + lib.escapeShellArgs [
            "${pkgs.python3}/bin/python3"
            "${./woodpecker_retention.py}"
            "--server"
            "http://127.0.0.1:8000"
            "--token-file"
            "%d/woodpecker-token"
            "--cli"
            "${pkgs.woodpecker-cli}/bin/woodpecker-cli"
            "--older-than"
            retention.olderThan
            "--keep-min"
            (toString retention.keepMin)
            "--output"
            retention.runtimeDirectory
            "--work-dir"
            retention.runtimeDirectory
            "--deadline"
            (toString retention.deadline)
          ];
        # Root only moves the finished textfile into the collector directory.
        ExecStartPost = "-+${publishRetentionMetrics}";
        TimeoutStartSec = "${toString (retention.deadline + 3600)}s";
        DynamicUser = true;
        LoadCredential = "woodpecker-token:${config.sops.secrets.woodpecker-retention-token.path}";
        RuntimeDirectory = "woodpecker-retention";
        UMask = "0077";
        Nice = 19;
        IOSchedulingClass = "idle";
        CPUSchedulingPolicy = "idle";
        # Only the server on loopback.
        IPAddressAllow = "localhost";
        IPAddressDeny = "any";
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
        ];
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectKernelTunables = true;
        ProtectKernelModules = true;
        ProtectKernelLogs = true;
        ProtectControlGroups = true;
        ProtectClock = true;
        ProtectHostname = true;
        ProtectProc = "invisible";
        ProcSubset = "pid";
        NoNewPrivileges = true;
        CapabilityBoundingSet = "";
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        SystemCallArchitectures = "native";
        SystemCallFilter = [
          "@system-service"
          "~@privileged"
        ];
        # A filtered call fails instead of killing the process.
        SystemCallErrorNumber = "EPERM";
      };
    };
    systemd.timers.woodpecker-retention = {
      description = "Daily Woodpecker pipeline retention";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        # Local time (America/Chicago): clear of the 02:40 database dump, the
        # hourly (:00) and two-hourly (:30) platform backups and the :17
        # usage walk.
        OnCalendar = "*-*-* 04:40:00";
        # Also 20 minutes after the timer starts (boot, or the deploy that
        # adds or changes it), so a new schedule takes effect without waiting
        # a day; a purge is idempotent.
        OnActiveSec = "20min";
        Persistent = true;
      };
    };
    networking.firewall.allowedTCPPorts = [ 8000 ];
    # deploy-ci-host steps SSH to this host's own address. That traffic is
    # delivered locally from the step's Docker bridge with a container source
    # address, so the 10.0.30.0/24 SSH rule never matches it. Steps already
    # reach SSH on every other fleet host through the masquerade.
    # Only deploy-tier containers may take operation locks, so sandbox jobs
    # running pull request code cannot hold one to stall deployments.
    networking.firewall.extraInputRules = ''
      iifname { "docker0", "br-*" } tcp dport 22 accept
      iifname "${deployBridge}" tcp dport ${toString oplockPort} accept
    '';
    # CI containers masquerade as this host, which every NFS export trusts
    # with AUTH_SYS and no_root_squash. No job needs NFS, so a sandbox step
    # cannot read or write cluster volumes as root.
    networking.nftables.tables.ci-container-egress = {
      family = "inet";
      content = ''
        chain forward {
          type filter hook forward priority filter - 10; policy accept;
          iifname { "docker0", "br-*" } ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 } meta l4proto { tcp, udp } th dport { 111, 2049 } counter drop
        }
      '';
    };
    networking.hosts = {
      "192.168.1.1" = [ "OPNsense.internal" ];
      # registry.rupan.dev is pinned in k3s-server.nix, which every
      # woodpecker host also enables, so it is not repeated here.
      "10.0.30.20" = [
        "git.internal"
        "git.rupan.dev"
        "s3.internal"
      ];
      "10.0.30.14" = [ "ci.internal" ];
    };
  };
}
