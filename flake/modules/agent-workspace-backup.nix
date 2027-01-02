# Nightly image backup of the agent workspace VMs to the restic REST server on
# nas-01 (nas-restic.nix). The guests keep running: a btrfs snapshot freezes
# every disk at one instant, and a restored guest starts as after a power loss.
# See docs/runbooks/agent-workspaces.md (Backup and restore).
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.homelab.agentWorkspaceBackup;
  workspaces = config.services.agent-workspaces;
  user = "agent-workspaces";
  backup = pkgs.writeShellApplication {
    name = "agent-workspace-backup";
    runtimeInputs = [
      pkgs.btrfs-progs
      pkgs.coreutils
      pkgs.gnugrep
      pkgs.restic
    ];
    text = builtins.readFile ./agent_workspace_backup.sh;
  };
in
{
  options.homelab.agentWorkspaceBackup = {
    enable = lib.mkEnableOption "nightly restic backups of the agent workspace disks";
    startAt = lib.mkOption {
      type = lib.types.str;
      # After the night's other backups, which keep nas-01's one disk busy.
      default = "07:10";
      description = "systemd calendar expression; hosts share one repository, so stagger them.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = workspaces.enable && config.homelab.persistCapacity.enable;
        message = "homelab.agentWorkspaceBackup needs the workspaces it backs up and the textfile collector of homelab.persistCapacity";
      }
    ];

    # RESTIC_PASSWORD and RESTIC_REST_PASSWORD.
    sops.secrets."agent-workspace-backup.env".sopsFile =
      ../../secrets/shared/agent-workspace-backup.sops.yaml;

    systemd.services.agent-workspace-backup = {
      description = "Back up the agent workspace disks to nas-01";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      unitConfig.RequiresMountsFor = "/persist";
      # Activation must not stop a running backup and wait for a fresh one.
      restartIfChanged = false;
      environment = {
        BACKUP_HOST = config.networking.hostName;
        PERSIST = "/persist";
        WORKSPACES = lib.removePrefix "/persist/" (toString workspaces.storageRoot);
        METRICS = "/var/lib/persist-usage-metrics/agent_workspace_backup.prom";
        RESTIC_REPOSITORY = "rest:https://restic.rupan.dev/${user}/";
        RESTIC_REST_USERNAME = user;
        RESTIC_CACHE_DIR = "/var/cache/agent-workspace-backup";
        GOMAXPROCS = "2";
      };
      serviceConfig = {
        Type = "oneshot";
        ExecStart = lib.getExe backup;
        EnvironmentFile = config.sops.secrets."agent-workspace-backup.env".path;
        CacheDirectory = "agent-workspace-backup";
        UMask = "0077";
        TimeoutStartSec = "6h";
        Nice = 19;
        IOSchedulingClass = "idle";
        MemoryHigh = "1G";
      };
    };
    systemd.timers.agent-workspace-backup = {
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = cfg.startAt;
        # A new or changed timer proves itself soon after its deployment.
        OnActiveSec = "5min";
        Persistent = true;
      };
    };
  };
}
