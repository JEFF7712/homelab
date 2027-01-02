# Song timelines

See the [music-to-light project plan](../architecture/music-to-light.md) for milestones and experiments.

`services/song-timeline` analyses music library files with All-In-One
(`allin1`) on a GPU worker Job (in practice homelab-05's T600) and serves a timeline per song: beats,
downbeats, labelled sections (intro, verse, chorus, bridge, inst, outro,
break), drops with the bar that builds into them, an onset envelope, and
(schema 2) each demucs stem's loudness. Shared Music Mode's director
schedules cues from it (build-up and drop, chorus vs verse looks, bulbs on
downbeats, the Good Vibes sign on drops) and syncs by matching the envelope
against LedFx's live feed. Songs without a timeline keep the reactive
sections (`docs/runbooks/shared-music-mode.md`).

## Timeline schema 2

| Field | Meaning |
| --- | --- |
| `stems` | `{"fps": 10, "drums", "bass", "vocals", "other"}`: RMS per 100 ms as base64 bytes, all on one scale (the loudest stem's 99th percentile is 255), so stems compare |
| `tempo_doubled` | All-In-One counted half-time: below 100 BPM, when the drum stem hits between beats at least 0.6× as hard as on them, the half-beats are added and `bpm` doubled (`timeline.undouble`). Downbeats stay; drops are still found on All-In-One's own grid |

Files are named `<hash>.v<schema>.json`, so a schema bump makes every song
count as not done: requests get 202 and the nightly batch analyses the
library again, replacing each old file as it goes.

## Service

| Item | Value |
| --- | --- |
| Source | `services/song-timeline/` (`timeline.py` and `jobs.py` pure; `analyzer.py` allin1; `server.py` HTTP) |
| Image | `registry.rupan.dev/apps/song-timeline`, published by `song-timeline-publish` |
| Workload | `gitops/media/song-timeline.yaml` |
| Address | `http://song-timeline.media.svc.cluster.local:8890` |
| Storage | `song-timeline-data` (NFS, 2 GiB): one JSON timeline per song, plus `queue.json` and `failures.json` |
| Library | `media-library`, read-only at `/media`; paths are relative to `/media/music` (Navidrome's music folder) |

API: `GET /timeline?path=<library path>` returns 200 with the timeline,
202 when it was queued first in line, 404 when the file is not in the
library and 400 for a path outside it. `POST /queue {"paths": [...]}`
queues songs for the batch window. `GET /status` reports queue and store
counts. `GET /events?path=` answers the same way with the song's event
streams (below).

## Event streams

Beside each timeline the worker writes `<hash>.events.v3.json`
(`eventstreams.py`, the audio parts in `analyzer.event_streams`, the
separations in `separate.py`) for Music Studio's effect language
(`gitops/websites/music-studio/fx-*.js`). Version 2 (2026-12-14) added the
instrument streams and version 3 the drum split and the rich tier; each
version re-runs every song as a backfill, and the older file is removed
when its replacement lands:

    {"version": 3, "duration": s,
     "separation": {"six": "htdemucs_6s" | "bs_roformer_sw",
                    "drums": "mdx23c_drumsep"},
     "events": {name: [[seconds, strength 0-1], ...]},
     "signals": {"fps": 100, name: "<base64 uint8>"}}

| Events | From |
| --- | --- |
| kick, snare, hat, tom, ride, crash | onsets of MDX23C DrumSep's pieces of the drums stem, where each piece is within 25 dB of the drums |
| bass, vocal, other | onsets of those four-stem demucs stems (other is everything but drums, bass and vocals) |
| guitar, piano, remainder | onsets of a second, six-stem separation (htdemucs_6s; BS-RoFormer SW for the rich tier); remainder is its other (strings, synths, pads) |
| bass_note, guitar_note, piano_note, other_note | note starts transcribed by basic-pitch; a chord is one event at its loudest note's amplitude |
| hit | full-mix onsets at least half the song's strong ones |
| phrase, phrase_end | where singing starts and stops; strength is the phrase's loudness |
| bar, section | downbeats (1.0 where a section starts) and section starts (0.6 when the label was heard before) |
| drop, build | drops of strength 0.2 or more and the bar that builds into them |
| stop, surge | a beat far quieter than the beats before it; a jump of 5 dB over four bars |

Signals at 100 frames a second: `vocals`, `bass`, `drums`, `other`,
`guitar`, `piano`, `remainder` share one loudness scale (0 is 60 dB below
the loudest four-stem stem's 99th percentile, 255 that level);
`drums.kick`, `drums.snare`, `drums.tom`, `drums.hat`, `drums.ride` and
`drums.crash` are DrumSep's pieces on the same scale; `drums.low`,
`drums.mid`, `drums.high` (band flux of the drums stem) and `other.bright`
are each scaled
to their own 99th percentile; `vocals.pitch`, `bass.pitch`, `guitar.pitch`,
`piano.pitch` and `other.pitch` map MIDI 24-96 to 1-255 and are 0 when
nothing sounds (bass follows its lowest note, the others their highest).

Six-stem onsets, notes and phrases count only where the stem is audible: no
more than 25 dB under the mix and above -50 dBFS. A guitar stem in a song
without guitar is separation bleed, loud only against itself. A stem audible
for under 2% of the song is not transcribed. On the T600 the six-stem
separation takes about 0.1x the song's length, DrumSep (at half its default
overlap) 0.25x, and transcription about 10 s of CPU per stem, so a backfill
takes about 2.5 minutes a song.

The rich tier swaps htdemucs_6s for BS-RoFormer SW: far less bleed (in
Flashing Lights, guitar and piano fall from -30 dB bleed to silence) at
about 1.2x the song's length. It runs only for songs asked for rich:
`GET /events?path=...&rich=1` (202 until rich events exist) or
`POST /queue {"paths": [...], "rich": true}`, for songs a director is
working on. The nightly playlist run asks for the songs of the playlists
named in `music_director`'s `rich_playlists`
(`home-assistant/core/configuration.yaml`; exact names, a missing one is
logged). `rich.json` lists them and `rich_done.json` those whose events
are rich. fp16 autocast made RoFormer three times slower on the T600 and
DrumSep non-finite, so both run in fp32. BS-RoFormer SW's weights carry no
clear licence (third parties cite CC BY-NC-SA 4.0): private use only, and
their original host is gone, so fetch_weights.py pins the copy in
python-audio-separator's model release by SHA-256. Times are seconds, sorted, merged within
30 ms; there is no text. A file is about 350 KB.

Every events file also carries its drum grooves (`groove.py`, the rules
`scripts/musicir` uses): `kick_groove`, `snare_groove`, `hat_groove`,
`ride_groove` (hits that fit each part's recurring sixteenth-note pattern
per section, snapped to the grid), `kick_missing`, `snare_missing` (a
regular slot skipped), `fill` (three or more off-groove snare or tom hits
within a beat) and `drum_break` (a beat the groove expects with no drums).
They come from the stored events and the timeline alone, so the store adds
them when it saves events and, for files written under an older
`GROOVE_VERSION`, on their first read (about 0.3 s, then written back): a
rule change needs no GPU pass. Known false fills: a drop's synth stab
leaking into the snare stem in its first second (We Found Love).

A song is done with both files. A new song gets both from one demucs pass.
A song that has a timeline but no events (everything analysed before
2026-12-14) is a backfill: the worker runs demucs alone and keys the events
to the stored timeline, which `/claim` hands it. The nightly playlist run
queues those in a separate backfill queue (`backfill.json`) that runs
after songs with no timeline, about 2.5 minutes each, so the playlists'
roughly 5,000 songs take about four weeks of the batch window. Songs asked for on
demand still go first. `/status` reports `queued_backfill` and
`events_done`. The events version is separate from the timeline schema, so
a new event format backfills without re-running All-In-One. On the 13-song
research corpus the old band rule put snares on the backbeat in seven
songs; DrumSep's snare is a clean backbeat in Flashing Lights (beat
strengths 0.13, 0.99, 0.27, 1.0). The band rule (`drum_hits`) remains for
the drums.low/mid/high signals.

### Server and GPU worker Job

The `song-timeline` Deployment (`SONG_TIMELINE_ROLE=server`) holds no GPU.
It serves the API, owns the store, `queue.json` and `failures.json` as their
only writer, and starts a `song-timeline-worker-*` Job (template in the
`song-timeline-worker` ConfigMap) whenever there is work and no unfinished
or failed worker Job exists. The Job asks for `nvidia.com/gpu: 1` on
homelab-05 only: a song peaks at 3.5 to 5.2 GiB, and on homelab-04, whose
Kubernetes share is 5.5 GiB, that got the worker evicted. It runs the server's own image (the server stamps it in, so a
publish moves both), claims songs over `POST /claim`, analyses each in a
fresh child process, posts the timeline or failure to `POST /result` and
exits after ten idle minutes, which keeps it warm for a listening session's
next-song lookahead. Both endpoints require a token the server generates per
process and passes only to its Job; anything else gets 403. A claim whose
worker never reports back counts as a failure after fifteen minutes. A
failed Job blocks a new one until its ten-minute TTL removes it, so a worker
that cannot start is retried every ten minutes. The server's service account
may only create, get and list Jobs and get pods in `media`.

`SONG_TIMELINE_ROLE=all` (the image default) is the previous single pod with
a worker thread; it still works for a rollback by putting `runtimeClassName`,
the GPU request and the role back on the Deployment.

On-demand songs (asked for while they play or are next) run at any hour.
Batch songs run only inside `BATCH_HOURS` (default `2-10`, local time), after
the 00:00-02:00 backup window that stalls NFS
(the NAS restic backups saturate its disk then). One song at a time; a song that fails twice
leaves the batch until it is asked for on demand. The container is capped at
2 CPUs and 6 GiB because LedFx and the soundbar share homelab-05.

## Image build

The build needs network (`build_network` in `scripts/ci/service_release.py`)
because CUDA wheels and weights come from outside PyPI. Everything is still
pinned:

- `requirements.txt` is `uv pip compile --generate-hashes` output (command
  in `requirements.in`): torch 2.6.0+cu126 from PyTorch's index and NATTEN
  0.17.5 from its GitHub release (`whl.natten.org` stopped belonging to the
  project by 2026-12-27; never use it again). allin1
  1.1.0 imports `natten1dqkrpb`/`natten1dav` (and the 2D pair), which NATTEN
  renamed to `na1d_qk`/`na1d_av`; `natten_compat.py` restores the old names
  as the same wrappers NATTEN 0.15-0.16 shipped, and `analyzer.py` imports it
  before allin1. NATTEN 0.17 also asks for the GPU's compute capability at
  import, so the analyzer cannot load without a GPU; the worker then dies
  and `/healthz` turns 503 so the pod restarts. The builder stage downloads
  every file with `--require-hashes`.
- `antlr4-python3-runtime` (sdist only) and madmom are built without build
  isolation, using only the hashed tools in `requirements-build.txt`. madmom
  (allin1's spectrogram and downbeat decoding) has no wheel for current
  Python, so it is built from pinned commits of `CPJKU/madmom` and its
  `madmom_models` submodule; git checks both commit hashes.
- `fetch_weights.py` downloads the eight `harmonix` folds from a fixed
  Hugging Face revision and demucs' `htdemucs` and `htdemucs_6s` and checks
  each SHA-256. basic-pitch's ONNX model ships in its wheel; it declares
  TensorFlow, which `overrides.txt` drops from the lock, so the Dockerfile
  installs it without dependencies and checks at build time that it and
  `htdemucs_6s` load offline. The
  pod runs with `HF_HUB_OFFLINE=1` and loads only these files.

The release runs `test_timeline.py` and `test_jobs.py` inside the image with
no network before pushing. Run them locally with
`python -m unittest discover -s services/song-timeline`.

## First publication

The `song-timeline-image` route is held (`"auto": false`) until the
publisher exists.

1. Deploy the access policy that reserves `apps/song-timeline` for
   `publisher-song-timeline` (`RESERVED_FIRST_PARTY`):
   `just ship --resume <merge-sha> --deploy deploy-registry-platform`.
2. Provision the builder-held publisher:
   `just ship --resume <main-sha> --deploy registry-provision-publishers`.
   It installs the `publisher-song-timeline` credential on homelab-04 for
   the release worker; no Woodpecker secret or operator step is involved
   ([local registry](local-registry.md)).
3. Publish: `just ship --resume <main-sha> --deploy song-timeline-publish`.
   The first promotion patch renders `gitops/media/song-timeline.yaml` from
   the template, lists it in `gitops/media/kustomization.yaml` and inserts the
   `first-party-apps-song-timeline` lock record; ship merges it as its own PR
   and Flux starts the pod. Later publishes only move the digest.
4. Set the route to `"auto": true` once a publish has succeeded.

## Checks

```sh
curl -s http://song-timeline.media.svc.cluster.local:8890/status
kubectl -n media logs deploy/song-timeline | grep -E 'Analysed|failed'
```

`Analysed <path> in N s` is logged per song. A T600 takes roughly 30-60 s
per song (demucs separation is most of it), so the first pass over the
library takes several nights.

## Updating dependencies

`requirements.txt` and `requirements-build.txt` change only as a whole: torch
2.6.0+cu126 pins its CUDA libraries exactly and omegaconf pins
antlr4-python3-runtime 4.9.x. Renovate ignores both files (`renovate.json`
`ignorePaths`): its one-package bumps in 2026-12 (cuSOLVER, cuSPARSE,
cuRAND, antlr4 4.13) broke the build. To update, edit `requirements.in` and
rerun the `uv pip compile` command at its top.

## Failures

- Push fails with `net/http: timeout awaiting response headers` on a
  `blobs/uploads/...?digest=` PUT: zot hashes (and dedupes) each blob before
  it answers the final upload request, and on the NAS's single-HDD pool a
  multi-GiB layer takes longer than Docker waits. Keep every image layer at
  about 1 GiB or less; the Dockerfile installs the CUDA wheels, triton and
  torch in separate layers for this (one 5 GiB layer failed in pipeline
  23041). The error is in `release.log` on homelab-04, readable only by root.
- Every song failing within seconds with `torch.OutOfMemoryError: CUDA out of
  memory` in demucs: GPU memory held by a long-lived process. Each analysis
  runs in a fresh child process (`server._in_child`) for this; the first
  night (2026-11-30) ran ~130 songs in one process and then failed the rest.
  `nvidia-smi` in the pod should show almost nothing in use between songs.
  Songs that failed are queued again by the next nightly playlist run.
- Worker Job pod `Pending` with `nvidia.com/gpu`: homelab-05's GPU is held or
  the node lacks the Job's 1536 MiB memory request (1.6 to 1.9 GiB is
  unreserved there when no other GPU job runs), or the device plugin is not running
  (`gitops/platform/nvidia-device-plugin/`). The Job starts on its own once
  a GPU frees up; `kubectl -n media get jobs -l app=song-timeline-worker`.
- `Could not start a worker Job` in the server log: the API call failed (RBAC
  in `gitops/media/song-timeline.yaml`, or the template). Songs stay queued.
- `missing baked checkpoint`: the image was built without the weights;
  rebuild.
- `Analysis failed for <path>`: see the traceback; the song is retried once
  in a later batch, then only on demand.
