{
  config,
  lib,
  pkgs,
  fleetInventory,
  ...
}:
let
  cfg = config.homelab.persistCapacity;
  gib = 1024 * 1024 * 1024;
  textfileDirectory = "/var/lib/persist-usage-metrics";
  docker = config.virtualisation.docker;
  dockerRoot = docker.daemon.settings.data-root or "/var/lib/docker";
  pressurePrune = docker.enable && cfg.dockerPruneBelowFreeGiB != null;
in
{
  options.homelab.persistCapacity = {
    enable = lib.mkEnableOption "bounded Nix retention and per-directory /persist usage metrics";

    systemGenerations = lib.mkOption {
      type = lib.types.ints.between 3 100;
      default = 20;
      description = ''
        NixOS system generations kept before each garbage collection, however
        old they are. The common 30-day age limit still applies on top.
      '';
    };

    gcDates = lib.mkOption {
      type = lib.types.str;
      default = "daily";
      description = "systemd calendar expression for nix-gc on this host.";
    };

    minFreeGiB = lib.mkOption {
      type = lib.types.ints.positive;
      default = 32;
      description = ''
        nix.settings.min-free in GiB: when free space falls below it during a
        build, the daemon collects unreachable store paths until max-free.
        An emergency floor; the scheduled collection is the regular path.
      '';
    };

    maxFreeGiB = lib.mkOption {
      type = lib.types.ints.positive;
      default = 64;
      description = "nix.settings.max-free in GiB, the target of a min-free collection.";
    };

    usageTrees = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [
        "/persist:2"
        "/persist/var/lib/rancher:4"
        "/persist/docker:3"
        "/nix/store:0"
        "/var/log:0"
      ];
      description = ''
        PATH:DEPTH walks for homelab_path_disk_usage_bytes. Direct children are
        always published; deeper directories only from 1 GiB.
      '';
    };

    extentPaths = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "/persist/monero" ];
      description = ''
        btrfs paths whose allocated and referenced extent bytes are published
        (compsize). Files rewritten in place, such as an LMDB database on a
        copy-on-write filesystem, can keep extents allocated that no file
        references any more.
      '';
    };

    dockerPruneBelowFreeGiB = lib.mkOption {
      type = lib.types.nullOr lib.types.ints.positive;
      default = 110;
      description = ''
        When the Docker data root has less free space than this, prune images
        and build cache unused for two hours. CI build cache swung by up to
        70 GiB a day on homelab-04 against a daily prune of anything older than
        48 hours, and pushed /persist past its 90% alert. Null disables
        the check.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.maxFreeGiB > cfg.minFreeGiB;
        message = "homelab.persistCapacity.maxFreeGiB must exceed minFreeGiB.";
      }
    ];

    # A host whose system closure changes on most commits gains several
    # generations a day; the weekly 30-day sweep in common-base.nix kept 193
    # of them (42.5 GiB of closures) on homelab-04 in November 2026.
    nix.gc.dates = lib.mkForce cfg.gcDates;
    # Non-fatal: a failed unit makes the next switch exit 4 and blocks
    # deployment; homelab_nix_system_generations shows a stalled trim.
    systemd.services.nix-gc.preStart = ''
      ${config.nix.package.out}/bin/nix-env --profile /nix/var/nix/profiles/system \
        --delete-generations +${toString cfg.systemGenerations} \
        || echo "nix-gc: trimming system generations failed; collecting anyway" >&2
    '';
    nix.settings = {
      min-free = cfg.minFreeGiB * gib;
      max-free = cfg.maxFreeGiB * gib;
    };

    # Host metrics, scraped as homelab-04-node (kube-prometheus-stack). Port
    # 9100 belongs to the k3s node-exporter DaemonSet.
    services.prometheus.exporters.node = {
      enable = true;
      port = 9101;
      enabledCollectors = [
        "systemd"
        "filesystem"
        "textfile"
      ];
      extraFlags = [
        "--collector.disable-defaults"
        "--collector.textfile.directory=${textfileDirectory}"
      ];
      openFirewall = false;
    };
    networking.firewall.extraInputRules = lib.mkAfter ''
      ip saddr { ${fleetInventory.networks.infrastructure.cidr}, 10.42.0.0/16 } tcp dport 9101 accept
    '';
    systemd.tmpfiles.rules = [ "d ${textfileDirectory} 0755 root root -" ];

    systemd.services.persist-usage-metrics = {
      description = "Publish per-directory /persist disk usage";
      after = [ "local-fs.target" ];
      path = [
        pkgs.btrfs-progs
        pkgs.compsize
        pkgs.coreutils
      ];
      serviceConfig = {
        Type = "oneshot";
        ExecStart = lib.escapeShellArgs (
          [
            "${pkgs.python3}/bin/python3"
            "${./persist_usage.py}"
            "--output"
            textfileDirectory
            "--filesystem"
            "/persist"
          ]
          ++ lib.concatMap (path: [
            "--extents"
            path
          ]) cfg.extentPaths
          ++ lib.concatMap (tree: [
            "--tree"
            tree
          ]) cfg.usageTrees
        );
        Nice = 19;
        IOSchedulingClass = "idle";
        TimeoutStartSec = "30min";
      };
    };
    systemd.timers.persist-usage-metrics = {
      description = "Two-hourly /persist disk usage walk";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "10min";
        OnCalendar = "*-*-* 00/2:17:00";
        Persistent = true;
      };
    };

    # Only under pressure, so CI otherwise keeps two days of cache. Images and
    # cache touched in the last two hours stay: a release builds, tests and
    # then pushes the same image. Not `system prune`, which also deletes the
    # idle CI deploy network.
    systemd.services.docker-pressure-prune = lib.mkIf pressurePrune {
      description = "Prune idle Docker images and build cache when disk space is low";
      after = [ "docker.service" ];
      path = [
        docker.package
        pkgs.coreutils
      ];
      serviceConfig.Type = "oneshot";
      # Prune failures are logged, not raised, like nix-gc: a failed unit makes
      # the next switch exit 4 and blocks deployment.
      script = ''
        avail() { df --output=avail -B1 ${lib.escapeShellArg dockerRoot} | tail -n 1; }
        before=$(avail)
        if [ "$before" -ge ${toString (cfg.dockerPruneBelowFreeGiB * gib)} ]; then
          exit 0
        fi
        docker image prune --all --force --filter until=2h --filter label!=homelab.ci-job || true
        docker builder prune --all --force --filter until=2h || true
        echo "docker-pressure-prune: $((before >> 30)) GiB free before, $(($(avail) >> 30)) GiB after"
      '';
    };
    systemd.timers.docker-pressure-prune = lib.mkIf pressurePrune {
      description = "Check Docker disk pressure every five minutes";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnBootSec = "5min";
        OnUnitActiveSec = "5min";
      };
    };
  };
}
