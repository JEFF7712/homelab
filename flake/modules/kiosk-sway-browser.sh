swaymsg=$1
browser=$2

# Check the originating compositor so a stale launcher cannot join a new session.
while "$swaymsg" --socket "${SWAYSOCK:?}" --type get_version >/dev/null 2>&1; do
  "$browser"
  printf 'Kiosk Chromium exited with status %s; checking Sway again in 3 seconds\n' "$?" >&2
  sleep 3
done
