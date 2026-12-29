#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
flake=${1:-./flake}
target_set=${2:-homelab}

cache_work=$(mktemp -d "${TMPDIR:-/tmp}/cache-ci-XXXXXX")
trap 'rm -rf "$cache_work"' EXIT
export XDG_CONFIG_HOME="$cache_work/config"
mkdir -p "$XDG_CONFIG_HOME"

if [[ "$target_set" == homelab && -n "${NIKS3_TOKEN:-}" && -f config/ci/laptop-cache-paths.txt ]]; then
  timeout -k 30s 15m bash flake/modules/warm_laptop.sh ||
    echo "WARNING: laptop dependency cache incomplete" >&2
fi

serial_targets=()
if [[ "$target_set" == "homelab" ]]; then
  build_targets=(
    "$flake#nixosConfigurations.nas-01.config.system.build.toplevel"
    "$flake#nixosConfigurations.adguard-netbird-01.config.system.build.toplevel"
    "$flake#nixosConfigurations.homelab-01.config.system.build.toplevel"
    "$flake#nixosConfigurations.homelab-02.config.system.build.toplevel"
    "$flake#nixosConfigurations.homelab-03.config.system.build.toplevel"
    "$flake#nixosConfigurations.homelab-04.config.system.build.toplevel"
    "$flake#nixosConfigurations.homelab-05.config.system.build.toplevel"
    "$flake#checks.x86_64-linux.agent-workspace-network"
    "$flake#checks.x86_64-linux.agent-workspace-packet-flow"
    "$flake#checks.x86_64-linux.agent-workspace-host-reservations"
    "$flake#checks.x86_64-linux.agent-workspace-libvirt-normalization"
    "$flake#checks.x86_64-linux.zot-registry"
    "$flake#checks.x86_64-linux.zot-registry-service"
    "$flake#checks.x86_64-linux.gpu-pool-helper"
    "$flake#checks.x86_64-linux.niks3-cache-service"
    "$flake#checks.x86_64-linux.opnsense-types"
    "$flake#checks.x86_64-linux.opnsense-config"
    "$flake#checks.x86_64-linux.tofu-types"
    "$flake#checks.x86_64-linux.tofu-config"
    "$flake#checks.x86_64-linux.fleet-inventory"
    "$flake#checks.x86_64-linux.kiosk-tty1"
    "$flake#checks.x86_64-linux.kernel-modules-aggregation"
    "$flake#checks.x86_64-linux.topology"
    "$flake#devShells.x86_64-linux.default"
    "$flake#devShells.x86_64-linux.ci"
    "$flake#devShells.x86_64-linux.ops"
  )
  serial_targets=(
    "$flake#checks.x86_64-linux.agent-workspace-packet-flow"
    "$flake#checks.x86_64-linux.agent-workspace-libvirt-normalization"
    "$flake#checks.x86_64-linux.zot-registry-service"
    "$flake#checks.x86_64-linux.gpu-pool-helper"
    "$flake#checks.x86_64-linux.niks3-cache-service"
  )
elif [[ "$target_set" == "nixos-laptop" ]]; then
  build_targets=(
    "$flake#nixosConfigurations.laptop.config.system.build.toplevel"
  )
elif [[ "$target_set" == nixos-shells ]]; then
  build_targets=()
  for shell in c python cbe ml homelab; do
    build_targets+=("$flake#devShells.x86_64-linux.$shell")
  done
elif [[ "$target_set" == "nixos-iso" ]]; then
  build_targets=(
    "$flake#nixosConfigurations.iso.config.system.build.isoImage"
  )
else
  echo "Unknown target set: $target_set" >&2
  exit 2
fi
if [[ "$target_set" == nixos-laptop && -f "$flake/checks/laptop-smoke.nix" ]]; then
  nix build --no-link --max-jobs 1 --cores 2 "$flake#laptop-smoke"
fi
# Bound evaluation across the fleet; one native evaluator retains all host
# configurations while VM builds also consume the container's memory budget.
default_builder=native
if [[ "$target_set" == homelab ]]; then
  default_builder=fast
fi
builder=${HOMELAB_CACHE_BUILDER:-$default_builder}
# A dropped cache.nixos.org download (an HTTP 416 on resume) otherwise fails
# the derivation outright; build it from source instead.
NIX_CONFIG="${NIX_CONFIG:-}"$'\nfallback = true'
export NIX_CONFIG
started=$SECONDS
if [[ "$builder" == fast ]]; then
  # Build only what the cache lacks; see scripts/ci/cache_missing.py. The unit
  # suite (repository-contract) is no target: its input is the whole tree, so
  # every commit would run it again here.
  selection='flake: {'
  for index in "${!build_targets[@]}"; do
    selection+=" target${index} = flake.${build_targets[index]#*#};"
  done
  nix-eval-jobs --force-recurse --flake "$flake#" --select "$selection }" \
    --workers 2 --max-memory-size 2048 > "$cache_work/evaluated"
  python -m scripts.ci.cache_missing \
    --cache "${HOMELAB_CACHE_URL:-http://10.0.30.20:8090}" \
    < "$cache_work/evaluated" | sort -V > "$cache_work/missing"
  mapfile -t missing < "$cache_work/missing"
  if ((${#missing[@]} == 0)); then
    echo "Cache is current: all ${#build_targets[@]} targets are published."
    exit 0
  fi
  unpublished=()
  for name in "${missing[@]}"; do
    unpublished+=("${build_targets[${name#target}]}")
  done
  build_targets=("${unpublished[@]}")
  printf 'Publishing %s\n' "${build_targets[@]#*#}"
fi
# A failed fast-builder target still publishes the targets that built, then
# fails the run: an all-or-nothing push let one flaky VM check keep every
# check out of niks3, so each full validation rebuilt them (2026-11-21).
build_status=0
case "$builder" in
  fast)
    # VM checks emulate their machines (no KVM in CI containers), and four
    # of them at once on a two-CPU slot timed out booting niks3's two VMs
    # for six hours (2026-11-21). They build after the rest, one at a time.
    selections=('flake: {' 'flake: {')
    for index in "${!build_targets[@]}"; do
      pass=0
      for serial in "${serial_targets[@]}"; do
        [[ "$serial" == "${build_targets[index]}" ]] && pass=1
      done
      selections[pass]+=" target${index} = flake.${build_targets[index]#*#};"
    done
    reports=()
    for pass in 0 1; do
      [[ "${selections[pass]}" == 'flake: {' ]] && continue
      jobs=$((pass == 0 ? 2 : 1))
      status=0
      nix-fast-build --flake "$flake#" --select "${selections[pass]} }" \
        --eval-workers 2 --eval-max-memory-size 2048 --max-jobs "$jobs" \
        --no-nom --out-link "$cache_work/result-$pass" \
        --result-file "$cache_work/results-$pass.json" || status=$?
      ((status == 0)) || build_status=$status
      reports+=(--report "$status" "$cache_work/results-$pass.json")
    done
    python -m scripts.ci.cache_results "${reports[@]}" \
      "${#build_targets[@]}" "$cache_work/paths" "$cache_work/derivations"
    ;;
  native)
    limits=()
    if [[ "$target_set" == nixos-laptop ]]; then
      limits=(--max-jobs 1 --cores 2)
    fi
    if [[ "$target_set" == nixos-shells ]]; then
      successful=()
      for target in "${build_targets[@]}"; do
        if nix build --no-link --max-jobs 1 --cores 2 --print-out-paths "$target" > "$cache_work/output"; then
          cat "$cache_work/output" >> "$cache_work/paths"
          successful+=("$target")
        else
          printf 'Failed to build %s\n' "$target" >&2
          build_status=1
        fi
      done
      ((${#successful[@]})) || exit 1
      build_targets=("${successful[@]}")
    else
      nix build --no-link "${limits[@]}" --print-out-paths "${build_targets[@]}" > "$cache_work/paths"
    fi
    ;;
  *)
    echo "Unknown cache builder: $builder (expected fast or native)" >&2
    exit 2
    ;;
esac
echo "Cache build: builder=$builder targets=${#build_targets[@]} elapsed_seconds=$((SECONDS - started))"

# niks3 is the only Nix cache; Attic no longer serves or receives paths
# (docs/runbooks/ci-pipelines.md).
if [[ -z "${NIKS3_TOKEN:-}" ]]; then
  echo "Build finished; NIKS3_TOKEN is not set, so upload is skipped."
  exit "$build_status"
fi
nix flake archive --json --no-write-lock-file "$flake" > "$cache_work/archive.json"
python -m scripts.ci.cache_sources "$cache_work/archive.json" >> "$cache_work/paths"
if [[ "$builder" == native ]]; then
  nix path-info --derivation "${build_targets[@]}" > "$cache_work/derivations"
fi
mapfile -t build_derivations < "$cache_work/derivations"
nix-store --query --requisites --include-outputs "${build_derivations[@]}" >> "$cache_work/paths"
awk '!seen[$0]++' "$cache_work/paths" > "$cache_work/unique"

printf '%s' "$NIKS3_TOKEN" > "$cache_work/niks3-token"
started=$SECONDS
niks3_status=0
niks3 push --stdin --server-url http://10.0.30.20:8090 \
  --auth-token-path "$cache_work/niks3-token" --retry-timeout 2m \
  < "$cache_work/unique" > "$cache_work/niks3.jsonl" || niks3_status=$?
jq -r 'select(.status == "error") | "  \(.path): \(.message)"' \
  "$cache_work/niks3.jsonl" > "$cache_work/niks3-errors"
ok=$(jq -s '[.[] | select(.status == "ok")] | length' "$cache_work/niks3.jsonl")
echo "niks3 push: ok=$ok elapsed_seconds=$((SECONDS - started))"
if [[ -s "$cache_work/niks3-errors" || "$niks3_status" -ne 0 ]]; then
  printf 'niks3 failed %d path(s) (exit %d):\n' \
    "$(wc -l < "$cache_work/niks3-errors")" "$niks3_status" >&2
  cat "$cache_work/niks3-errors" >&2
  exit 1
fi
if [[ "$build_status" -ne 0 ]]; then
  echo "Published the targets that built; builder exited $build_status." >&2
  exit "$build_status"
fi
if [[ "$target_set" == nixos-laptop && -f "$flake/checks/laptop-smoke.nix" ]]; then
  HOMELAB_CACHE_BUILDER=native timeout -k 1m 30m bash scripts/ci/cache.sh "$flake" nixos-shells ||
    echo "WARNING: shell cache incomplete. Laptop closure published successfully." >&2
fi
