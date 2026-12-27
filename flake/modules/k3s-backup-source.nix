{
  config,
  pkgs,
  ...
}:
{
  imports = [ ./backup-reader.nix ];

  systemd.services.k3s-backup-prep = {
    description = "Prepare k3s etcd snapshots and server tokens for external backup";
    after = [ "k3s.service" ];
    unitConfig.RequiresMountsFor = [ "/persist" ];
    path = [
      config.services.k3s.package
      pkgs.etcd
    ];
    serviceConfig = {
      Type = "oneshot";
      TimeoutStartSec = "15min";
      UMask = "0077";
      ExecStart = "${pkgs.python3}/bin/python ${../../scripts/k3s_backup_source.py} prepare";
    };
  };

  systemd.timers.k3s-backup-prep = {
    description = "Timer to prepare k3s etcd snapshots for external backup";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnCalendar = "03:15:00";
      Persistent = true;
    };
  };
}
