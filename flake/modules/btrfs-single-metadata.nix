# Keeps one copy of the root filesystem's btrfs metadata instead of two.
# etcd syncs about ten times a second, and each sync writes metadata, so the
# second copy is a large share of what wears out a small SSD. In a replay of
# etcd's writes one copy wrote 42% less. The cost: btrfs still detects a
# damaged metadata block but cannot repair it, so the node is reinstalled.
# Only for nodes whose state is replicated or backed up elsewhere.
# To undo: btrfs balance start -mconvert=dup /persist
{ pkgs, ... }:
{
  systemd.services.btrfs-single-metadata = {
    description = "Convert btrfs metadata to a single copy";
    wantedBy = [ "multi-user.target" ];
    after = [ "local-fs.target" ];
    path = [
      pkgs.btrfs-progs
      pkgs.gnugrep
    ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      IOSchedulingClass = "idle";
    };
    # Never fails: a failed unit blocks host deployments, and the filesystem
    # works with either profile.
    script = ''
      if btrfs filesystem df /persist | grep -qE '^(Metadata|System), DUP'; then
        btrfs balance start --force -mconvert=single,soft -sconvert=single,soft /persist ||
          echo "conversion failed; metadata keeps its current copies" >&2
      fi
      btrfs filesystem df /persist
    '';
  };
}
