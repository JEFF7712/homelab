#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
# One evaluator holding every host configuration peaks above 5 GiB, which
# with the build and the other gate lanes exceeds the 8 GiB CI job limit.
# nix-eval-jobs restarts workers once all of them exceed workers * cap, so the
# peak stays near 4.5 GiB as hosts are added. Host configurations are evaluated,
# not built, matching nix flake check; the checks themselves are built.
# Match cache.sh's Git-filtered source. A path: source includes .git and
# ignored CI artifacts, changing check derivations between otherwise
# identical runs and preventing substitution from the published cache.
flake='./flake'
# The selection is a Nix expression. CI_FLAKE_EXCLUDE names one check to leave
# out: scoped CI runs the unit tests a change needs outside the sandbox.
# A host with a host-secrets check is evaluated by that check.
# shellcheck disable=SC2016
selection='flake: let checks = flake.checks.x86_64-linux; in {
  checks = removeAttrs checks [ "'"${CI_FLAKE_EXCLUDE:-}"'" ];
  hosts = builtins.mapAttrs (
    _: host: host.config.system.build.toplevel
  ) (removeAttrs flake.nixosConfigurations (
    builtins.filter (name: checks ? "host-secrets-${name}")
      (builtins.attrNames flake.nixosConfigurations)
  ));
}'
# Checks build as soon as they are evaluated, overlapping the host
# evaluations; the unit-suite build adds about 0.5 GiB to the eval peak.
# A killed check build prints only "run nix log", and the CI container is
# gone by then, so show the unit suite's tail here to name the stuck test.
nix-eval-jobs --force-recurse --flake "$flake#" --select "$selection" \
  --workers "${CI_EVAL_WORKERS:-3}" --max-memory-size "${CI_EVAL_MAX_MEMORY_MB:-1536}" |
  python -m scripts.checks.flake_jobs || {
  rc=$?
  nix log "$flake#checks.x86_64-linux.repository-contract" 2>/dev/null |
    tail -n 80
  exit "$rc"
}
