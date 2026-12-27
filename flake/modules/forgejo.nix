{
  config,
  lib,
  pkgs,
  fleetInventory,
  ...
}:
let
  cfg = config.homelab.forgejo;
  forgejo = config.services.forgejo;

  # The forgejo-provision CI operation borrows the organization owner for one
  # run: `mint` prints a fresh token, `revoke` deletes every token it minted.
  # Forgejo has no token expiry or revocation command, so revocation deletes
  # the rows; the next request with the token then fails authentication.
  provisionToken = pkgs.writeShellApplication {
    name = "forgejo-provision-token";
    runtimeInputs = [
      forgejo.package
      pkgs.coreutils
      pkgs.sqlite
      pkgs.util-linux
    ];
    text = ''
      owner=rupan
      revoke() {
        runuser -u forgejo -- sqlite3 -cmd '.timeout 10000' ${forgejo.database.path} \
          "DELETE FROM access_token WHERE name LIKE 'forgejo-provision-%'
             AND uid = (SELECT id FROM \"user\" WHERE lower_name = '$owner');"
      }
      case "''${1:-}" in
        mint)
          revoke
          export FORGEJO_WORK_DIR=${forgejo.stateDir} FORGEJO_CUSTOM=${forgejo.customDir}
          for credential in /run/credentials/forgejo.service/FORGEJO__*; do
            if [ -e "$credential" ]; then
              export "$(basename "$credential")=$credential"
            fi
          done
          runuser -u forgejo -- forgejo admin user generate-access-token \
            --username "$owner" --token-name "forgejo-provision-$(date +%s)" \
            --scopes write:organization,write:repository,read:user --raw
          ;;
        revoke) revoke ;;
        *)
          echo "usage: forgejo-provision-token mint|revoke" >&2
          exit 2
          ;;
      esac
    '';
  };
in
{
  options.homelab.forgejo = {
    enable = lib.mkEnableOption "Forgejo Git service on nas-01";
    hostName = lib.mkOption {
      type = lib.types.str;
      default = "git.rupan.dev";
      description = "Public domain name for Forgejo HTTPS interface.";
    };
    httpPort = lib.mkOption {
      type = lib.types.port;
      default = 3000;
      description = "HTTP listen port for Forgejo web and API.";
    };
    sshPort = lib.mkOption {
      type = lib.types.port;
      default = 2222;
      description = "SSH listen port for Forgejo built-in SSH server.";
    };
    acmeEmail = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Contact email for Forgejo ACME TLS certificate.";
    };
    cloudflareTokenFile = lib.mkOption {
      type = lib.types.str;
      default = config.sops.secrets.cloudflare-dns-api-token.path;
      defaultText = lib.literalExpression "config.sops.secrets.cloudflare-dns-api-token.path";
      description = "Path to Cloudflare DNS API token file for DNS-01 validation.";
    };
  };

  config = lib.mkIf cfg.enable {
    # ACME reads the token on each renewal, so a rotation needs no restart.
    sops.secrets.cloudflare-dns-api-token = { };

    assertions = [
      {
        assertion = cfg.acmeEmail != null;
        message = "homelab.forgejo.acmeEmail must be set when Forgejo is enabled";
      }
    ];

    environment.systemPackages = [ provisionToken ];

    networking.firewall.allowedTCPPorts = [
      cfg.httpPort
      cfg.sshPort
    ];

    networking.hosts = {
      ${fleetInventory.hosts.nas-01.address} = [ cfg.hostName ];
    };

    services.nginx = {
      enable = true;
      recommendedOptimisation = true;
      recommendedProxySettings = true;
      recommendedTlsSettings = true;
      virtualHosts.${cfg.hostName} = {
        onlySSL = true;
        useACMEHost = cfg.hostName;
        locations."/" = {
          proxyPass = "http://127.0.0.1:${toString cfg.httpPort}";
          proxyWebsockets = true;
          extraConfig = ''
            client_max_body_size 512M;
          '';
        };
      };
    };

    security.acme = lib.mkIf (cfg.acmeEmail != null) {
      acceptTerms = true;
      defaults.email = lib.mkDefault cfg.acmeEmail;
      certs.${cfg.hostName} = {
        email = cfg.acmeEmail;
        dnsProvider = "cloudflare";
        # Check propagation against a public resolver: AdGuard rewrites
        # *.rupan.dev to local addresses, so the local resolver never shows
        # the challenge TXT and renewal times out.
        dnsResolver = "1.1.1.1:53";
        credentialFiles.CF_DNS_API_TOKEN_FILE = cfg.cloudflareTokenFile;
        group = "nginx";
      };
    };

    systemd.tmpfiles.rules = [
      "d /persist/forgejo 0750 forgejo forgejo -"
      "d /persist/forgejo/data 0750 forgejo forgejo -"
      "d /tank/forgejo 0750 forgejo forgejo -"
      "d /tank/forgejo/repositories 0750 forgejo forgejo -"
    ];

    services.forgejo = {
      enable = true;
      database = {
        type = "sqlite3";
        path = "/persist/forgejo/data/forgejo.db";
      };
      stateDir = "/persist/forgejo";
      repositoryRoot = "/tank/forgejo/repositories";
      settings = {
        DEFAULT = {
          APP_NAME = "Homelab Git";
        };
        server = {
          DOMAIN = cfg.hostName;
          ROOT_URL = "https://${cfg.hostName}/";
          HTTP_ADDR = "0.0.0.0";
          HTTP_PORT = cfg.httpPort;
          SSH_PORT = cfg.sshPort;
          SSH_LISTEN_PORT = cfg.sshPort;
          START_SSH_SERVER = true;
        };
        service = {
          DISABLE_REGISTRATION = true;
          REQUIRE_SIGNIN_VIEW = true;
        };
        mirror = {
          ENABLED = true;
          MIN_INTERVAL = "5m";
          DEFAULT_INTERVAL = "1h";
        };
        webhook = {
          ALLOWED_HOST_LIST = "ci.internal,flux-wh-33b0c8004348.rupan.dev,*.internal,10.0.0.0/8,192.168.0.0/16";
        };
      };
    };

    sops.secrets.forgejo-oidc = {
      sopsFile = ../../secrets/shared/forgejo-oidc.sops.yaml;
      owner = "forgejo";
    };

    # Failure must leave the local login and Git transports available.
    systemd.services.forgejo-oidc = {
      before = [ "forgejo.service" ];
      unitConfig.ConditionPathExists = forgejo.database.path;
      serviceConfig = {
        Type = "oneshot";
        User = "forgejo";
        Group = "forgejo";
        NoNewPrivileges = true;
        PrivateNetwork = true;
        ProtectSystem = "strict";
        ReadWritePaths = [ (builtins.dirOf forgejo.database.path) ];
        ExecStart = "${pkgs.python3}/bin/python ${../../scripts/nas/forgejo_oidc.py} ${forgejo.database.path} ${config.sops.secrets.forgejo-oidc.path}";
      };
    };

    systemd.services.forgejo-seed = {
      description = "Stage and verify a snapshot of the Git repositories on the NVMe mirror";
      wantedBy = [ "multi-user.target" ];
      after = [ "tank-forgejo.mount" ];
      requires = [ "tank-forgejo.mount" ];
      unitConfig.ConditionPathIsSymbolicLink = "!/tank/forgejo/repositories";
      restartIfChanged = false;
      path = with pkgs; [
        coreutils
        gawk
        git
        python3
        rsync
        util-linux
        zfs
      ];
      serviceConfig = {
        Type = "simple";
        PrivateMounts = true;
        PrivateNetwork = true;
        RuntimeDirectory = [
          "forgejo-seed"
          "forgejo-seed-snapshot"
        ];
        Nice = 15;
        IOSchedulingClass = "idle";
        # Staging is optional: "-" keeps its failure from failing a host switch.
        ExecStart = "-${pkgs.bash}/bin/bash ${../../scripts/nas/forgejo-seed.sh} ${../../scripts/nas/forgejo-benchmark.py}";
      };
    };

    systemd.services.forgejo = {
      wants = [ "forgejo-oidc.service" ];
      after = [ "tank-forgejo.mount" ];
      requires = [ "tank-forgejo.mount" ];
      serviceConfig = {
        ExecStartPre = [
          "+${pkgs.writeShellScript "ensure-forgejo-storage-permissions" ''
            set -eu
            ${pkgs.coreutils}/bin/install -d -m 0750 -o forgejo -g forgejo /tank/forgejo
            ${pkgs.coreutils}/bin/install -d -m 0750 -o forgejo -g forgejo /tank/forgejo/repositories
            ${pkgs.coreutils}/bin/install -d -m 0700 -o forgejo -g forgejo /persist/forgejo
            ${pkgs.coreutils}/bin/install -d -m 0700 -o forgejo -g forgejo /persist/forgejo/data
          ''}"
        ];
      };
    };
  };
}
