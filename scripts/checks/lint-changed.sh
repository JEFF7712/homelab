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
  git diff --quiet "$base" -- .yamllint.yml flake/flake.lock scripts/checks/lint-changed.sh || return 1
  git -c core.quotePath=false diff --name-only --diff-filter=d "$base" -- "$@" &&
    git -c core.quotePath=false ls-files --others --exclude-standard -- "$@"
}

kind=$1
shift
case "$kind" in
  yaml)
    if listed=$(changed_files "${@/%//*.yaml}" "${@/%//*.yml}"); then
      mapfile -t files < <(printf '%s' "$listed")
    else
      files=("$@")
    fi
    command=(yamllint)
    ;;
  nix)
    if listed=$(changed_files '*.nix'); then
      mapfile -t files < <(printf '%s' "$listed")
    else
      mapfile -t files < <(git ls-files -co --exclude-standard '*.nix')
    fi
    command=(nixfmt --check)
    ;;
  *)
    echo "usage: lint-changed.sh yaml <directory...> | nix" >&2
    exit 64
    ;;
esac
if ((${#files[@]})); then "${command[@]}" "${files[@]}"; fi
