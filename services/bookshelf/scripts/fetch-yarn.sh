#!/usr/bin/env bash
# Fetch the retained Bookshelf yarn offline mirror from Forgejo generic
# packages (JEFF7712/bookshelf-yarn v1) and verify every tarball against
# yarn-manifest.json. Run from the repository root:
#   FORGEJO_SOURCE_READ_TOKEN=... bash services/bookshelf/scripts/fetch-yarn.sh
set -euo pipefail

: "${FORGEJO_SOURCE_READ_TOKEN:?FORGEJO_SOURCE_READ_TOKEN is required}"
forgejo="${FORGEJO_URL:-http://10.0.30.20:3000}"
service_dir="$(cd "$(dirname "$0")/.." && pwd)"
manifest="$service_dir/yarn-manifest.json"
mirror="$service_dir/yarn-mirror"

mkdir -p "$mirror"
python3 "$service_dir/scripts/fetch_mirror.py" "$forgejo" "$manifest" "$mirror" "yarn mirror"
