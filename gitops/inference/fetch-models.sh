#!/bin/sh
# Download each pinned model file once and refuse it unless its SHA-256
# matches models.txt. A verified file gets a .sha256 marker so restarts skip
# rehashing gigabytes over NFS.
set -eu
grep -v '^#' /config/models.txt | while read -r dir repo revision file digest; do
  [ -n "$dir" ] || continue
  target="/models/$dir/$file"
  if [ -f "$target" ] && [ "$(cat "$target.sha256" 2>/dev/null)" = "$digest" ]; then
    continue
  fi
  mkdir -p "/models/$dir"
  partial="$target.partial"
  echo "fetching $repo@$revision $file"
  curl -fL --retry 5 --retry-delay 10 -C - -o "$partial" \
    "https://huggingface.co/$repo/resolve/$revision/$file"
  actual="$(sha256sum "$partial" | cut -d' ' -f1)"
  if [ "$actual" != "$digest" ]; then
    echo "digest mismatch for $file: got $actual, want $digest" >&2
    rm -f "$partial"
    exit 1
  fi
  mv "$partial" "$target"
  echo "$digest" >"$target.sha256"
done
