#!/usr/bin/env bash
# Trusted read-only operation. Validation sandboxes have no source credentials.
set -euo pipefail
cd "$(dirname "$0")/../.."
: "${FORGEJO_SOURCE_READ_TOKEN:?missing source read credential}"
[[ $(git rev-parse HEAD) == "${CI_COMMIT_SHA:?}" ]]
# The clone plugin can leave both a shallow boundary and a tree filter.
fetch=(--no-tags --no-filter --refetch)
shallow=$(git rev-parse --is-shallow-repository)
if [[ $shallow == true ]]; then fetch+=(--unshallow); fi
# Expand the credential only inside the Git helper, never in the command line.
# shellcheck disable=SC2016
helper='!f() { if [ "$1" = get ]; then printf "%s\n" username=homelab-ci-source "password=$FORGEJO_SOURCE_READ_TOKEN"; fi; }; f'
GIT_TERMINAL_PROMPT=0 git -c credential.helper= \
  -c "credential.https://git.rupan.dev.helper=$helper" \
  -c "credential.http://git.internal:3000.helper=$helper" \
  fetch "${fetch[@]}" origin "$CI_COMMIT_SHA"
unset FORGEJO_SOURCE_READ_TOKEN
exec bash scripts/checks/secrets.sh --full-history
