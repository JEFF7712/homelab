#!/usr/bin/env bash
# Fetch the retained Bookshelf NuGet feed from Forgejo generic packages
# (JEFF7712/bookshelf-nuget v1) and verify every package against
# nuget-manifest.json. Run from the repository root:
#   FORGEJO_SOURCE_READ_TOKEN=... bash services/bookshelf/scripts/fetch-nuget.sh
set -euo pipefail

: "${FORGEJO_SOURCE_READ_TOKEN:?FORGEJO_SOURCE_READ_TOKEN is required}"
forgejo="${FORGEJO_URL:-http://10.0.30.20:3000}"
service_dir="$(cd "$(dirname "$0")/.." && pwd)"
manifest="$service_dir/nuget-manifest.json"
feed="$service_dir/nuget-feed"

mkdir -p "$feed"
python3 "$service_dir/scripts/fetch_mirror.py" "$forgejo" "$manifest" "$feed" "nuget feed"
