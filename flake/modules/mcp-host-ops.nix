{ pkgs, lib, ... }:
let
  names = [
    "immich-external-backup"
    "immich-external-backup-check"
  ];
  commands = lib.concatMap (name: [
    "restart ${name}.service"
    "start ${name}.timer"
  ]) names;
  systemctl = "${pkgs.systemd}/bin/systemctl";
  dispatcher = pkgs.writeTextFile {
    name = "mcp-host-ops";
    executable = true;
    text = ''
      #!${pkgs.python3}/bin/python3 -I
      import os
      import sys
      command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
      if command not in ${builtins.toJSON commands}:
          sys.exit(64)
      os.execv("/run/wrappers/bin/sudo", ["sudo", "-n", "--", "${systemctl}", "--no-block", *command.split()])
    '';
  };
in
{
  users.groups.mcp-ops = { };
  users.users.mcp-ops = {
    isSystemUser = true;
    group = "mcp-ops";
    shell = pkgs.bashInteractive;
    openssh.authorizedKeys.keys = [
      ''restrict,from="10.0.30.14",command="${dispatcher}" ${lib.fileContents ./mcp-ops.pub}''
    ];
  };
  services.openssh.extraConfig = ''
    Match User mcp-ops
      ForceCommand ${dispatcher}
      DisableForwarding yes
      PermitTTY no
      PermitUserRC no
    Match all
  '';
  security.sudo.extraRules = [
    {
      users = [ "mcp-ops" ];
      runAs = "root";
      commands = map (command: {
        command = "${systemctl} --no-block ${command}";
        options = [ "NOPASSWD" ];
      }) commands;
    }
  ];
}
