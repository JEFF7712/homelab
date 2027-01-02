# Poolhouse deployment

Poolhouse (`github.com/JEFF7712/poolhouse`) is developed on GitHub, so that
strangers' pull requests are checked there and never run in the homelab. What
reaches its `main` deploys itself: the `poolhouse-deploy` operation
(`scripts/ci/poolhouse_deploy.py`) runs hourly on the `release` schedule.

1. It clones `main` and stops unless the newest `passed` check from GitHub
   Actions on that commit succeeded. GitHub holds no homelab credential.
2. It builds the landing page and the pool's program, and starts the program
   once on an empty data folder. The repository's scripts run as `nobody` with a
   bare environment, away from the operation's tokens.
3. It opens one PR per changed part and merges it on the usual required checks.
   Flux rolls it out. When `main` moves under a PR and its checks fail for that,
   it proposes again from the new `main`, three times at most in one run.

| Part | Files |
| --- | --- |
| <https://poolhouse.rupan.dev> | `files.yaml` and `images.yaml` in `gitops/websites/poolhouse` |
| [Compute pool](compute-pool.md) | `gitops/compute-pool/pool.pyz` and the `compute-pool/code` annotations, never `cluster.json` |

The program is left alone when the deployed one has the same or a newer serial
(the time of its last source commit), or when main's program was deployed before
and then replaced. So a build shipped by hand and a rollback both stay.

A program with another database schema, or one that cannot be read, gets a PR
that waits for a person: take the separate backup first, as described under
[Update the code](compute-pool.md#update-the-code), then merge. Closing a PR
keeps that exact content from being proposed again.

Run it now: `just ship --resume <homelab-main-sha> --deploy poolhouse-deploy`.
To stop it, remove `poolhouse-deploy` from `config/ci/schedules.json`. Roll the
program back by reverting its PR.
