# Sam's PC as a GPU node

Sam's gaming PC (Pop!_OS 24.04, RTX 4070 12 GB, i7-13700K, 32 GB) is `sam-pc`, a
k3s worker that runs GPU Jobs only. It belongs to Sam: ask before rebooting or
installing anything, and Sam's own use comes first.

Joined 2026-12-28 on Wi-Fi. A CUDA Job, `/work` and the pause switch were tested
that day. The ethernet cable is faulty (the link drops every few seconds).

## Access

```sh
ssh -o UserKnownHostsFile=~/.ssh/known_hosts_sams_pc homelab@10.0.20.210
```

That account has passwordless sudo. The wired card is reserved at 10.0.20.135 and
Wi-Fi at 10.0.20.210. Host key: `SHA256:1aKuwC3rNFMs8/st8s9UbZ5XfO45JLAKXY9pHqG1iig`.

## Trust

Sam administers the machine, so treat whatever reaches it as readable by Sam.

- It joins with a bootstrap token, which can only add workers. Never copy
  `k3s-token` there: that is the server token.
- It gets no registry login. `registries.yaml` maps the lab's mirror paths to the
  public registries, so first-party `apps/**` images cannot run there.
- It may not mount `/tank/cluster`. That export trusts a node's root user with
  every application's data. `/tank/gpu-pool` is the pool's own dataset, with a
  100 GB quota and root squashing (`flake/modules/nas-data.nix`), and the only
  export the PC can mount.
- As a node it does reach the pod network, and network policies do not bind its
  root user.

## Install

The PC needs a working `nvidia-smi`. Create a join token on a trusted machine,
put `join-token`, `pause-token` and `cluster-ca.crt` beside the scripts in a
root-only directory on the PC, and run `install.sh`. Delete the directory after.

The join token is a `bootstrap.kubernetes.io/token` Secret in `kube-system` with
`usage-bootstrap-authentication` and `auth-extra-groups:
system:bootstrappers:k3s:default-node-token`. Leave out `expiration`, because the
agent presents it again at each start. Deleting that Secret (label
`homelab/node=sam-pc`) revokes it.

Everything the pool stores lives in one 100 GB file on Sam's `Storage` drive.
Kubelet reservations leave Jobs about 12 GB of memory and 12 CPU threads.
`uninstall.sh` removes it all; then `kubectl delete node sam-pc`.

k3s picks its address at start. After a move between Wi-Fi and ethernet, run
`sudo systemctl restart homelab-gpu-node`.

## Pause switch

```sh
gpu-pool pause     # stop Jobs within 30 seconds, take no new ones
gpu-pool resume
gpu-pool status
```

It also pauses while a Steam game runs and for five minutes after. Games started
outside Steam need `gpu-pool pause`. A pause taints the node
(`homelab.rupan.dev/paused`), so a stopped Job goes
[back in the queue](gpu-jobs.md#interrupted-jobs) and can continue on another
card. If the cluster is unreachable the PC stops the container itself, and that
Job fails. `python3 scripts/gpu_pool.py status` shows the node as `paused`.

## When it is off

Alerts for `sam-pc` go nowhere, and fleet deployments, `just status cluster` and
the lab shutdown ignore it. Prometheus does not scrape it.
