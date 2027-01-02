# Nightly beets tagging

The `media/beets-nightly` CronJob runs at 05:30 America/Chicago, after the
03:00-05:00 fleet-reboot window that restarts nas-01. Its owning sources are
`gitops/media/music.yaml` and the `beets-config` ConfigMap, which
`gitops/media/kustomization.yaml` generates from `gitops/media/beets/config.yaml`
and `gitops/media/beets/nightly.py`. Flux deploys both through the media
Kustomization.

The importer tags strong MusicBrainz matches in place and fetches artwork as
`cover.jpg` beside each album. It does not move or copy music, embed artwork or
scrub tags: whole-file rewrites stay pinned by the 7 daily `tank/media`
snapshots, and the first full pass on 2026-11-14 drove the shared `tank` pool
to 99%.

## Free-space guard

`nightly.py` does not start the importer when `/data` has less than 800 GB
free, and interrupts it with SIGINT if free space drops below that floor
mid-run or if a node drain sends SIGTERM. Completed albums are already saved in
the state file, so the next night resumes. These cases log `"status":
"paused_low_space"` or `"paused_node_drain"` and exit 0.
Rewritten blocks return to the pool as snapshots expire after 7 days. Quiet mode skips uncertain matches,
and `incremental_skip_later: false` records them, so a normal night examines
only new album directories. Retrying all ~4,150 skipped albums every night took
9-15 hours of MusicBrainz lookups for about one new match a night (December
2026). On the 1st of each month (`RETRY_DAY` in `nightly.py`) the job instead
retries the skipped albums: it builds `/data/.beets/retry-skipped.log` from
`import.log`, leaving out albums already in the library or no longer on disk,
and runs `beet import --noincremental --from-logfile` on it. A pass takes
more than 12 hours. `/data/.beets/retry-pending.json` holds the `import.log`
byte offset where the pass began; until the pass completes, later nights
keep retrying and leave out albums already skipped again since that offset.
A node drain restarts the pod elsewhere (the Job's `podFailurePolicy`
ignores `DisruptionTarget`). New albums wait until the pass finishes. The
summary's `mode` field reads `new_albums` or `retry_skipped`.
The `musicbrainz` plugin must be explicitly enabled with beets 2.13.

`lastgenre` adds up to three whitelisted Last.fm genres to each imported album
that has no genre (`force: false` keeps existing genre tags). Navidrome reads
them from the files, and shared music mode's library lookup uses them to pick
effects and colours (see [shared-music-mode.md](shared-music-mode.md)).

The database, resume/incremental state, append-only import decision log, and
latest completed run summary live on the media-library PVC:

- `/data/.beets/library.db`
- `/data/.beets/state.pickle`
- `/data/.beets/import.log`
- `/data/.beets/last-run.json`

Keep `/config` read-only. State belongs on the writable PVC, and disposable
home/cache files belong in `/tmp`. `concurrencyPolicy: Forbid` serializes
scheduled runs. Jobs have a 20-hour deadline and no automatic retries; the next
night resumes saved progress. Initial population can span several nights.

## Verify

```sh
kubectl -n media get cronjob beets-nightly
kubectl -n media get jobs --sort-by=.metadata.creationTimestamp
kubectl -n media logs job/<job-name> --tail=80
kubectl -n media exec deploy/lidarr -c lidarr -- cat /data/.beets/last-run.json
```

Each run logs `beets_start` and a `beets_summary` with before, after and added
track/album counts. A nonzero importer exit fails the Job, retaining partial
progress. A successful importer that leaves the entire database empty also
fails. Zero additions to an already populated database can be a healthy
incremental run. An interrupted run may leave the previous summary on disk;
check its `finished_at` and the Job status together.

For a bounded acceptance run, create a Job from the reconciled CronJob using
`kubectl create job --from=cronjob/beets-nightly <unique-name> --dry-run=client
-o json`, then set its container command to `python3 /config/nightly.py
/data/music/<artist>/<album>`. Review the generated Job before creating it.
`nightly.py` holds `/data/.beets/nightly.lock`, so a run started during another
one logs `beets_already_running` and exits. Do not overlap a direct `beet import`
with it. Run the same bounded Job
again with a new name: it should add zero tracks and preserve its saved state.
Direct mutations require `HOMELAB_AUTHORIZED=1`.

For matching diagnostics, use the pinned image with a temporary database and
state file, only the `musicbrainz` plugin, a read-only media mount, and
`beet -vv -c <temporary-config> import --quiet --nowrite --nocopy <album>`.
This tests lookup without changing music or production importer state.

## Recovery

Revert the owning manifest change and ship the revert to restore the prior
CronJob/config. Do not delete the database or state to retry matching. Use
`beet import --from-logfile /data/.beets/import.log` for deliberate review of
skipped albums. Configuration rollback does not undo file tag/artwork changes;
recover those from media backups if necessary.

The failure diagnosed on 2026-11-12 combined an omitted MusicBrainz plugin
(zero matching candidates) with a state file defaulting to read-only
`/config/state.pickle`. Jobs exited successfully after hours of skips while
the database remained empty.

## Navidrome database

`navidrome.db` and Navidrome's caches are on homelab-05 NVMe at
`/persist/navidrome`, the local volume `navidrome-data-05`. They moved from the
NFS claim `navidrome-data` on 2026-12-27 after the database corrupted there.
The artwork store (14 GB of image files) stays on that claim, mounted at
`/data/artwork`. Navidrome runs only on homelab-05.

**Backups.** Navidrome writes a consistent copy of the database to `db-backups/`
on the NFS claim at 01:30 and keeps three. The nightly external backup then
copies that claim, artwork included, to restic from the `backup-nightly`
snapshot. `NavidromeBackupStale` fires when none has completed for two days.
To write one now:

```sh
kubectl -n media exec deploy/navidrome -c navidrome -- /app/navidrome backup create
```

To restore, scale the Deployment to 0, put the backup at
`/persist/navidrome/navidrome.db` on homelab-05 (owner 1000:1000), remove any
`navidrome.db-wal` and `navidrome.db-shm` beside it, and scale back to 1.
Navidrome refuses to start without `navidrome.db`, so a lost disk cannot come
back as an empty library.

The NFS claim also holds the database as it was at the move
(`navidrome.db`) and before 0.66.0 (`navidrome.db.pre-0660-20261227`, with the
damaged table). Both are rollback copies and go stale; never point Navidrome
at them while the NVMe copy is good. 0.66.0 converted every timestamp, so
0.65.0 can only read the `pre-0660` copy.

**Corruption.** `NavidromeDatabaseCorrupt` (Loki rule) fires when Navidrome or
the lookup sidecar logs `database disk image is malformed`. Navidrome serves
normally with one damaged table, but a schema migration that rewrites it fails
and the pod crash-loops. That blocked 0.66.0 on 2026-12-22: `item_artwork` had
held a page of an album-name index since November. Before a release with
migrations, run `PRAGMA integrity_check` on a fresh backup and start the new
image against a copy of it.
