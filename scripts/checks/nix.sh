#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
target=${1:-all}
hosts=(
  adguard-netbird-01
  nas-01
  homelab-01
  homelab-02
  homelab-03
  homelab-04
  homelab-05
)
if [[ $target != all ]]; then
  checked_hosts=("${hosts[@]}")
  hosts=("$@")
  if [[ ${2:-} == --eval-only ]]; then hosts=("$target"); fi
fi
if [[ ${2:-} == --eval-only || ${SKIP_NIX_EVAL:-0} != 1 ]]; then
  untracked=$(git ls-files --others --exclude-standard -- '*.nix' 'flake/flake.lock')
  if [[ -n $untracked ]]; then
    printf 'Git flake evaluation would omit untracked files. Stage them first:\n%s\n' "$untracked" >&2
    exit 1
  fi
fi
if [[ ${2:-} == --eval-only ]]; then
  command -v iets >/dev/null || { echo "missing iets, run nix develop ./flake" >&2; exit 127; }
  for host in "${hosts[@]}"; do
    iets eval "./flake#nixosConfigurations.${host}.config.system.build.toplevel.drvPath"
  done
  exit 0
fi
for tool in nix nixfmt deadnix; do command -v "$tool" >/dev/null || { echo "missing required tool: $tool; run nix develop ./flake" >&2; exit 127; }; done
mapfile -d '' files < <(git ls-files -co --exclude-standard -z '*.nix')
if [[ "${CI_LINT_EXTERNAL:-0}" != "1" ]]; then bash scripts/checks/lint-changed.sh nix; fi
# -L exempts lambda pattern names, the standard NixOS module and callPackage
# idiom. Unguarded by CI_LINT_EXTERNAL so CI validate's nix lane runs it.
deadnix -L --fail "${files[@]}"
if [[ "${SKIP_NIX_EVAL:-0}" != "1" ]]; then
  # A scoped run skips the flake lane, so build the flake checks that read a
  # host's configuration here (tests/test_ci_routing.py keeps the list whole).
  # A host's own host-secrets check evaluates its whole system; one process
  # builds them all, so no host is evaluated twice.
  eval_targets=()
  if [[ $target != all ]]; then
    host_checks=(
      agent-workspace-host-reservations
      agent-workspace-network
      fleet-inventory
      kiosk-tty1
      zot-registry
    )
    for host in "${hosts[@]}"; do
      if [[ " ${checked_hosts[*]} " == *" $host "* ]]; then
        host_checks+=("host-secrets-$host")
      else
        eval_targets+=("./flake#nixosConfigurations.${host}.config.system.build.toplevel")
      fi
    done
    nix build --no-link --print-build-logs \
      "${host_checks[@]/#/./flake#checks.x86_64-linux.}"
  else
    for host in "${hosts[@]}"; do
      eval_targets+=("./flake#nixosConfigurations.${host}.config.system.build.toplevel")
    done
  fi
  # One process evaluates every host's toplevel derivation graph.
  # nix eval accepts a single installable, so nix build --dry-run
  # evaluates all targets in one flake evaluation without building
  # or fetching anything. The plan goes to stderr and is only
  # surfaced when the gate fails.
  if ((${#eval_targets[@]})); then
    plan_err="$(mktemp)"
    trap 'rm -f "$plan_err"' EXIT
    if ! nix build --dry-run --no-link "${eval_targets[@]}" 2>"$plan_err"; then
      cat "$plan_err" >&2
      exit 1
    fi
  fi
fi
