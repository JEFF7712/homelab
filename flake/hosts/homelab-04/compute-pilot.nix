{ pkgs, lib, ... }:
let
  name = "compute-pilot";
  reservation = "/sys/fs/cgroup/kubepods.slice/kubepods-burstable.slice/kubepods-burstable-pod8e069421_ad85_440f_ad5a_5dccd53f59a9.slice/cgroup.events";
  digest = "8a0e0d0942e83bc76c9a59d259df53edd093c1b626f4c76e996f5aa64364139c";
  run = pkgs.writeShellScript "compute-pilot" ''
    set -euo pipefail
    reserved() { grep -qx 'populated 1' ${reservation}; }
    reserved || exit 1
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    cd "$work"
    curl --noproxy '*' --fail --silent --show-error --max-time 10 --max-filesize 65536 \
      http://10.42.3.104:8891/pilot.sh -o pilot.sh
    printf '%s  pilot.sh\n' ${digest} | sha256sum -c -
    reserved || exit 1
    bash pilot.sh --reserved-gpu &
    child=$!
    while kill -0 "$child" 2>/dev/null; do
      reserved || exit 1
      sleep 1
    done
    wait "$child"
    printf '%s\n' 'Standalone GPU pilot passed'
  '';
in
{
  users.groups.${name} = { };
  users.users.${name} = {
    isNormalUser = true;
    group = name;
    linger = true;
    hashedPassword = "!";
    shell = "${pkgs.shadow}/bin/nologin";
    home = "/home/${name}";
    homeMode = "0700";
    autoSubUidGidRange = true;
  };

  systemd.user.services.${name} = {
    description = "Bounded rootless compute acceptance test";
    wantedBy = [ "default.target" ];
    unitConfig = {
      ConditionUser = name;
      ConditionPathExists = reservation;
    };
    environment.PATH = lib.mkForce (
      "/run/wrappers/bin:/run/current-system/sw/bin:"
      + lib.makeBinPath [
        pkgs.python3
        pkgs.openssl
        pkgs.curl
        pkgs.bash
        pkgs.coreutils
        pkgs.gnugrep
        pkgs.gnutar
        pkgs.gzip
      ]
    );
    serviceConfig = {
      ExecStart = run;
      Delegate = true;
      RuntimeMaxSec = 300;
      TimeoutStopSec = 15;
      Restart = "no";
      MemoryMax = "1G";
      CPUQuota = "100%";
      TasksMax = 128;
      UMask = "0077";
    };
  };
}
