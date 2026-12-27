#!/usr/bin/env bash
set -euo pipefail
if [[ -z "${LAPTOP_PLAN:-}" ]]; then
  cd "$(dirname "$0")/../.."
  LAPTOP_PLAN=config/ci/laptop-cache-paths.txt
fi
cache=http://10.0.30.20:8090
upstream=https://cache.nixos.org
missing=()
while read -r path; do
  [[ "$path" =~ ^/nix/store/[a-z0-9]{32}-[A-Za-z0-9.+_=-]+$ ]] || exit 2
  hash=${path#/nix/store/}
  status=$(curl --max-time 8 --silent --show-error --head -o /dev/null -w '%{http_code}' "$cache/${hash:0:32}.narinfo")
  case "$status" in
    200) ;;
    404) missing+=("$path") ;;
    *) printf 'Unexpected cache response %s\n' "$status" >&2; exit 1 ;;
  esac
done < "$LAPTOP_PLAN"
if ((${#missing[@]} == 0)); then
  printf 'Laptop project dependencies already cached.\n'
  exit 0
fi
((${#missing[@]} <= 32))
umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
nix path-info --store "$upstream" -r --json --json-format 1 "${missing[@]}" > "$work/info"
jq -e 'length > 0 and (map(.narSize) | add) <= 5368709120 and all(.[]; any(.signatures[]; startswith("cache.nixos.org-1:")))' "$work/info" >/dev/null
if [[ -n "${LAPTOP_TOKEN_PATH:-}" ]]; then
  jq -e '(map(.narSize) | add) <= 1073741824' "$work/info" >/dev/null
fi
nix copy --from "$upstream" --option require-sigs true "${missing[@]}"
jq -r 'keys[]' "$work/info" > "$work/paths"
if [[ -n "${LAPTOP_TOKEN_PATH:-}" ]]; then
  cp "$LAPTOP_TOKEN_PATH" "$work/token"
else
  printf %s "$NIKS3_TOKEN" > "$work/token"
fi
niks3 push --stdin --server-url "$cache" --auth-token-path "$work/token" --retry-timeout 2m < "$work/paths" > "$work/push"
jq -se 'length > 0 and all(.[]; .status != "error")' "$work/push" >/dev/null
for path in "${missing[@]}"; do
  hash=${path#/nix/store/}
  curl --max-time 8 -fsSI -o /dev/null "$cache/${hash:0:32}.narinfo"
done
printf 'Laptop project cache warmed %d roots\n' "${#missing[@]}"
