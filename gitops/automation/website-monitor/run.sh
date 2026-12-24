#!/bin/sh
# Run the website monitors on their former CronJob cadences from one
# long-lived pod: health every 5 minutes, image changes every 15. As
# CronJobs they started 384 pods a day for runs of a few seconds each.
#
# Both scripts read /config, which used to be a projected volume over two
# ConfigMaps; plain ConfigMap volumes are linked into it instead, so edits
# still arrive through the volume paths.
set -u

for file in /etc/website-monitor/*/*; do
  ln -sf "${file}" "/config/${file##*/}"
done

trap 'exit 0' TERM INT

next_health=0
next_image=0
# Consecutive failed runs of each monitor.
health_failed=0
image_failed=0

run() {
  # The worst health check (9 sites x 25 s) stays under this limit.
  if timeout 270 /bin/sh "/config/$1"; then
    echo "$(date -u +%FT%TZ) $1 ok"
    return 0
  fi
  echo "$(date -u +%FT%TZ) $1 failed" >&2
  return 1
}

while :; do
  now="$(date +%s)"
  if [ "${now}" -ge "${next_health}" ]; then
    if run healthcheck.sh; then health_failed=0; else health_failed=$((health_failed + 1)); fi
    next_health=$((now - now % 300 + 300))
  fi
  if [ "${now}" -ge "${next_image}" ]; then
    if run image-watch.sh; then image_failed=0; else image_failed=$((image_failed + 1)); fi
    next_image=$((now - now % 900 + 900))
  fi
  # Two failed runs in a row make the pod unready, so a monitor that keeps
  # failing raises KubeDeploymentReplicasMismatch, as failed CronJob runs
  # raised CronJobLastRunFailed; a single transient failure does not.
  if [ "${health_failed}" -lt 2 ] && [ "${image_failed}" -lt 2 ]; then
    touch /tmp/healthy
  else
    rm -f /tmp/healthy
  fi
  sleep 15 &
  wait $!
done
