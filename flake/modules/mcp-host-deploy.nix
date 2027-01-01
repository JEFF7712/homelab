# Pull deployment of main's CI-built system for the Homelab MCP deploy_host
# operation (gitops/homelab-ops). Disabled until the host's sops file holds
# mcp-deploy-source-token, a read-only Forgejo token for JEFF7712/homelab.
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.homelab.mcpHostDeploy;
  systemctl = "${pkgs.systemd}/bin/systemctl";
  script = pkgs.writeTextFile {
    name = "mcp-host-deploy";
    executable = true;
    text = "#!${pkgs.python3}/bin/python3 -I\n" + builtins.readFile ./mcp_host_deploy.py;
  };
  tools = [
    config.nix.package
    pkgs.git
    pkgs.coreutils
    pkgs.systemd
  ];
  environment = {
    MCP_DEPLOY_HOST = config.networking.hostName;
    MCP_DEPLOY_TOKEN_FILE = config.sops.secrets.mcp-deploy-source-token.path;
    MCP_DEPLOY_SOURCE_USER = cfg.sourceUser;
    MCP_DEPLOY_CONFIRM_SECONDS = toString cfg.confirmSeconds;
    MCP_DEPLOY_SYSTEMCTL = systemctl;
  };
  # The files DATA_PATHS in scripts/verifier/enforcement.py holds for the
  # operator. deploy_host refuses a system whose digest differs.
  diskModules = lib.filter (lib.hasPrefix "disko") (lib.attrNames (builtins.readDir ./.));
  dataFiles =
    map (name: ./. + "/${name}") diskModules
    ++ lib.optionals (builtins.pathExists ../disks) (lib.filesystem.listFilesRecursive ../disks)
    ++ lib.optional (config.networking.hostName == "nas-01") ./nas-data.nix;
  dataLayout = builtins.hashString "sha256" (
    lib.concatMapStrings (file: builtins.hashFile "sha256" file) dataFiles
  );
  dispatcher = pkgs.writeShellScript "mcp-host-deploy-dispatch" ''
    ${lib.concatStringsSep "\n" (
      lib.mapAttrsToList (name: value: "export ${name}=${lib.escapeShellArg value}") environment
    )}
    export PATH=${lib.makeBinPath tools}
    export HOME=/var/lib/mcp-deploy
    exec ${script} dispatch
  '';
in
{
  options.homelab.mcpHostDeploy = {
    enable = lib.mkEnableOption "deploy_host from the Homelab MCP operations server";
    sourceUser = lib.mkOption {
      type = lib.types.str;
      default = "homelab-ci-source";
      description = "Forgejo user that owns mcp-deploy-source-token.";
    };
    confirmSeconds = lib.mkOption {
      type = lib.types.ints.between 60 900;
      default = 180;
      description = "How long a test-activated system waits for the operations server before it is rolled back.";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.etc."homelab/data-layout".text = dataLayout;
    users.groups.mcp-deploy = { };
    users.users.mcp-deploy = {
      isSystemUser = true;
      group = "mcp-deploy";
      home = "/var/lib/mcp-deploy";
      createHome = true;
      shell = pkgs.bashInteractive;
      # Same key as mcp-ops, held only by the homelab-ops pod on homelab-04.
      openssh.authorizedKeys.keys = [
        ''restrict,from="10.0.30.14",command="${dispatcher}" ${lib.fileContents ./mcp-ops.pub}''
      ];
    };
    services.openssh.extraConfig = ''
      Match User mcp-deploy
        ForceCommand ${dispatcher}
        DisableForwarding yes
        PermitTTY no
        PermitUserRC no
      Match all
    '';
    # The forced command can start exactly one unit as root.
    security.sudo.extraRules = [
      {
        users = [ "mcp-deploy" ];
        runAs = "root";
        commands = [
          {
            command = "${systemctl} --no-block start mcp-host-deploy.service";
            options = [ "NOPASSWD" ];
          }
        ];
      }
    ];
    sops.secrets.mcp-deploy-source-token = {
      owner = "mcp-deploy";
      mode = "0400";
    };
    systemd.tmpfiles.rules = [
      "d /run/mcp-deploy 0700 mcp-deploy mcp-deploy -"
      "d /run/mcp-host-deploy 0755 root root -"
    ];
    systemd.services.mcp-host-deploy = {
      description = "Deploy main's CI-built system for the Homelab MCP";
      # An activation must never stop or restart the deploy driving it.
      restartIfChanged = false;
      inherit environment;
      path = tools;
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${script} run";
        TimeoutStartSec = "60min";
      };
    };
  };
}
