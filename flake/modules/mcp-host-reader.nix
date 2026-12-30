{
  config,
  lib,
  pkgs,
  fleetInventory,
  ...
}:
let
  hosts = fleetInventory.hosts;
  host = config.networking.hostName;
  nodes = lib.filterAttrs (_: entry: entry.k3s or false) hosts;
  sources = lib.concatStringsSep "," (lib.mapAttrsToList (_: entry: entry.address) nodes);
  zfs = if host == "nas-01" then "${config.boot.zfs.package}/bin" else "";
  reader = pkgs.writeTextFile {
    name = "mcp-host-reader";
    executable = true;
    text = ''
      #!${pkgs.python3}/bin/python3 -I
    ''
    +
      builtins.replaceStrings
        [ "@systemd@" "@coreutils@" "@zfs@" ]
        [ "${pkgs.systemd}/bin" "${pkgs.coreutils}/bin" zfs ]
        (builtins.readFile ./mcp_host_reader.py);
  };
in
{
  config = lib.mkIf (builtins.hasAttr host hosts) {
    users.groups.mcp-reader = { };
    users.users.mcp-reader = {
      isSystemUser = true;
      group = "mcp-reader";
      extraGroups = [ "systemd-journal" ];
      shell = pkgs.bashInteractive;
      openssh.authorizedKeys.keys = [
        ''restrict,from="${sources}",command="${reader}" ${lib.fileContents ./mcp-reader.pub}''
      ];
    };
    services.openssh.extraConfig = ''
      Match User mcp-reader
        ForceCommand ${reader}
        DisableForwarding yes
        PermitTTY no
        PermitUserRC no
      Match all
    '';
  };
}
