swaymsg=$1
browser=$2

# Seconds between output checks, and consecutive dark checks before the
# browser stops, so a TV switching modes does not restart the kiosk.
poll=5
dark_limit=3

# Check the originating compositor so a stale launcher cannot join a new session.
sway_alive() {
  "$swaymsg" --socket "${SWAYSOCK:?}" --type get_version >/dev/null 2>&1
}

# Chromium with no active output (display off or unplugged) busy-loops
# against Sway, near a core between them, so it runs only while one is lit.
output_active() {
  "$swaymsg" --socket "$SWAYSOCK" --type get_outputs --raw 2>/dev/null |
    jq -e 'any(.[]; .active)' >/dev/null 2>&1
}

stop_when_dark() {
  local dark=0
  while sleep "$poll"; do
    if output_active; then
      dark=0
    elif ((++dark >= dark_limit)); then
      printf 'No active Sway output; stopping Kiosk Chromium until one returns\n' >&2
      kill "$1" 2>/dev/null
      return
    fi
  done
}

while sway_alive; do
  if ! output_active; then
    sleep "$poll"
    continue
  fi
  "$browser" &
  browser_pid=$!
  stop_when_dark "$browser_pid" &
  watcher_pid=$!
  wait "$browser_pid"
  status=$?
  kill "$watcher_pid" 2>/dev/null
  wait "$watcher_pid" 2>/dev/null
  printf 'Kiosk Chromium exited with status %s; checking Sway again in 3 seconds\n' "$status" >&2
  sleep 3
done
