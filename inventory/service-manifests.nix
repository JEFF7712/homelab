{ lib, hosts }:
let
  services = {
    forgejo = {
      address = hosts.nas-01.address;
      port = 3000;
    };
    woodpecker = {
      address = hosts.homelab-04.address;
      port = 8000;
    };
    # Scrutiny drive-health hub (flake/modules/scrutiny.nix).
    scrutiny = {
      address = hosts.homelab-01.address;
      port = 8080;
    };
    approvals = {
      address = hosts.homelab-04.address;
      port = 8020;
    };
    # Public Gatus page on home-pc-01, via the home-pc-01-status relay.
    uptime = {
      address = hosts.adguard-netbird-01.address;
      port = 2203;
    };
  };
in
lib.mapAttrs (name: service: ''
  apiVersion: v1
  kind: Service
  metadata:
    name: ${name}
    namespace: cloudflare
  spec:
    ports:
      - name: http
        port: ${toString service.port}
        targetPort: ${toString service.port}
  ---
  apiVersion: v1
  kind: Endpoints
  metadata:
    name: ${name}
    namespace: cloudflare
  subsets:
    - addresses:
        - ip: ${service.address}
      ports:
        - name: http
          port: ${toString service.port}
'') services
