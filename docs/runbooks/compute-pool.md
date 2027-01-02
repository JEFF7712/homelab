# Compute pool

The planned successor to the [GPU hub](gpu-hub.md), developed in
`JEFF7712/cooperative-compute-pool`. It runs beside the hub and lends no node
and no GPU yet. It has no public address. The staged plan is
`docs/migrate-from-gpu-hub.md` in that repository.

| Part | Where |
| --- | --- |
| Coordinator, one replica | `coordinator` in `compute-pool`; owns the database and files |
| Controller, one replica | `controller`; creates one pod per attempt on the nodes in `cluster.json` |
| Code | `gitops/compute-pool/pool.pyz`, a Python archive holding its own source |
| State | SQLite and files on homelab-05, `/persist/compute-pool` |
| Backup | CronJob `backup`, hourly, to the NFS claim `backups` |

## Update the code

In the pool repository run `deploy/build.sh TARGET` with the path of
`gitops/compute-pool/pool.pyz`. The same source always gives the same bytes.
Then set the annotation `compute-pool/code` in `coordinator.yaml` and
`controller.yaml` to the first 12 digits of its SHA-256, which restarts both.

## First key

`init` works once, on an empty pool, and prints an administrator key:

```sh
HOMELAB_AUTHORIZED=1 kubectl -n compute-pool exec deploy/coordinator -- \
  python3 /app/pool.pyz init --data /data NAME
```

## Checks

```sh
kubectl -n compute-pool get pods
kubectl get --raw /api/v1/namespaces/compute-pool/services/coordinator:8080/proxy/healthz
HOMELAB_AUTHORIZED=1 kubectl -n compute-pool create job --from=cronjob/backup backup-manual
kubectl -n compute-pool logs job/backup-manual
```

The network policy admits only the pool's own pods, so the second command can
time out. `kubectl -n compute-pool port-forward deploy/coordinator 18080:8080`
works instead.

## Restore

The backup folder mirrors the latest state and keeps no history of its own.

1. Suspend the Flux Kustomization `compute-pool` and scale both Deployments to 0.
2. Move the contents of `/persist/compute-pool` aside.
3. Run `python3 /app/pool.pyz restore --data /data /archive/pool` in a pod that
   mounts the claims `data` and `backups`. It checks every file's digest.
4. Scale back to 1 and resume Flux. Jobs that were running start again from
   their last checkpoint.

## Remove

The namespace, volumes and claims are excluded from Flux pruning. Remove the
Flux binding first, then delete the namespace. The volume's data stays on
homelab-05 until deleted there.
