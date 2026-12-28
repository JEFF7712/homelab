# Forgejo organization teams

`JEFF7712` is a Forgejo organization (owned by the `rupan` site administrator)
that holds every repository, `homelab` included. Its teams have access to all
of its repositories, including ones created later, so a new project needs no
permanent collaborator grant for routine team access.

Desired state: `config/forgejo/organization.json`. Reconciler:
`scripts/forgejo_org.py` (`plan` reads only; `apply` creates or corrects the
declared teams, sets their members exactly, then re-plans and fails on any
remaining drift). Teams absent from the config, including Owners, are never
touched.

| Team | Members | Access |
| --- | --- | --- |
| `agents` | `homelab-agent` | write, may create repositories |
| `publishers` | `homelab-publisher` | write (`forgejo_publish_token`) |
| `ci-readers` | `homelab-ci-source` | read (Woodpecker clone identity) |
| `monitors` | `repo-monitor` | read |

Units are code, issues, pull requests and releases. Tokens of these accounts
use repository access "All": team membership, not the token, is the
boundary. Every repository in `JEFF7712` is writable by agents and CI;
branch protection still decides who merges to protected branches. Keep a
repository out of agents' reach by putting it under a different owner.

Per-repository collaborator grants made before the teams (for example on
`homelab` and `nixos-config`) remain and are now redundant for these four
accounts. Other accounts (`homelab-renovate`, `homelab-policy`,
`projectctl-observer`, `nixos-agent`) keep their explicit grants.

## New projects and GitHub mirrors

The `homelab-agent` token cannot create organization repositories (it lacks
`write:organization`), and push mirrors need repository-admin rights that the
team does not grant. Repository admin can also change branch protection.
The agent has no standing admin grant from these operations. Agents declare
the repository and request `forgejo-provision` for repository and mirror
setup. The temporary exception for webhook setup is described below.

1. Add the repository to `repositories` in `config/forgejo/organization.json`:

   ```json
   "canvas-mcp": {
     "private": false,
     "default_branch": "main",
     "github_mirror": "JEFF7712/canvas-mcp"
   }
   ```

   Omit `github_mirror` for a Forgejo-only repository. For a mirrored one,
   also add the project to `config/ci/projects.json` with `github_repo` and
   `"github_mirror": true` so [repo-monitor](repo-monitor.md) watches it (a
   test enforces this), and, for a deployed application,
   `config/ci/applications.json`.
2. Ship with `--deploy forgejo-provision`. The operation creates the
   repository empty (no README, license or `.gitignore`), corrects its
   visibility and default branch, adds an SSH push mirror to
   `<owner>/<name>` on GitHub (sync on commit, every 8 h), and makes
   `repo-monitor` a repository administrator so it can read the mirror's
   state. It then reconciles the teams above. Repositories absent from
   `repositories`, and mirrors that already push to the declared target in
   any URL form, are left alone.
3. Push the code as `homelab-agent`; the `agents` team writes every
   repository.
4. The operation log prints `mirror JEFF7712/<name> -> <github repo> key: ssh-...`.
   Add that key as a write deploy key on the GitHub repository. The agent's
   `gh` login is enough:

   ```sh
   gh api repos/JEFF7712/<name>/keys -f title='forgejo push mirror (git.rupan.dev)' \
     -f key='ssh-ed25519 ...' -F read_only=false
   ```

5. Run `just ship --resume <main-sha> --deploy forgejo-provision` again. It
   requests a sync of every declared mirror whose repository is not empty and
   prints any `last_error`. Confirm that the GitHub branches and tags match.

No GitHub token is stored: each mirror has its own key, which one repository
accepts.

### Woodpecker activation

Only `application-provision` grants temporary repository admin to
`homelab-agent`, only for activation of an inactive Woodpecker repository
on the [private node publisher list](application-ci.md#provision-a-node-application-publisher).
CI checks the private Forgejo name and ID again as owner. It requires
existing write access, grants admin on that one repository, then immediately
restores the direct write grant or removes the temporary collaborator to
return to team write, even on activation failure. CI checks effective write
access and collaborator status before proceeding. Any removal error fails
the deployment, even if a retry succeeds.

The grant has no automatic expiry. If the job is killed or cleanup cannot
be verified, check the repository collaborator and effective permission,
restore the prior write access and revoke any leftover owner token before
retrying. Active repositories never request this grant.

### Owner credential

Both operations serialize use of the owner with the `forgejo-organization`
lock. Each activation or organization reconciliation borrows the organization owner (`rupan`) for one run. Over SSH
to nas-01 it runs `sudo forgejo-provision-token mint`, a helper from
`flake/modules/forgejo.nix` that calls `forgejo admin user
generate-access-token` as the `forgejo` user with the scopes
`write:organization`, `write:repository` and `read:user`. When the run ends,
successful or not, it runs `revoke`, which deletes every `forgejo-provision-*`
token of that user from the database (Forgejo has no token expiry or
revocation command). `mint` first revokes leftovers of an interrupted run.
The token is never printed or stored.

A helper change takes effect when nas-01 is deployed. Until then the
operation fails with `forgejo-provision-token mint: ... command not found`.

## Running the team reconciler by hand

`forgejo-provision` runs it on every run. A manual run needs an
organization-owner or site-administrator token with
`write:organization` and `read:user`, expiring within a day. Save it at
`~/.config/forgejo/org-bootstrap-token` (mode 0600), then:

```sh
python -m scripts.forgejo_org plan --token-file ~/.config/forgejo/org-bootstrap-token
python -m scripts.forgejo_org apply --token-file ~/.config/forgejo/org-bootstrap-token
```

Revoke the token and delete the file afterwards. No standing credential can
change the teams.
