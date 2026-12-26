#!/usr/bin/env bash
# pack-layers.sh OUT ROOT... : copy the closure of ROOTs into OUT/0..5, each
# at most LIMIT bytes (first fit, largest paths first), so every image layer
# stays small enough for zot to hash before the push times out.
set -euo pipefail
out=$1
shift
limit=${LIMIT:-900000000}
slots=6
for ((i = 0; i < slots; i++)); do
  mkdir -p "$out/$i/nix/store"
  used[i]=0
done
nix-store -q --requisites "$@" | while read -r path; do
  printf '%s %s\n' "$(du -sb --apparent-size "$path" | cut -f1)" "$path"
done | sort -rn >/tmp/sizes
while read -r size path; do
  placed=
  for ((i = 0; i < slots; i++)); do
    if ((used[i] + size <= limit)) || ((used[i] == 0)); then
      cp -a "$path" "$out/$i/nix/store/"
      used[i]=$((used[i] + size))
      placed=1
      break
    fi
  done
  if [[ -z "$placed" ]]; then
    echo "closure does not fit in $slots layers of $limit bytes" >&2
    exit 1
  fi
done </tmp/sizes
for ((i = 0; i < slots; i++)); do
  echo "layer $i: ${used[i]} bytes"
done
