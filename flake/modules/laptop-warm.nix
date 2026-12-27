{
  config,
  pkgs,
  laptopNiks3,
  ...
}:
let
  plan = "${config.homelab.syncthing.storagePath}/laptop/documents/laptop-cache-roots.txt";
in
{
  systemd.timers.laptop-warm = {
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnBootSec = "10min";
      OnUnitActiveSec = "1h";
    };
  };
  systemd.services.laptop-warm = {
    description = "Prewarm recurring public laptop misses";
    after = [ "niks3.service" ];
    path = [
      pkgs.bash
      pkgs.coreutils
      pkgs.diffutils
      pkgs.curl
      pkgs.jq
      pkgs.nix
      laptopNiks3
    ];
    serviceConfig = {
      Type = "oneshot";
      DynamicUser = true;
      SupplementaryGroups = [ "syncthing" ];
      LoadCredential = "token:/persist/niks3/api-token";
      PrivateTmp = true;
      ProtectHome = true;
      StateDirectory = "laptop-warm";
      TimeoutStartSec = "20min";
      MemoryMax = "768M";
      Nice = 15;
    };
    script = ''
      export HOME="$STATE_DIRECTORY"
      export LAPTOP_PLAN="$STATE_DIRECTORY/requests"
      test -f "${plan}" && ! test -L "${plan}" || exit 0
      test "$(stat -c %Y "${plan}")" -gt "$(($(date +%s) - 1209600))" || exit 0
      head -c 8193 "${plan}" > "$LAPTOP_PLAN"
      test -s "$LAPTOP_PLAN" || exit 0
      test "$(stat -c %s "$LAPTOP_PLAN")" -le 8192
      if cmp -s "$LAPTOP_PLAN" "$STATE_DIRECTORY/previous"; then exit 0; fi
      test "$(df -B1 --output=avail /srv/nix-cache | tail -1)" -gt 8589934592 || exit 0
      export LAPTOP_TOKEN_PATH="$CREDENTIALS_DIRECTORY/token"
      bash ${../../scripts/ci/warm_laptop.sh}
      cp "$LAPTOP_PLAN" "$STATE_DIRECTORY/previous"
    '';
  };
}
