# AnkiBase

Self-hosted [AnkiBase](https://github.com/Macro002/AnkiBase) at
`https://anki.rupan.dev`, owned by `gitops/ankibase/` (Flux Kustomization
`ankibase`). It runs a real Anki collection in the browser, plays Quizlet sets
and can generate AI stories from vocabulary. One container holds the FastAPI
web app, Anki's engine (`anki-cli`) and the optional Anki sync server. A second
container, `learn`, is the [learning MCP server](learning.md).

## Architecture

- **App:** Deployment `ankibase/ankibase`, one replica with the `Recreate`
  strategy, image `registry.rupan.dev/upstream/ghcr.io/macro002/ankibase`
  (declared in `gitops/ankibase/registry-sources.yaml`). It runs as UID 1000
  on a read-only root filesystem, listening on port 8000, and `Service
  ankibase:80` fronts it. The image bakes Firefox and the invisible-playwright
  engine into `/home/ankibase/.cache/invisible-playwright`; the deployment
  keeps that as the read-only engine store and puts the runtime cache under
  `/tmp` (an `emptyDir`). Anki's engine and sync server run as child processes
  inside the pod.
- **Data:** `/persist/ankibase` on homelab-01's local NVMe, exposed as local PV
  `ankibase-data-01` and PVC `data`. It holds `ankibase.db`, `app/` (per-profile
  stories, encrypted AI keys, credentials and generated secrets) and `anki/`
  (collections, media, engine API key and `.sync/`). SQLite WAL needs shared
  memory that NFS does not provide, so do not move it to NFS. Never run a
  second replica and never delete the claim; it is the only copy of every
  profile.
- **Access:** Cloudflare Access app `Bypass - AnkiBase`
  (`tofu/cloudflare-access/inventory.nix`) lets the Anki clients, mobile apps
  and sync server reach the host; AnkiBase's own login gates the web app. The
  host is country-restricted in `tofu/cloudflare/personal-apps.nix`. The
  NetworkPolicy admits only the `cloudflare` namespace on port 8000 (tunnel
  and LAN gateway) and allows DNS, the shared model server and public HTTP(S)
  egress for AnkiWeb, Quizlet, dictionaries and update checks. The namespace
  carries `llm-client: "true"`.
- **AI:** `CUSTOM_AI_BASE_URL` points at the shared in-cluster model server
  (`http://llm.inference.svc.cluster.local:8080/v1`, `qwen3-vl-4b`), so no paid
  provider is configured. This is optional: studying and Quizlet work without
  it, and users can add their own provider keys under Settings → AI.
- **Updates:** `ANKIBASE_DOCKER=1` is set in the image, so the in-app Update
  button only reports that the image must be pulled. Update by moving
  `gitops/ankibase/registry-sources.yaml`, the lock record and the digest in
  `gitops/ankibase/app.yaml` together, prefetching the new digest first with
  `just registry-prefetch` and including its `Registry-Prefetched:` line in
  the commit message. Rollouts are `Recreate`.

## First-run account

The first admin (`rupan`) and first profile (`Default`) were created through
the setup API using the initial password in the SOPS-encrypted Secret
`ankibase-bootstrap` (`gitops/secrets/ankibase.sops.yaml`). Read that password
on a trusted terminal and change it in the app after signing in:

```sh
kubectl -n ankibase get secret ankibase-bootstrap -o jsonpath='{.data.BOOTSTRAP_PASSWORD}' | base64 -d
```

If a fresh volume reports setup is not complete, open `https://anki.rupan.dev`
and use the same bootstrap username and password; the wizard creates the first
profile and walks through an optional AnkiWeb login and AI key. Check setup
state without credentials:

```sh
curl -fsS https://anki.rupan.dev/api/setup/status
# {"needs_setup":false,"has_admin":true,"has_container":true}
```

## Sync server

Admins can turn on Anki's own sync server under Settings → Sync → Sync server
on this AnkiBase. It is proxied at `https://anki.rupan.dev/syncserver/` using
the same HTTPS front, so Anki Desktop, AnkiDroid, AnkiMobile and the AnkiBase
apps can point their self-hosted sync server at that URL. Accounts are stored
under `/data/anki/.sync/`; collections are in `/data/anki/<profile>/`. Until
the sync server is enabled in Settings, `/syncserver/` answers 502 from the
app proxy; that is expected.

## Backups and recovery

`ankibase-backup` runs nightly at 01:45 America/Chicago on homelab-01. It
snapshots every SQLite database in `/data` with SQLite's online backup and
checks `PRAGMA integrity_check` (with Anki's `unicase` collation). The sync
server holds `.sync/data/<user>/media.db` in exclusive locking mode while it
runs, so a database still locked after 30 s is copied with its WAL and the
copy is checked instead. It copies the remaining files (media, JSON
settings, import files) while skipping SQLite journal sidecars and Anki's own
hourly `backups/`, and publishes `ankibase-<stamp>.tar.gz` to `ankibase/` in
the shared `backups/db-dumps` NFS directory. The existing 03:00 UTC
`dumps-to-r2` job copies that directory off-site. Seven days of successful
archives are retained; a failed backup does not prune earlier archives.

```sh
HOMELAB_AUTHORIZED=1 kubectl -n ankibase create job --from=cronjob/ankibase-backup ankibase-backup-manual
kubectl -n ankibase logs job/ankibase-backup-manual
```

To restore, scale the Deployment to zero, replace the contents of
`/persist/ankibase` on homelab-01 with the extracted `data/` tree from the
chosen archive (owner `1000:1000`), remove any stale `-wal`, `-shm` and
`-journal` sidecars, and scale back to one replica. Keep `.secrets`,
`.env` and the AnkiWeb credentials in the restored tree: losing them makes
stored AI keys and AnkiWeb logins unreadable even though the collections
themselves are intact. Reconstructing the current state from the app requires
the archived database and media together. Validate the backup logic offline
with `python -m unittest tests.test_personal_apps_backup`.

## Checks

```sh
kubectl -n flux-system get kustomization ankibase
kubectl -n ankibase get deploy,pod,pvc,cronjob
curl -fsS https://anki.rupan.dev/api/setup/status
```

Anonymous requests reach the AnkiBase login page because of the Access bypass;
the web app's own session cookie and rate limits gate the profiles. Check logs
with `kubectl -n ankibase logs deploy/ankibase`.
