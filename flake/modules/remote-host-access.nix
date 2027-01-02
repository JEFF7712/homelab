{ lib, ... }:
let
  sshKeys = import ./fleet-ssh-keys.nix;
  # For remote NetBird peers that are not on the LAN. CI (homelab-04) and the
  # agent VMs reach them only through the <host>-ssh relays on
  # adguard-netbird-01 (adguard-netbird/netbird.nix), which connect from that
  # peer's mesh address; a NetBird policy admits it on TCP 22.
  homelabMeshSource = "100.94.249.145";
in
{
  services.openssh = {
    enable = true;
    settings = {
      KbdInteractiveAuthentication = false;
      PasswordAuthentication = false;
      PermitRootLogin = "no";
    };
  };

  # CI activates with --use-remote-sudo as rupan.
  security.sudo.wheelNeedsPassword = false;
  nix.settings.trusted-users = [
    "root"
    "@wheel"
  ];

  users.users.rupan.openssh.authorizedKeys.keys = sshKeys.operatorKeys ++ [
    ''restrict,from="${homelabMeshSource}" ${lib.fileContents ../../config/ci/fleet-deploy.pub}''
  ];

  # Read-only observer, as on the LAN fleet (see common-base.nix).
  users.groups.agent-observer = { };
  users.users.agent-observer = {
    isNormalUser = true;
    group = "agent-observer";
    extraGroups = [ "systemd-journal" ];
    openssh.authorizedKeys.keys = [
      ''restrict,pty,from="${homelabMeshSource}" ${sshKeys.observerKey}''
      ''restrict,pty,from="${homelabMeshSource}" ${sshKeys.observerKey2}''
      ''restrict,pty,from="${homelabMeshSource}" ${sshKeys.observerKey3}''
      ''restrict,pty,from="100.64.0.0/10" ${sshKeys.laptopObserverKey}''
    ];
  };
}
