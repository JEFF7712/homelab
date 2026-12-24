# The image CI jobs of this repository run in: the pinned nixos/nix image with
# the ci and ops shells already in its store. A job on the plain image spent
# about 20 s copying them from the cache; here the shell starts in about 2 s.
# Each CI host builds the image from its own store, so nothing is published or
# pulled. A shell newer than the deployed host only copies the difference.
{
  config,
  lib,
  pkgs,
  ciShellRoots,
  ...
}:
let
  sandbox = config.homelab.woodpeckerSandbox;
  docker = config.virtualisation.docker.package;
  # Pulled from Docker Hub: the local registry's copy needs a login that only
  # job pulls carry, and the digest pins the content either way.
  base = "docker.io/nixos/nix@sha256:746280551ddc1c72177d1a597c05eacac86dfaa18d5d649bf86411278bcd5470";
  # Jobs ran on this reference before, so it is on every CI host already.
  cached = "registry.rupan.dev/upstream/docker.io/nixos/nix@sha256:746280551ddc1c72177d1a597c05eacac86dfaa18d5d649bf86411278bcd5470";
  # scripts/ci/policy.py IMAGE; "localhost/" keeps a missing image from being
  # looked up on Docker Hub.
  tag = "localhost/homelab-ci-job:shells";
  label = "homelab.ci-job";
  closure = pkgs.closureInfo { rootPaths = ciShellRoots; };
  # Runs in the base image, with the host's store at /host.
  fill = pkgs.writeText "ci-job-image-fill" ''
    set -eu
    while read -r path; do
      [ -e "$path" ] || cp -a "/host/''${path##*/}" /nix/store/
    done < /host/${baseNameOf closure}/store-paths
    nix-store --load-db < /host/${baseNameOf closure}/registration
  '';
in
{
  config = lib.mkIf (sandbox.enable || sandbox.acceptTunnel) {
    # Only this module replaces the image; a job container is all that uses it,
    # so every prune would otherwise delete it between jobs.
    virtualisation.docker.autoPrune.flags = lib.mkAfter [
      "--filter"
      "label!=${label}"
    ];
    systemd.services.ci-job-image = {
      description = "Build the CI job image with the development shells";
      wantedBy = [ "multi-user.target" ];
      after = [
        "docker.service"
        "network-online.target"
      ];
      wants = [ "network-online.target" ];
      requires = [ "docker.service" ];
      # The policy sends jobs to this image, so it must exist first.
      before = [
        "woodpecker-policy.service"
      ]
      ++ map (name: "woodpecker-agent-${name}.service") (
        builtins.attrNames config.services.woodpecker-agents.agents
      );
      path = [ docker ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        TimeoutStartSec = "15min";
      };
      # Never fails: a failed unit blocks host deployments, and jobs only need
      # some image under the tag, so a failed build leaves the plain one.
      script = ''
        built=$(docker image inspect --format '{{index .Config.Labels "${label}"}}' ${tag} 2>/dev/null || true)
        [ "$built" = ${closure} ] && exit 0
        docker rm --force ci-job-image-build >/dev/null 2>&1 || true
        if docker run --name ci-job-image-build --volume /nix/store:/host:ro ${base} \
          sh /host/${baseNameOf fill} &&
          docker commit --change 'LABEL ${label}=${closure}' ci-job-image-build ${tag}
        then
          echo "built ${tag}"
        else
          echo "building ${tag} failed" >&2
          docker image inspect ${tag} >/dev/null 2>&1 ||
            docker tag ${base} ${tag} || docker tag ${cached} ${tag} || true
        fi
        docker rm --force ci-job-image-build >/dev/null 2>&1 || true
        # The image this one replaced, once no job uses it.
        docker image prune --force --filter label=${label} || true
      '';
    };
  };
}
