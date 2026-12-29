# GPU hub

`https://gpu.rupan.dev` is one Job queue over the lab's GPU nodes, Sam's PC and
the PCs of friends who lend theirs. People use a personal key, never a cluster
login. Instructions for their agents: `https://gpu.rupan.dev/agents.md`
(`gitops/gpu-hub/app/agents.md`).

| Part | Where |
| --- | --- |
| Server, one replica | `gpu-hub` in `gpu-hub`; `app/hub.py` |
| Who runs next | `app/scheduler.py`, pure and tested |
| Lab nodes and Sam's PC | `app/cluster.py` creates one pod per attempt; `CLUSTER_MACHINES` in `workload.yaml` lists nodes and owners |
| Friends' tool and helper | `app/gpu_pool_cli.py`, served at `/gpu-pool` |
| State | SQLite and files on homelab-05, `/persist/gpu-hub`; not backed up |

## People

The first admin, or a lost admin key:

```sh
kubectl -n gpu-hub exec deploy/gpu-hub -- python /app/hub.py invite rupan --admin
```

It prints a link that works once, for a week. After that, invite people on the
website. Inviting a name again and using the link replaces all of that person's
keys. **Remove** revokes their keys and machines at once and cancels their Jobs.
Each person makes further keys for agents and other computers on the website.
Those submit Jobs but cannot manage people or keys, whatever the person may do.

Settings per person, through the API with an admin key:

```sh
curl -X PATCH -H "Authorization: Bearer $KEY" https://gpu.rupan.dev/api/people/NAME \
  -d '{"weight": 2, "guaranteed": 2, "can_high": false}'
```

- `weight`: 2 means GPU time counts half against that person.
- `guaranteed`: Jobs at a time on others' machines that nobody of equal priority
  can interrupt. More run on idle cards only and give way.
- `can_high`: may use `--priority high`.

## Dashboard

Overview refreshes every five seconds. Free VRAM sums the free cards, though
each job must fit one card. The two leaderboards use raw GB-hours for running
attempts and attempts that ended in the last seven days, including interrupted
work. Each attempt counts in full. Usage includes work on your own machines.
Lending only counts work for someone else. Machine owners can earn credit
before they sign in. Only authenticated members can see the rankings.

## Fairness

Balance is GB-hours (card size times hours) used on others' machines divided by
weight, less GB-hours the person's machines worked for others, with a one-week
half-life. It decides who goes first among equal priorities. A person's own
machine costs nothing and puts their Jobs first.

Work outside the hub (`just gpu-run`, `gpu_pool.py`, reels, the LLM server) does
not count. It shares the lab's cards through the `gpu-*` priority classes: the hub
sees it, never displaces work of equal or higher class, and queues a Job again
when such work evicts it.

## Machines of friends

`gpu-pool lend` installs a systemd service that polls the hub, so the PC needs no
open port and gets no access to the lab. The helper, not the hub, decides the
sandbox: registries, memory, CPU, a user that exists nowhere else, no
capabilities, a read-only root and a network that allows public HTTPS and two
resolvers. `flake/tests/gpu-pool-helper.nix` tests that with a real Docker.

What remains: a container is not a perfect wall, least of all around a GPU
driver, and the owner of a PC can read the Jobs on it. Invite people you would
trust with both.

The helper does not update itself. After a change to `gpu_pool_cli.py`, lenders
download it again and rerun `gpu-pool lend`.

## Checks

```sh
curl -s https://gpu.rupan.dev/health
kubectl -n gpu-hub logs deploy/gpu-hub --tail=50
kubectl -n gpu-hub get pods -l hub-job
```

A Job that stays queued: `gpu-pool status` shows whether a card that fits is
free. On a friend's PC, `journalctl -u gpu-pool-helper`.
