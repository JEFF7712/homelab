{
  description = "NixOS homelab development and validation tools";

  nixConfig = {
    extra-substituters = [
      "http://10.0.30.20:8090"
    ];
    extra-trusted-public-keys = [
      "homelab-niks3-1:LXFpoJ6mA2PYYca5dMeXCu+I2Qqt6i8WeOlh5qTUhec="
    ];
  };

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    flake-utils.url = "github:numtide/flake-utils";
    forgejo-release-mirror = {
      url = "github:JEFF7712/forgejo-release-mirror/v0.1.0";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    disko = {
      url = "github:nix-community/disko";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    impermanence = {
      url = "github:nix-community/impermanence";
      inputs.nixpkgs.follows = "nixpkgs";
      # Upstream uses home-manager only for its own checks.
      inputs.home-manager.follows = "";
    };
    niks3 = {
      url = "github:Mic92/niks3/v1.16.0";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    sops-nix = {
      url = "github:Mic92/sops-nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    nix-topology = {
      url = "github:oddlama/nix-topology";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    tofunix = {
      url = "gitlab:TECHNOFAB/tofunix/v3.0.1";
      flake = false;
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      flake-utils,
      forgejo-release-mirror,
      disko,
      impermanence,
      niks3,
      sops-nix,
      nix-topology,
      tofunix,
      ...
    }:
    let
      kernelModulesOverlay = import ../nix/kernel-modules-overlay.nix;
      # Remote NetBird hosts: no LAN address, so not inventory hosts.
      remoteHosts = [
        "home-pc-01"
        "homelab-06"
      ];
    in
    {
      nixosConfigurations =
        let
          mkHost =
            hostName:
            nixpkgs.lib.nixosSystem {
              system = "x86_64-linux";
              specialArgs = {
                inherit fleetInventory;
                laptopNiks3 = niks3.packages.x86_64-linux.niks3;
                releaseMirrorPackage = forgejo-release-mirror.packages.x86_64-linux.default;
                ciShellRoots = self.ciShellRoots.x86_64-linux;
              };
              modules = [
                { nixpkgs.overlays = [ kernelModulesOverlay ]; }
                disko.nixosModules.disko
                impermanence.nixosModules.impermanence
                niks3.nixosModules.niks3
                sops-nix.nixosModules.sops
                (./hosts + "/${hostName}")
              ];
            };
          fleetInventory = import ../inventory { lib = nixpkgs.lib; };
        in
        nixpkgs.lib.genAttrs (builtins.attrNames fleetInventory.hosts ++ remoteHosts) mkHost;
    }
    // flake-utils.lib.eachDefaultSystem (
      system:
      let
        pkgs = import nixpkgs { inherit system; };
        topology = import ./topology {
          inherit
            self
            nixpkgs
            nix-topology
            system
            remoteHosts
            ;
        };
        opnsense = import ../tofu/opnsense { inherit pkgs tofunix; };
        tofuConfig = import ../tofu { inherit pkgs tofunix; };
        vmCheck =
          check:
          check.extend {
            # QEMU falls back to TCG when sandbox jobs have no host KVM device.
            modules = [
              {
                requiredFeatures.kvm = false;
                defaults.nixpkgs.overlays = [ kernelModulesOverlay ];
              }
            ];
          };
        # One evaluation of a host serves both gates: naming its system forces
        # the whole configuration, and tests/test_host_secrets.py checks the
        # facts. Separate evaluations cost every Nix change 45 to 75 s.
        hostSecrets =
          name:
          let
            inherit (self.nixosConfigurations.${name}) config;
            defaultSopsFile = builtins.tryEval (toString config.sops.defaultSopsFile);
            facts = {
              defaultSopsFile = if defaultSopsFile.success then defaultSopsFile.value else null;
              ageKeys = config.sops.age.sshKeyPaths;
              secrets = builtins.mapAttrs (_: secret: {
                inherit (secret)
                  key
                  path
                  owner
                  mode
                  restartUnits
                  ;
                sopsFile = toString secret.sopsFile;
              }) config.sops.secrets;
              templates = builtins.mapAttrs (_: template: {
                inherit (template) path restartUnits;
              }) config.sops.templates;
              units = builtins.mapAttrs (
                _: service: builtins.toJSON { inherit (service) script serviceConfig unitConfig; }
              ) config.systemd.services;
            };
            # Without the context the check would build the whole system.
            plain = builtins.unsafeDiscardStringContext;
          in
          pkgs.runCommand "host-secrets-${name}"
            {
              nativeBuildInputs = [ python ];
              HOST_SECRETS_HOST = name;
              HOST_SECRETS_FACTS = pkgs.writeText "host-facts-${name}.json" (plain (builtins.toJSON facts));
              evaluatedSystem = plain config.system.build.toplevel.drvPath;
            }
            ''
              cd ${../.}
              python -m unittest tests.test_host_secrets
              touch "$out"
            '';
        pythonLibraries = pythonPackages: [
          pythonPackages.bcrypt
          pythonPackages.pyyaml
          pythonPackages.jinja2
          pythonPackages.cryptography
          pythonPackages.webauthn
          pythonPackages.websockets
        ];
        python = pkgs.python313.withPackages pythonLibraries;
        # Every CI container copies its shell from the cache before it does any
        # work, so the ci and ops shells carry only what their jobs run: the
        # Apache package brought gcc for one password tool, full Git a second
        # Python and Perl, and PHP's default extensions an image stack.
        htpasswd = pkgs.runCommand "htpasswd" { } ''
          install -D ${pkgs.apacheHttpd}/bin/htpasswd "$out/bin/htpasswd"
        '';
        php = pkgs.php.buildEnv { extensions = { all, ... }: [ all.simplexml ]; };
        matrixLibraryPath = pkgs.lib.optionalString pkgs.stdenv.hostPlatform.isLinux (
          pkgs.lib.makeLibraryPath [
            pkgs.stdenv.cc.cc.lib
            pkgs.zlib
          ]
        );
        opsPackages = with pkgs; [
          cosign
          curl
          dnsutils
          getent
          niks3.packages.${system}.niks3
          (pkgs.writeShellScriptBin "nix-fast-build" ''exec ${
            pkgs.nix-fast-build.override { python3Packages = pkgs.python313Packages; }
          }/bin/nix-fast-build "$@"'')
          # Wrapped like yamllint below: the package puts Python 3.14 on PYTHONPATH.
          (pkgs.writeShellScriptBin "nixos-rebuild" ''exec ${
            pkgs.nixos-rebuild-ng.override { python3Packages = pkgs.python313Packages; }
          }/bin/nixos-rebuild "$@"'')
          oras
          skopeo
          tea
          # Fetched when run: 265 MB that only the CVE audit uses. The path
          # carries no store dependency, so shells do not copy it.
          (pkgs.writeShellScriptBin "trivy" ''
            path=${builtins.unsafeDiscardStringContext pkgs.trivy.outPath}
            nix-store --realise "$path" >/dev/null && exec "$path/bin/trivy" "$@"
          '')
        ];
        ciPackages = with pkgs; [
          # Scoped validation lanes run unit tests directly in this shell,
          # not inside checks.repository-contract, so they need the same
          # test tools: node for the client plugin tests, htpasswd, php, and
          # patchelf for registry, OPNsense, and zot fixtures.
          htpasswd
          nodejs
          openssh
          patchelf
          php
          age
          deadnix
          gitMinimal
          util-linux
          gitleaks
          # hooks/common.sh treats a missing jq as "cannot read hook input"
          # and answers every hook with a bare {}, so without this the agent
          # harness tests pass vacuously in CI instead of testing the hooks.
          jq
          just
          kubeconform
          kubectl
          kubernetes-helm
          nixfmt
          nix-eval-jobs
          iets
          (import ../nix/ci-providers.nix { inherit pkgs; })
          pyright
          python
          ruff
          shellcheck
          sops
          # The full gate's matrix check syncs the frozen service env with uv.
          uv
          # Exposed as a wrapper: the package put Python 3.14's site-packages
          # on PYTHONPATH, so the shell's Python 3.13 imported Python 3.14's
          # sitecustomize and, as root in a CI container, wrote its .pyc into
          # that store path; niks3 then served the altered python3-3.14.10
          # under its original hash (2026-12-16 to 23).
          (pkgs.writeShellScriptBin "yamllint" ''exec ${pkgs.python313Packages.yamllint}/bin/yamllint "$@"'')
          # The registry serves this exact build and the GC fixture asserts
          # the version it runs, so both share nix/zot-release.nix.
          (import ../nix/zot-release.nix { inherit pkgs lib; }).zotPackage
        ];
      in
      {
        packages = {
          topology = topology;
          opnsense-config = opnsense.package;
          tofu-config = tofuConfig.package;
        };
        checks.tofu-types = import ../tofu/tests.nix { inherit pkgs tofunix; };
        checks.tofu-config =
          pkgs.runCommand "tofu-config-check" { nativeBuildInputs = [ pkgs.python3 ]; }
            ''
              export PYTHONPATH=${../.}
              python -m scripts.tofu_config --rendered ${tofuConfig.package} --root ${../.} --check
              touch "$out"
            '';
        checks.opnsense-types = import ../tofu/opnsense/tests.nix { inherit pkgs tofunix; };
        checks.fleet-inventory = import ../inventory/tests.nix {
          inherit pkgs tofunix remoteHosts;
          inherit (self) nixosConfigurations;
        };
        checks.topology = topology;
        checks.kernel-modules-aggregation = import ./tests/kernel-modules-aggregation.nix {
          inherit pkgs kernelModulesOverlay;
        };
        checks.opnsense-config =
          pkgs.runCommand "opnsense-config-check"
            {
              nativeBuildInputs = [ pkgs.python3 ];
            }
            ''
              python ${../scripts/opnsense_config.py} --rendered ${opnsense.package} --root ${../.} --check
              touch "$out"
            '';
        formatter = pkgs.nixfmt;

        devShells.voice-asr =
          let
            gpuPkgs = import nixpkgs {
              inherit system;
              config.allowUnfree = true;
            };
          in
          gpuPkgs.mkShell.override { stdenv = gpuPkgs.cudaPackages.backendStdenv; } {
            packages = with gpuPkgs; [
              cmake
              ninja
              pkg-config
              sentencepiece
              cudaPackages.cudatoolkit
              python312
              git
            ];
          };

        # CI jobs run as root over a writable /nix/store, where any bytecode
        # Python writes beside a store module alters that path.
        # Lanes that evaluate "path:" copy the checkout while others run, and
        # fail when a temporary cache file vanishes under them.
        devShells.ci = pkgs.mkShellNoCC {
          HOMELAB_DEV_SHELL = "ci";
          MATRIX_LD_LIBRARY_PATH = matrixLibraryPath;
          PYTHONDONTWRITEBYTECODE = "1";
          RUFF_NO_CACHE = "true";
          packages = ciPackages;
        };

        # What `nix develop` needs for the CI shells, for the image CI hosts
        # build (modules/ci-job-image.nix): the shells' inputs, the flake
        # inputs they are evaluated from, and the bash it runs.
        ciShellRoots = [
          self.devShells.${system}.ci.inputDerivation
          self.devShells.${system}.ops.inputDerivation
          pkgs.bashInteractive
          pkgs.bashInteractive.man
          # repository-contract repeatedly substitutes the libvirt closure.
          pkgs.libvirt
        ]
        ++ map (input: input.outPath) [
          nixpkgs
          flake-utils
          flake-utils.inputs.systems
          forgejo-release-mirror
          disko
          impermanence
          niks3
          sops-nix
          nix-topology
          tofunix
        ];

        # Protected CI operations: the CI tools plus registry, cache, and
        # release clients, without the virtualization and GUI closure (qemu,
        # libvirt, cloud-utils) that every operation container would
        # otherwise copy from the cache before doing any work.
        devShells.ops = pkgs.mkShellNoCC {
          HOMELAB_DEV_SHELL = "ops";
          MATRIX_LD_LIBRARY_PATH = matrixLibraryPath;
          PYTHONDONTWRITEBYTECODE = "1";
          RUFF_NO_CACHE = "true";
          packages = ciPackages ++ opsPackages;
        };

        devShells.default = pkgs.mkShell {
          HOMELAB_DEV_SHELL = "default";
          MATRIX_LD_LIBRARY_PATH = matrixLibraryPath;
          # First on PATH, ahead of the slim ci variants: full Git, and
          # numpy for the audio analysis in scripts/musicir.
          packages = [
            pkgs.git
            (pkgs.python313.withPackages (
              pythonPackages: pythonLibraries pythonPackages ++ [ pythonPackages.numpy ]
            ))
          ]
          ++ (
            ciPackages
            ++ opsPackages
            ++ (with pkgs; [
              cloud-utils
              # Decodes album covers for the music-studio song documents.
              ffmpeg-headless
              fluxcd
              glab
              k9s
              libvirt
              nixos-anywhere
              prometheus.cli
              qemu_kvm
            ])
            # Exposed as a wrapper: the Python 3.14 application package would
            # put its site-packages on PYTHONPATH and break the repository's
            # Python 3.13 interpreter.
            ++ [
              (pkgs.writeShellScriptBin "mcp-nixos" ''exec ${pkgs.mcp-nixos}/bin/mcp-nixos "$@"'')
            ]
          );
        };

        checks.repository-contract =
          pkgs.runCommand "repository-contract"
            {
              nativeBuildInputs = [
                htpasswd
                pkgs.bash
                pkgs.coreutils
                pkgs.gitMinimal
                pkgs.util-linux
                pkgs.gitleaks
                pkgs.jq
                pkgs.just
                pkgs.kubeconform
                pkgs.kubectl
                pkgs.libvirt
                pkgs.nodejs
                pkgs.openssh
                pkgs.patchelf
                php
                python
              ];
            }
            ''
              cd ${../.}
              python -m scripts.ci.tests --output "$out/tests.xml" --exclude-module test_zot_registry_module --jobs "$NIX_BUILD_CORES"
            '';

        checks.agent-workspace-network =
          let
            host = self.nixosConfigurations.homelab-04.config;
            policy = host.networking.nftables.tables.agent-workspaces.content;
            bridges = builtins.attrNames host.systemd.network.netdevs;
          in
          pkgs.runCommand "agent-workspace-network-evaluation" { } ''
            test ${nixpkgs.lib.escapeShellArg (builtins.toJSON bridges)} = '["40-rupan","40-sam"]'
            ${
              if nixpkgs.lib.hasInfix "aw-rupan-br" policy && nixpkgs.lib.hasInfix "aw-sam-br" policy then
                "true"
              else
                "false"
            }
            ${if !(nixpkgs.lib.hasInfix "dport 443" policy) then "true" else "false"}
            test ${
              nixpkgs.lib.escapeShellArg (
                builtins.toJSON (
                  builtins.filter (grant: grant.address == "192.168.1.1") (
                    host.services.agent-workspace-network.tcpEgress.rupan
                  )
                )
              )
            } = '[{"address":"192.168.1.1","ports":[443]}]'
            test ${
              nixpkgs.lib.escapeShellArg (
                builtins.toJSON (
                  builtins.filter (grant: grant.address == "192.168.1.1") (
                    host.services.agent-workspace-network.tcpEgress.sam or [ ]
                  )
                )
              )
            } = '[]'
            ${if !(nixpkgs.lib.hasInfix "dport 123" policy) then "true" else "false"}
            touch $out
          '';

        checks.agent-workspace-packet-flow = vmCheck (
          import ./tests/agent-workspace-packet-flow.nix {
            inherit nixpkgs system;
          }
        );

        checks.agent-workspace-host-reservations =
          let
            host = self.nixosConfigurations.homelab-04.config;
            host05 = self.nixosConfigurations.homelab-05.config;
          in
          pkgs.runCommand "agent-workspace-host-reservations" { } ''
            ${
              if
                # system 2048 + agent workspace 9728 + typical CI 6144
                builtins.elem "--kubelet-arg=system-reserved=cpu=8,memory=17920Mi" host05.services.k3s.extraFlags
              then
                "true"
              else
                "false"
            }
            test ${nixpkgs.lib.escapeShellArg (builtins.toJSON (builtins.attrNames host05.services.agent-workspace-network.tcpEgress))} = '["rupan2"]'
            ${
              if
                # system 2048 + agent workspaces 14336 + typical CI 6144
                builtins.elem "--kubelet-arg=system-reserved=cpu=8,memory=22528Mi" host.services.k3s.extraFlags
              then
                "true"
              else
                "false"
            }
            test ${
              nixpkgs.lib.escapeShellArg host.systemd.slices."machine-agent\\x2dworkspaces".sliceConfig.CPUQuota
            } = 700%
            test ${
              nixpkgs.lib.escapeShellArg host.systemd.slices."machine-agent\\x2dworkspaces".sliceConfig.MemoryMax
            } = 14336M
            touch $out
          '';

        checks.agent-workspace-libvirt-normalization = vmCheck (
          import ./tests/agent-workspace-libvirt-normalization.nix {
            inherit nixpkgs system;
          }
        );

        checks.kiosk-tty1 =
          let
            host = self.nixosConfigurations.homelab-05.config;
            kioskService =
              if host.homelab.kiosk.compositor == "sway" then
                host.systemd.services.sway-tty1
              else
                host.systemd.services.cage-tty1;
          in
          assert !host.systemd.units."getty@tty1.service".enable;
          assert !host.systemd.units."autovt@tty1.service".enable;
          assert builtins.elem "multi-user.target" kioskService.wantedBy;
          assert kioskService.serviceConfig.Restart == "always";
          pkgs.runCommand "kiosk-tty1-evaluation" { } ''
            touch $out
          '';

        # The hosts scripts/checks/nix.sh lists.
        checks.host-secrets-adguard-netbird-01 = hostSecrets "adguard-netbird-01";
        checks.host-secrets-nas-01 = hostSecrets "nas-01";
        checks.host-secrets-homelab-01 = hostSecrets "homelab-01";
        checks.host-secrets-homelab-02 = hostSecrets "homelab-02";
        checks.host-secrets-homelab-03 = hostSecrets "homelab-03";
        checks.host-secrets-homelab-04 = hostSecrets "homelab-04";
        checks.host-secrets-homelab-05 = hostSecrets "homelab-05";

        checks.zot-registry = self.nixosConfigurations.nas-01.config.services.homelab-zot-registry.package;
        checks.zot-registry-service = vmCheck (
          import ./tests/zot-registry.nix {
            inherit
              nixpkgs
              impermanence
              sops-nix
              system
              ;
          }
        );
        checks.gpu-pool-helper = vmCheck (
          import ./tests/gpu-pool-helper.nix { pkgs = nixpkgs.legacyPackages.${system}; }
        );
        checks.niks3-cache-service = vmCheck (
          import ./tests/niks3-cache.nix {
            inherit
              nixpkgs
              impermanence
              niks3
              system
              ;
          }
        );
      }
    );
}
