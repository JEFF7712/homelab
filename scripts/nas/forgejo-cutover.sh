#!/usr/bin/env bash
set -euo pipefail
umask 027
trap 'echo "Forgejo cutover failed at line $LINENO" >&2' ERR
old=/tank/forgejo
mirror=/tank/forgejo-nvme
link=../forgejo-nvme/seed/repositories
live=$old/repositories
saved=$old/repositories.pre-nvme
next=$mirror/seed/repositories
[[ $(findmnt -n -o SOURCE --target "$old") == tank/forgejo ]]
[[ $(findmnt -n -o SOURCE --target "$mirror") == zroot/forgejo ]]
[[ -s $mirror/verified && ! -L $mirror/seed && ! -L $next ]]
check_tree() {
  [[ -s $1/jeff7712/homelab.git/HEAD && -s $1/jeff7712/nixos-config.git/HEAD ]]
}
check_tree "$next"
if [[ -L $live ]]; then
  [[ $(readlink "$live") == "$link" && $live -ef $next ]]
  exit 0
fi
check_tree "$live"
[[ ! -e $saved && ! -L $saved ]]
displaced=$(mktemp -d "$mirror/seed/displaced.XXXXXXXX")
rsync -aHAXc --numeric-ids --delete-delay --backup --backup-dir="$displaced" "$live/" "$next/"
changes=$(rsync -aHAXnci --numeric-ids --delete "$live/" "$next/")
[[ -z $changes ]]
check_tree "$next"
sync -f "$next"
ln -sT "$link" "$saved"
if ! mv --exchange --no-copy -T "$live" "$saved"; then
  if [[ ! -L $live && -L $saved && $(readlink "$saved") == "$link" ]]; then
    unlink "$saved"
  fi
  exit 1
fi
sync -f "$old"
[[ $live -ef $next && ! -L $saved ]]
echo 'Verified Forgejo repository cutover to zroot/forgejo'
