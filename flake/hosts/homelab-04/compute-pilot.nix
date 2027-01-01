{ pkgs, lib, ... }:
let
  name = "compute-pilot";
  # An active reservation supplies podUid, podIP, the pinned public ca file
  # and the reviewed bundle sha256. Retire it as soon as the run finishes.
  allocation = null;
  armed = allocation != null;
  pod = lib.replaceStrings [ "-" ] [ "_" ] allocation.podUid;
  reservation = "/sys/fs/cgroup/kubepods.slice/kubepods-burstable.slice/kubepods-burstable-pod${pod}.slice/cgroup.events";
  run = pkgs.writeShellScript "compute-pilot" ''
    set -euo pipefail
    reserved() { grep -qx 'populated 1' ${reservation}; }
    reserved || exit 1
    export TMPDIR=/persist/compute-pilot
    work=$(mktemp -d)
    trap 'rm -rf -- "$work"' EXIT
    cd "$work"
    curl --cacert ${allocation.ca} --noproxy '*' --fail --silent --show-error --max-time 10 --max-filesize 65536 \
      ${lib.escapeShellArg "https://${allocation.podIP}:8891/pilot.sh"} -o pilot.sh
    printf '%s  pilot.sh\n' ${lib.escapeShellArg allocation.sha256} | sha256sum -c -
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
  systemd.tmpfiles.rules = lib.optional armed "d /persist/compute-pilot 0700 compute-pilot compute-pilot -";
  users.groups.${name} = { };
  users.users.${name} = {
    isNormalUser = true;
    group = name;
    linger = armed;
    hashedPassword = "!";
    shell = "${pkgs.shadow}/bin/nologin";
    home = "/home/${name}";
    homeMode = "0700";
    autoSubUidGidRange = true;
  };

  systemd.user.services.${name} = lib.mkIf armed {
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
      RuntimeMaxSec = 1200;
      TimeoutStopSec = 15;
      Restart = "no";
      MemoryMax = "3G";
      CPUQuota = "100%";
      TasksMax = 128;
      UMask = "0077";
    };
  };
}
