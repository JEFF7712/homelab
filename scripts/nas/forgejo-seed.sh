#!/usr/bin/env bash
set -euo pipefail
umask 027
trap 'echo "Forgejo seed failed at line $LINENO: $BASH_COMMAND" >&2' ERR
dataset=zroot/forgejo
source=/tank/forgejo
target=/run/forgejo-seed
frozen=/run/forgejo-seed-snapshot
[[ $(findmnt -n -o SOURCE --target "$source") == tank/forgejo ]]
[[ $(zpool list -H -o health zroot) == ONLINE ]]
[[ $(zfs get -Hp -o value available zroot) -gt $((64 * 1024 ** 3)) ]]
[[ ! -L "$source/repositories" ]]
if ! zfs list -H "$dataset" >/dev/null 2>&1; then
  zfs create -o mountpoint=legacy -o quota=32G -o com.rupan:purpose=forgejo-seed "$dataset"
fi
[[ $(zfs get -H -o value com.rupan:purpose "$dataset") == forgejo-seed ]]
[[ $(zfs get -H -o value mounted "$dataset") == no ]]
mount -t zfs "$dataset" "$target"
trap 'umount "$target"' EXIT
[[ $(findmnt -n -o SOURCE --target "$target") == "$dataset" ]]
if [[ -s "$target/verified" ]]; then exit 0; fi
install -d -m0750 -o forgejo -g forgejo "$target/seed"
snapshot=$(zfs list -H -t snapshot -r -o name -S creation tank/forgejo | awk -F@ '$2 ~ /^autosnap_.*_hourly$/ && !seen++ { print $2 }')
[[ -n "$snapshot" ]]
# ZFS automounts .zfs/snapshot in the host's mount namespace, which this
# unit's private namespace never sees, so mount the snapshot here.
mount -t zfs "tank/forgejo@$snapshot" "$frozen"
trap 'umount "$frozen" "$target"' EXIT
src="$frozen/repositories"
dst="$target/seed/repositories"
[[ -d "$src/jeff7712/homelab.git" && -d "$src/jeff7712/nixos-config.git" ]]
printf 'Seeding %s from %s\n' "$dataset" "$snapshot"
runuser -u forgejo -- rsync -aHAX --numeric-ids --stats "$src/" "$dst/"
changes=$(runuser -u forgejo -- rsync -aHAXnci --numeric-ids --delete "$src/" "$dst/")
[[ -z "$changes" ]]
runuser -u forgejo -- python3 "$1" "$src" "$dst"
printf '%s\n' "$snapshot" >"$target/verified"
echo 'Forgejo seed verified'
