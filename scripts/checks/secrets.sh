#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."

if [[ ${1:-} == --full-history ]]; then
  if [[ $(git rev-parse --is-shallow-repository) != false ]]; then
    echo "Full history required. Fetch with git fetch --unshallow first." >&2
    exit 2
  fi
  git --no-lazy-fetch rev-list --objects --missing=error HEAD >/dev/null
  exec gitleaks detect --source . --redact --log-opts=HEAD
fi

# On a push, CI's shallow clone holds one commit whose diff is the whole tree;
# scanning all 40 MB took 30 s of a two-minute gate. The policy service lists
# the files changed since main, so scan those. The separate nightly
# secret-history operation checks commits absent from shallow validation clones.
if [[ "${CI_PIPELINE_SOURCE:-${CI_PIPELINE_EVENT:-}}" == push && -z "${CI_COMMIT_TAG:-}" &&
  -n "${CI_SCOPE_FILES:-}" && $(git rev-parse --is-shallow-repository) == true ]]; then
  if changed=$(jq -er 'if all(.[]; test("^[A-Za-z0-9_.][A-Za-z0-9_@+=,./-]*$")) then join(" ") else error end' <<<"$CI_SCOPE_FILES" 2>/dev/null) &&
    [[ -n "$changed" && " $changed " != *" .gitleaks"* ]]; then
    gitleaks detect --source . --redact --log-opts="HEAD -- $changed"
    exit $?
  fi
  echo "changed files unusable for a scoped secret scan; scanning the whole tree" >&2
fi

base=""
source="${CI_PIPELINE_SOURCE:-${CI_PIPELINE_EVENT:-}}"

# Outside CI, scan the commits this checkout adds to main: the 6,600 already
# there took 7 to 16 minutes, the slowest lane of every local full gate. A
# change to the Gitleaks configuration can expose old commits, so rescan them.
if [[ -z "$source" && -z "${CI:-}" ]] &&
  local_base=$(git merge-base origin/main HEAD 2>/dev/null) &&
  git diff --quiet "$local_base" -- '.gitleaks*' &&
  untracked=$(git ls-files --others -- '.gitleaks*') && [[ -z "$untracked" ]]; then
  gitleaks detect --source . --redact --log-opts="$local_base..HEAD"
  exit $?
fi

case "$source" in
  merge_request_event|pull_request) base="${CI_MERGE_REQUEST_DIFF_BASE_SHA:-${CI_MERGE_BASE:-}}" ;;
  push)
    if [[ -z "${CI_COMMIT_TAG:-}" ]]; then
      base="${CI_COMMIT_BEFORE_SHA:-${CI_PREV_COMMIT_SHA:-}}"
    fi
    ;;
esac

if [[ "$base" =~ ^[0-9a-f]{40}$ && ! "$base" =~ ^0+$ ]]; then
  if ! git cat-file -e "$base^{commit}" 2>/dev/null; then
    # Sandboxed clones may hold no credential for origin (the clone step
    # used its own), so tolerate a failed fetch and check again below.
    git fetch --no-tags origin "$base" || true
  fi
  if git cat-file -e "$base^{commit}" 2>/dev/null; then
    if [[ $(git rev-parse --is-shallow-repository) == true ]]; then
      git fetch --no-tags --unshallow origin || true
    fi
    git merge-base --is-ancestor "$base" HEAD
    gitleaks detect --source . --redact --log-opts="$base..HEAD"
    exit $?
  fi
  echo "secret scan base unavailable in this clone; scanning present history" >&2
fi

if [[ -n "$source" && $(git rev-parse --is-shallow-repository) == true ]]; then
  git fetch --no-tags --unshallow origin || true
fi
gitleaks detect --source . --redact
