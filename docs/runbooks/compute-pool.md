# Compute pool

The planned successor to the [GPU hub](gpu-hub.md), developed in
`JEFF7712/poolhouse`. It runs beside the hub and lends
homelab-05's T600, which the hub no longer lists. It has no public address. The
staged plan is `docs/migrate-from-gpu-hub.md` in that repository.

| Part | Where |
| --- | --- |
| Coordinator, one replica | `coordinator` in `compute-pool`; owns the database and files |
| Controller, one replica | `controller`; creates one pod per attempt on the nodes in `cluster.json` |
| Code | `gitops/compute-pool/pool.pyz`, a Python archive holding its own source |
| State | SQLite and files on homelab-05, `/persist/compute-pool` |
| Backup | CronJob `backup`, hourly, to the NFS claim `backups` |

## Update the code

[`poolhouse-deploy`](poolhouse.md) does this by itself for the `main` branch. By hand:

In the pool repository run `deploy/build.sh TARGET` with the path of
`gitops/compute-pool/pool.pyz`. The same source always gives the same bytes.
Then set the annotation `compute-pool/code` in `coordinator.yaml` and
`controller.yaml` to the first 12 digits of its SHA-256, which restarts both.

A release can raise the database schema, and an older release then refuses to
start. The hourly backup would then replace the last copy the older release can
read, so first run a backup job whose command ends in a folder of its own, such
as `/archive/before-schema-3`. To go back, restore that folder with the old code.

## Dashboard and metrics

The coordinator serves the dashboard at `/`. Run
`kubectl -n compute-pool port-forward deploy/coordinator 18080:8080`, open
<http://127.0.0.1:18080> and sign in with a member key.

Prometheus scrapes port 9090, which has no key and names only machines. The
alerts are in `gitops/compute-pool/monitoring.yaml`.

## First key

`init` works once, on an empty pool, and prints an administrator key:

```sh
HOMELAB_AUTHORIZED=1 kubectl -n compute-pool exec deploy/coordinator -- \
  python3 /app/pool.pyz init --data /data NAME
```

## Lent nodes

A node lends to the hub or to the pool, never to both. Other workloads still
share its card through the cluster scheduler, as before.

To lend one, remove it from `CLUSTER_MACHINES` in `gitops/gpu-hub/workload.yaml`,
add it to `cluster.json`, raise the `gpus` quota, and add its identity to
`gitops/secrets/compute-pool-identities.sops.yaml`. To return it, undo those
changes: its running jobs stop and wait for another machine.

Hub jobs that name homelab-05 (`--machine homelab-05`, the two-card example in
[GPU training](gpu-training.md)) wait until it returns.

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
