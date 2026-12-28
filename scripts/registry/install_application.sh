#!/usr/bin/env bash
# Run as root in /persist/zot. Keep the lock until the operator client has
# tested the new login. EOF before confirmation also rolls back.
set -euo pipefail
umask 077
exec 9<.
flock -n 9
read -r keep users_size policy_size
mkdir -m 0700 "$keep"
head -c "$users_size" > "$keep/new-users"
head -c "$policy_size" > "$keep/new-policy"
read -r old_users old_policy new_users new_policy

check_pair() {
    printf '%s  %s\n' "$1" "$2" "$3" "$4" | sha256sum --check --status
}
check_pair "$new_users" "$keep/new-users" "$new_policy" "$keep/new-policy"
watch=zot-credentials.path
systemctl is-active --quiet "$watch"
trap 'systemctl start "$watch"' EXIT
systemctl stop "$watch"
cp -p htpasswd access-control.json "$keep/"
check_pair "$old_users" "$keep/htpasswd" "$old_policy" "$keep/access-control.json"
check_pair "$old_users" htpasswd "$old_policy" access-control.json

restore() {
    # Keep both originals for the operator even after an automatic restore.
    cp -p "$keep/htpasswd" "$keep/restore-users"
    cp -p "$keep/access-control.json" "$keep/restore-policy"
    mv -f "$keep/restore-users" htpasswd
    mv -f "$keep/restore-policy" access-control.json
    systemctl restart zot
    echo restored
}
(
    trap restore EXIT
    mv -f "$keep/new-users" htpasswd
    mv -f "$keep/new-policy" access-control.json
    systemctl restart zot
    echo ready
    decision=
    read -r decision || true
    trap - EXIT
    check_pair "$new_users" htpasswd "$new_policy" access-control.json
    if [[ $decision != verified ]]; then
        restore
    fi
)
