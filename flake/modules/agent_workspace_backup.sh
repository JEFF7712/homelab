# Backs up the workspace disks from a btrfs snapshot. Never fails the unit: a
# failed unit blocks host deployments, so the metric reports it and the
# AgentWorkspaceBackupStale alert fires.
stage="$PERSIST/agent-workspace-backup"
frozen="$stage/frozen"

drop_snapshot() {
  if [[ -e "$frozen" ]]; then
    btrfs subvolume delete "$frozen"
  fi
}

backup() {
  install -d -m 0700 "$stage" &&
    drop_snapshot &&
    { restic cat config > /dev/null 2>&1 || restic init; } &&
    btrfs subvolume snapshot -r "$PERSIST" "$frozen" &&
    # A fixed snapshot name lets each run skip what its parent already holds.
    restic --retry-lock 1h backup --host "$BACKUP_HOST" --tag agent-workspaces \
      "$frozen/$WORKSPACES" &&
    drop_snapshot || return 1
  if [[ "$(date +%u)" == 7 ]]; then
    restic --retry-lock 1h forget --host "$BACKUP_HOST" --tag agent-workspaces \
      --group-by host,tags --keep-daily 7 --keep-weekly 4 --keep-monthly 3 \
      --prune &&
      restic --retry-lock 1h check --read-data-subset=5%
  fi
}

status=0
if backup; then
  status=1
fi
drop_snapshot || true

name=agent_workspace_backup_last_success_timestamp_seconds
last=0
if ((status)); then
  last=$(date +%s)
elif [[ -f "$METRICS" ]]; then
  last=$(grep "^$name " "$METRICS" | cut -d' ' -f2 || true)
fi
cat > "$METRICS.tmp" << EOF
# HELP agent_workspace_backup_last_status Result of the last agent workspace backup (1=success, 0=failure)
# TYPE agent_workspace_backup_last_status gauge
agent_workspace_backup_last_status $status
# HELP $name Time of the last complete agent workspace backup, 0 if none
# TYPE $name gauge
$name ${last:-0}
EOF
chmod 0644 "$METRICS.tmp"
mv -f "$METRICS.tmp" "$METRICS"
