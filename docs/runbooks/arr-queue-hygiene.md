# Lidarr queue hygiene

## Why this exists

Music acquisition and import use different metadata sources:

- soularr / spotify-sync request by Spotify identity,
- Arr-Extended downloads from streaming sources,
- Lidarr imports only what it can match against MusicBrainz metadata.

Singles, mixtapes, and regional tracks that MusicBrainz does not know (or
knows with very different track lengths) stall forever as
`completed` / `importFailed` in the queue, with orphaned directories under
`/config/extended/import/`. Observed 2026-10-02: 45 items / 2.0G, all
`importFailed`, newest ~8h old, oldest ~28h old. Typical messages:

- `Couldn't find similar album for [...]` (release unknown to Lidarr)
- `Worst track match: 34.8% vs 60% [track length, track title]` (streaming
  track lengths differ from the MusicBrainz release)

A second, independent failure mode: Lidarr's per-track automatic searches
hammer apibay.org, which answers `429 TooManyRequests`, so Prowlarr backs
The Pirate Bay off for an hour at a time and Lidarr reports
`Indexers unavailable due to failures`. Mitigation applied 2026-10-02:
automatic search disabled for The Pirate Bay in Lidarr (RSS and interactive
search stay on). Note: a Prowlarr full sync may re-enable it; re-check
`enableAutomaticSearch` on the Lidarr indexer if the 429s return.

## What the CronJob does

`arr-queue-hygiene` (nightly 06:15 America/Chicago, manifest
`gitops/media/arr-queue-hygiene.yaml`, script
`gitops/media/arr-queue-hygiene/hygiene.py`) purges queue items stuck in
`importFailed` longer than `RETENTION_DAYS` (default 3) and curates the
wanted list:

1. Bulk-removes them from the Lidarr queue (`removeFromClient=true`,
   `blocklist=false`, so a later metadata refresh can still import a
   re-grab).
2. Moves their `/config/extended/import/<dir>` folders to a dated
   quarantine directory on the same PVC.
3. Posts a digest to ntfy when `NTFY_URL` / `NTFY_TOPIC` are set.

4. Unmonitors redundant wanted albums: monitored albums with no files whose
   every track's MusicBrainz recording is already on disk in another album
   of the same artist (duplicate single release groups, singles already
   owned on an album). Lidarr imports such a download into the copy it
   already has as an "upgrade", so the duplicate stayed wanted forever and
   soularr re-grabbed it hourly (Mustard "100 Bands", 18 loops by
   2026-12-24). Re-monitor an album in the Lidarr UI to override; the job
   only touches albums with zero files.

It never unmonitors artists or albums with any unowned recording, so
request pressure from soularr is otherwise unchanged; unmatching releases will re-download and re-stall. That is
expected. The permanent fix for a repeat offender is curation: unmonitor
the album in Lidarr, or manual-import it once (see below).

## Operating the queue by hand

Queue status (inside the cluster):

```sh
kubectl exec -n media deploy/lidarr -c lidarr -- sh -c \
  'curl -s -H "X-Api-Key: $LIDARR_API_KEY" \
  http://localhost:8686/api/v1/queue/status'
```

List stuck items with reasons:

```sh
kubectl exec -n media deploy/lidarr -c lidarr -- sh -c \
  'curl -s -H "X-Api-Key: $LIDARR_API_KEY" \
  "http://localhost:8686/api/v1/queue?page=1&pageSize=50" \
  > /tmp/q.json; python3 -c "import json;
  d=json.load(open(\"/tmp/q.json\"));
  [print(r[\"title\"], \"|\", r[\"trackedDownloadState\"]) \
  for r in d[\"records\"]]"'
```

Quarantined downloads live under
`/config/extended/import-quarantine-<date>/` on the `lidarr-config` PVC.
Inspect the quarantined files and metadata before choosing manual import or
cleanup. Do not infer that every file can be downloaded again. Preserve any
needed copy and follow the repository's exact-change approval boundary for
intended persistent-data destruction.

## Verifying the Pirate Bay indexer

```sh
# indexer id 5 in Prowlarr; expect no recent 429/backoff entry
kubectl exec -n media deploy/prowlarr -c prowlarr -- sh -c \
  'KEY=$(grep -o "<ApiKey>[^<]*" /config/config.xml | cut -d">" -f2); \
  curl -s -H "X-Api-Key: $KEY" \
  http://localhost:9696/api/v1/indexerstatus'
```

Lidarr flags the outage as an `IndexerStatusCheck` health warning:

```sh
kubectl exec -n media deploy/lidarr -c lidarr -- sh -c \
  'curl -s -H "X-Api-Key: $LIDARR_API_KEY" \
  http://localhost:8686/api/v1/health'
```

## Lidarr database corruption

`LidarrDatabaseCorrupt` (Loki rule) fires when Lidarr logs
`database disk image is malformed` or TaskManager fails on startup. The
health page stays clean while every scheduled task (RSS sync, import lists,
refresh, backups) silently stops; `/api/v1/system/task` then lists only
RefreshMonitoredDownloads. On 2026-12-07 a broken
`IX_ScheduledTasks_TypeName` index did this for 17 days on the NFS claim.

The lidarr-extended image has Python's sqlite3 module:

```sh
kubectl exec -n media deploy/lidarr -c lidarr -- python3 -c "
import sqlite3
c = sqlite3.connect('file:/config/lidarr.db?mode=ro', uri=True, timeout=60)
print(c.execute('PRAGMA integrity_check(50)').fetchall())"
```

Before any repair, take an online copy with `sqlite3.Connection.backup()`
to a new file under `/config`. An index-only fault is fixed with
`REINDEX <index>`; re-run the integrity check, then delete the pod so
TaskManager reloads its tasks. Damage to table data means restoring a zip
from `/config/Backups/scheduled` instead.
