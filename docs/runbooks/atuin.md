# Atuin

Self-hosted [Atuin](https://atuin.sh) shell-history sync at
`https://atuin.rupan.dev`, owned by `gitops/atuin/` (Flux Kustomization
`atuin`). Clients encrypt history with their own key before upload; the server
stores ciphertext only.

## Architecture

- **App:** Deployment `atuin/atuin`, one replica, `Recreate`, image
  `registry.rupan.dev/upstream/ghcr.io/atuinsh/atuin` (declared in
  `gitops/atuin/registry-sources.yaml`). UID 1000, read-only root filesystem,
  port 8888, health at `/healthz`. All settings come from `ATUIN_*`
  environment variables; `/config` is an `emptyDir` because the server writes
  an example `server.toml` there on start.
- **Data:** SQLite at `/data/atuin.db` on the local PV `atuin-data-01`
  (`/persist/atuin` on homelab-01, created by tmpfiles in
  `flake/hosts/homelab-01/default.nix`). The server forces WAL mode, which
  NFS cannot host. Never run a second replica.
- **Access:** Cloudflare Access app `Bypass - Atuin`
  (`tofu/cloudflare-access/inventory.nix`) because the CLI cannot complete an
  Access login; country-restricted in `tofu/cloudflare/personal-apps.nix`.
  `ATUIN_OPEN_REGISTRATION=false`. The NetworkPolicy admits only the
  `cloudflare` namespace on 8888 and denies all egress.
- **Backups:** `atuin-backup` runs nightly at 01:30 America/Chicago on
  homelab-01. It takes an online SQLite backup, checks `PRAGMA
  integrity_check`, and publishes `atuin-<stamp>.db.gz` to `atuin/` in the
  shared `backups/db-dumps` NFS directory, which `dumps-to-r2` copies off-site
  (see [Karakeep and RomM](karakeep-romm.md#backups-and-recovery)). It keeps 14
  days and never prunes when a run fails. Losing the server copy loses no
  history: every client keeps its full local database and re-uploads it.

## Accounts

Registration is closed. Create an account inside the pod; the command works
with registration closed and prompts for the password:

```sh
HOMELAB_AUTHORIZED=1 kubectl -n atuin exec -it deploy/atuin -- \
  atuin-server admin user create <username> --email <email>
```

`admin user set-password <username>` and `admin user delete <username>` are
the other admin commands.

## Client setup

In `~/.config/atuin/config.toml`:

```toml
sync_address = "https://atuin.rupan.dev"
```

Then `atuin login -u <username>` on each machine. The first machine creates
the encryption key (`atuin key` prints it). Enter the same key when logging in
on every other machine, and keep a copy in Vaultwarden: without it the synced
history cannot be decrypted.

## Checks

```sh
curl -fsS https://atuin.rupan.dev/healthz
kubectl -n atuin get pods
HOMELAB_AUTHORIZED=1 kubectl -n atuin create job --from=cronjob/atuin-backup atuin-backup-manual
kubectl -n atuin logs job/atuin-backup-manual
```

## Restore

Scale the Deployment to 0, then on homelab-01 replace `/persist/atuin/atuin.db`
with the decompressed archive (remove any `atuin.db-wal` and `atuin.db-shm`
first), keep owner 1000:1000, and scale back to 1. Validate restore logic
offline with `python -m unittest tests.test_personal_apps_backup`.
