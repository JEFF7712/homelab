{ fleetInventory, ... }:
{
  imports = [
    ../../modules/ups-shutdown.nix
    ./disk-config.nix
    ./hardware-configuration.nix
    ../../modules/common-base.nix
    ../../modules/kubernetes-ci-credentials.nix
    ../../modules/k3s-server.nix
    ../../modules/k3s-backup-source.nix
  ];

  networking.hostName = "homelab-01";
  systemd.tmpfiles.rules = [
    "d /persist/postgres/cnpg/identity-postgres-1 0700 26 26 -"
    "d /persist/minecraft 0750 1000 1000 -"
    "d /persist/atuin 0750 1000 1000 -"
    "d /persist/ankibase 0750 1000 1000 -"
  ];

  homelab.kubernetesCiCredentials.issuer = true;

  homelab.k3s = {
    enable = true;
    primaryInterface = "eno1";
    nodeIp = fleetInventory.hosts.homelab-01.address;
    clusterInit = true;
    bootstrapCilium = true;
  };

  services.k3s.extraFlags = [
    "--kubelet-arg=system-reserved=cpu=1,memory=2Gi"
    "--kubelet-arg=kube-reserved=cpu=500m,memory=1Gi"
  ];
}
