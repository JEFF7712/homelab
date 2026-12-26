# Runs one reel job from the reels work volume (docs/runbooks/reels.md).
#
# /work/<id>/job.json is {"cmd": [argv...], "env": {"NAME": "value"}}. The
# project is /work/<id>/project.tgz, unpacked onto the pod's local /tmp
# (NFS takes minutes to write node_modules' ~20k files), or a ready
# /work/<id>/project directory. The command runs in the project with its
# output under /work/<id>/out. render.log gets stdout and stderr. The job ends with DONE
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
if [[ ! -f "$dir/job.json" || ! (-f "$dir/project.tgz" || -d "$dir/project") ]]; then
  echo "reel-job: $dir needs job.json and project.tgz or project/" >&2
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

project="$dir/project"
if [[ -f "$dir/project.tgz" ]]; then
  project="${REEL_LOCAL:-/tmp}/project"
  rm -rf "$project"
  mkdir -p "$project"
  if ! tar -xzf "$dir/project.tgz" -C "$project" >>"$dir/render.log" 2>&1; then
    echo "reel-job: could not unpack project.tgz" >>"$dir/render.log"
    marker FAILED 2
    exit 2
  fi
  echo "unpacked project.tgz in $(($(date +%s) - start)) s" >>"$dir/render.log"
fi
cd "$project" || exit 2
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
