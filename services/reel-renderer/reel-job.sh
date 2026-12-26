# Runs one reel job from the reels work volume (docs/runbooks/reels.md).
#
# /work/<id>/job.json is {"cmd": [argv...], "env": {"NAME": "value"}}. The
# command runs inside /work/<id>/project with its output under
# /work/<id>/out. render.log gets stdout and stderr. The job ends with DONE
# or FAILED (JSON: exit code, seconds, node) beside job.json. A pod stopped
# by SIGTERM (preempted for song-timeline, evicted, deleted) writes neither,
# because the Job runs it again on another pod.
id="${REEL_JOB_ID:-}"
if [[ -z "$id" ]]; then
  id="${JOB_NAME#reel-}"
fi
if [[ ! "$id" =~ ^[a-z0-9][a-z0-9-]{0,50}$ ]]; then
  echo "reel-job: invalid job id '${id}'" >&2
  exit 2
fi
dir="${REEL_WORK:-/work}/$id"
marker() {
  jq -n --arg node "${NODE_NAME:-}" --arg pod "${HOSTNAME:-}" \
    --argjson code "$2" --argjson seconds "$(($(date +%s) - start))" \
    '{exit: $code, seconds: $seconds, node: $node, pod: $pod}' >"$dir/$1.tmp"
  mv "$dir/$1.tmp" "$dir/$1"
}
start=$(date +%s)
if [[ ! -f "$dir/job.json" || ! -d "$dir/project" ]]; then
  echo "reel-job: $dir needs job.json and project/" >&2
  [[ -d "$dir" ]] && marker FAILED 2
  exit 2
fi
rm -f "$dir/DONE" "$dir/FAILED"
mkdir -p "$dir/out" "${HOME:-/tmp/home}"

mapfile -d '' argv < <(jq -j '.cmd[] | tostring, "\u0000"' "$dir/job.json")
mapfile -d '' envs < <(jq -j '(.env // {}) | to_entries[] | "\(.key)=\(.value)", "\u0000"' "$dir/job.json")
if [[ ${#argv[@]} -eq 0 ]]; then
  echo "reel-job: job.json has no cmd" >"$dir/render.log"
  marker FAILED 2
  exit 2
fi

{
  echo "reel-job $id on ${NODE_NAME:-?} pod ${HOSTNAME:-?} at $(date -u +%FT%TZ)"
  printf 'cmd:'
  printf ' %q' "${argv[@]}"
  echo
} >"$dir/render.log"

cd "$dir/project" || exit 2
env REEL_JOB_ID="$id" REEL_JOB_DIR="$dir" REEL_OUT="$dir/out" "${envs[@]}" "${argv[@]}" >>"$dir/render.log" 2>&1 &
child=$!
# Forward a stop to the command and leave no marker: the Job retries.
trap 'kill -TERM "$child" 2>/dev/null; wait "$child"; echo "reel-job: stopped by SIGTERM" >>"$dir/render.log"; exit 143' TERM INT
code=0
wait "$child" || code=$?
trap - TERM INT
echo "reel-job: exit $code after $(($(date +%s) - start)) s" >>"$dir/render.log"
if [[ $code -eq 0 ]]; then
  marker DONE 0
else
  marker FAILED "$code"
fi
exit "$code"
