#!/usr/bin/env bash
set -euo pipefail
umask 027
trap 'echo "Forgejo seed failed at line $LINENO: $BASH_COMMAND" >&2' ERR
dataset=zroot/forgejo
source=/tank/forgejo
target=/tank/forgejo-nvme
[[ $(findmnt -n -o SOURCE --target "$source") == tank/forgejo ]]
[[ $(zpool list -H -o health zroot) == ONLINE ]]
[[ $(zfs get -Hp -o value available zroot) -gt $((64 * 1024 ** 3)) ]]
[[ ! -L "$source/repositories" ]]
[[ $(zfs get -H -o value com.rupan:purpose "$dataset") == forgejo-seed ]]
findmnt -n -o SOURCE,TARGET --mountpoint "$target"
[[ $(findmnt -n -o SOURCE --mountpoint "$target") == "$dataset" ]]
if [[ -s "$target/verified" ]]; then exit 0; fi
install -d -m0750 -o forgejo -g forgejo "$target/seed"
snapshot=$(zfs list -H -t snapshot -r -o name -S creation tank/forgejo | awk -F@ '$2 ~ /^autosnap_.*_hourly$/ && !seen++ { print $2 }')
[[ -n "$snapshot" ]]
src="$source/.zfs/snapshot/$snapshot/repositories"
dst="$target/seed/repositories"
[[ -d "$src/jeff7712/homelab.git" && -d "$src/jeff7712/nixos-config.git" ]]
printf 'Seeding %s from %s\n' "$dataset" "$snapshot"
displaced=$(runuser -u forgejo -- mktemp -d "$target/seed/displaced.XXXXXXXX")
runuser -u forgejo -- rsync -aHAXc --numeric-ids --delete-delay --backup --backup-dir="$displaced" --stats "$src/" "$dst/"
changes=$(runuser -u forgejo -- rsync -aHAXnci --numeric-ids --delete "$src/" "$dst/")
[[ -z "$changes" ]]
runuser -u forgejo -- python3 "$1" "$src" "$dst"
printf '%s\n' "$snapshot" >"$target/verified"
echo 'Forgejo seed verified'
