#!/usr/bin/env bash
# Lint YAML or check Nix formatting:
#   lint-changed.sh yaml <directory...>
#   lint-changed.sh nix
#
# Both tools judge each file alone and take 10 to 70 s over the whole tree, so
# outside CI this checks the files that differ from main, uncommitted ones
# included. CI, a checkout without origin/main, and a change to the lint
# configuration or the pinned tools check every file.
set -euo pipefail
cd "$(dirname "$0")/../.."

changed_files() {
  local base
  [[ -z "${CI:-}${CI_PIPELINE_EVENT:-}${CI_PIPELINE_SOURCE:-}" ]] || return 1
  base=$(git merge-base origin/main HEAD 2>/dev/null) || return 1
  git diff --quiet "$base" -- .yamllint.yml flake/flake.nix flake/flake.lock scripts/checks/lint-changed.sh || return 1
  git diff -z --name-only --diff-filter=d "$base" -- "$@" &&
    git ls-files -z --others --exclude-standard -- "$@"
}

# A pipe or process substitution would hide Git's exit status. A regular
# file also preserves NUL delimiters that shell variables cannot hold.
listed=$(mktemp)
trap 'rm -f "$listed"' EXIT
kind=$1
shift
case "$kind" in
  yaml)
    if changed_files "${@/%//*.yaml}" "${@/%//*.yml}" >"$listed"; then
      mapfile -d '' -t files <"$listed"
    else
      files=("$@")
    fi
    command=(yamllint)
    ;;
  nix)
    if ! changed_files '*.nix' >"$listed"; then
      git ls-files -z -co --exclude-standard -- '*.nix' >"$listed"
    fi
    mapfile -d '' -t files <"$listed"
    command=(nixfmt --check)
    ;;
  *)
    echo "usage: lint-changed.sh yaml <directory...> | nix" >&2
    exit 64
    ;;
esac
# Prefix option-like paths only, keeping yamllint's ignore matches intact.
for i in "${!files[@]}"; do
  if [[ ${files[i]} == -* ]]; then files[i]="./${files[i]}"; fi
done
if ((${#files[@]})); then "${command[@]}" "${files[@]}"; fi
