# Agent tooling

How the tooling behind [`AGENTS.md`](../AGENTS.md) works. Read it when you change
that tooling or when delivery access breaks; ordinary work does not need it.

## Design

The tooling assumes capable agents, and keeps only four kinds of thing:

- Facts an agent cannot work out from the source, in `AGENTS.md`, kept short because every session pays for it.
- Procedures, in `skills/` and `docs/runbooks/`, read when they apply.
- Rules that must hold, in code: the mutation guard, CI, merge policy and branch protection.
- Commands that return an answer an agent can act on: a failing check prints its log, and `just ci` prints the failing step's.

Session memory, plans and resumption belong to the client, and handoff belongs to
commits and PRs. Local task records, verification receipts and stop reminders were
removed on 2027-01-02 for that reason; the evidence is in the
[review](research/2027-01-02-agent-tooling-review.md). Before adding a layer, name
the failure it prevents and who reads its output.

## Hooks

| Client | Config | Session context | Mutation guard |
| --- | --- | --- | --- |
| Claude Code | `.claude/settings.json` | SessionStart | PreToolUse (Bash) |
| Codex | `.codex/hooks.json` | SessionStart | PreToolUse (Bash) |
| Cursor | `.cursor/hooks.json` | sessionStart | beforeShellExecution |
| OpenCode | `.opencode/plugins/agent-harness.js` | `experimental.chat.system.transform` | `tool.execute.before` (bash) |

Antigravity and Muse Code read `AGENTS.md` and `.agents/skills/` but have no hooks,
so nothing guards their shell commands locally.

Session context (`just agent-context`) reports only what a client cannot see for
itself: host, missing tools and credentials, and how far the checkout is behind
`origin/main`. It reads no secret and contacts nothing. The same hook removes
merged, idle worktrees in the background.

Hooks fail open, so a missing `jq` or a timeout never blocks a session.
`AGENT_HOOK_TRACE=1` records which hooks ran under
`.agent-state/evidence/hook-integration/`, without payloads.

## Mutation guard

`hooks/pre-tool-use` runs `scripts/agent/guard.py` on every shell command
before it executes and is the only hook that blocks. It enforces the
authorization contract in `AGENTS.md` rather than adding policy:

- Forbidden, with no override: `--no-verify` (or `git commit -n`), any push to
  `main`, a force push without an explicit branch, and Forgejo `force_merge`,
  which bypasses required status checks for an instance admin.
- Authorization required: live mutations outside `just ship`'s automatic
  routes. These are `kubectl` writes (apply, create, delete, edit, patch,
  replace, scale, label, annotate, drain, cordon, taint, rollout restart and
  similar), `flux suspend|resume|delete|create`, `helm` installs and upgrades,
  `tofu`/`terraform` apply, destroy, import and state edits, remote
  `nixos-rebuild` or `switch-to-configuration`, `deploy-fleet`, `ha-apply`,
  `ha-revert`, registry writes, and workspace provisioning. Dry runs pass.
  `just ship --deploy` is not gated here: catalog operations use the task’s
  standing delivery authorization. Protected control changes, operator-only operations and risky saved plans
  retain the approval holds described in the [approvals runbook](runbooks/approvals.md).

An authorization-required command passes once it carries
`HOMELAB_AUTHORIZED=1`, for example `HOMELAB_AUTHORIZED=1 kubectl -n immich
delete pod immich-cluster-2`. Add the marker for necessary direct mutations within the user’s requested task;
ask only if the operation exceeds that scope. Denials are recorded under
`.agent-state/evidence/guard/`. The guard parses quoting, separators, heredoc
bodies, `bash -c` scripts and `ssh` remote commands; it is a guard against
mistakes, not a sandbox, and the server-side policy in `scripts/ci/policy.py`
remains the authority for CI operations.

## Skills

`skills/<name>/SKILL.md` is the only copy; `.claude/skills/<name>` and
`.agents/skills/<name>` link to it, and a test checks the links. `nix-agent` and
`nix-agent-init` come from the nix-agent repository: take a new version there
rather than editing them here.

## Check mapping

`just check-changed` asks CI's own router (`scripts/ci/scope.py`) which lanes a change needs and runs them locally: the checks its paths map to, and the unit tests that read or import a changed file. It differs from CI only to fit the shared agent VM: two test workers, host evaluation without the flake check builds, and a full gate without either (`SKIP_FLAKE_CHECK=1 CI_UNIT_TESTS_EXTERNAL=1`). The local full gate scans commits since the merge base with `origin/main`. Missing bases and changes to Gitleaks configuration select all available history. Run `bash scripts/checks/secrets.sh --full-history` to require complete HEAD history. Shallow CI jobs can miss removed secrets, so the nightly `secret-history` operation fetches and scans the entire history of main. The topology build runs in CI only. Changes to validation machinery, flake inputs, the justfile, or a path no rule maps select the full gate. OpenTofu checks provision missing providers from a plugin cache shared across worktrees. `3d-prints/` is git-ignored local-only content and selects no checks.

Outside CI, `yamllint` and `nixfmt` check only the files that differ from `origin/main` (`scripts/checks/lint-changed.sh`); CI checks every file.

The GitOps gate fails when a custom-resource schema is missing. Required CRD schemas are pinned under `schemas/kubernetes/`, so local and CI validation use the same offline inputs. `just refresh-crd-schemas` snapshots all served cluster schemas into ignored `.agent-cache/schemas/` for review when the pinned set needs updating. `just provision-check-deps` installs the locked OpenTofu provider before the offline gate. GitOps validation skips encrypted SOPS manifests, whose kind is ciphertext until Flux decrypts them, and the vendored CRD definitions themselves. Live probes are reported separately from repository validation.

## Publishing changes

Forgejo is the primary Git host. A change request carries the standing delivery authorization in [`AGENTS.md`](../AGENTS.md), including publishing and merging through `just ship`. Changes to agent-bounding controls, persistent-data destruction, and host-level exposure retain the exact-change operator approval boundary described there. Agents use the dedicated machine user `homelab-agent`, never a personal account. `just doctor --live` checks all of this. To separate Forgejo API access from Git SSH access by hand:

```sh
scripts/dev tea --version
scripts/dev tea login list
scripts/dev tea pulls list --repo JEFF7712/homelab --limit 1
scripts/dev git ls-remote git-agent:JEFF7712/homelab.git HEAD
```

`tea login list` must show the `homelab-agent` login at `http://git.internal:3000`, and the PR-list command must succeed. `git ls-remote` checks the dedicated machine-user SSH path. A passing API check does not prove that Git can push, and a passing SSH check does not prove that `tea` can create a PR. Never print or copy `~/.config/tea/config.yml`; it contains the token.

One-time setup (human, Forgejo UI): create `homelab-agent`, add it as collaborator with write access to `JEFF7712/homelab` only, generate its token with exactly `read:user`, `read:repository`, `write:repository`, `read:issue`, `write:issue`, then run `tea login add --url http://git.internal:3000` on each agent machine. Register a dedicated SSH key for each agent machine and configure the `git-agent` alias as described in [Agent Forgejo access](runbooks/ci-pipelines.md). Agents must push with `git push git-agent:JEFF7712/homelab.git <branch>` so the branch is owned by the machine account. Do not use `origin` to publish agent branches because it may authenticate as a different account. Branch protection prevents direct pushes to main and requires a green `ci/woodpecker/validation-v2` status before merging.

Troubleshoot by the failing step:

- `tea: command not found`: run it through `scripts/dev`; `tea` is provided by the pinned dev shell.
- `tea pulls list` cannot authenticate or returns 403: check that `tea login list` has the expected URL and machine user. The human owner must provision or rotate the scoped token using the setup above. Do not ask for or print token contents.
- `git ls-remote git-agent:JEFF7712/homelab.git HEAD` fails: fix network/DNS or provision the dedicated SSH identity using the setup above. This is independent of `tea` login.
- Branch push is denied: confirm the `git-agent` alias and machine-user collaborator access, and check that the branch is not protected. Do not fall back to a personal identity.
- PR creation says the head branch is missing: push the current branch first, then retry. The PR head must be the branch containing the reviewed commit.
- PR is open but cannot merge: inspect `ci/woodpecker/validation-v2` in Forgejo and resolve or wait for that status. Do not bypass branch protection.

`just worktree-gc` lists every linked worktree, wherever a client created it (`.worktrees/`, `.claude/worktrees/`, `~/.codex/worktrees/`, nested ones first), that is clean, unlocked, merged into main, and idle for `--min-idle-hours` (default 48); `--apply` removes them. Claude Code locks the worktree of a running session, so an active session's checkout is kept. The session-start hook runs it with `--apply` in the background, so merged worktrees do not accumulate; set `AGENT_HOUSEKEEPING=0` to skip both collectors.

The delivery path is [`just ship`](runbooks/ship.md). That runbook owns push,
PR, validation, merge queue, operation routing, approval holds, promotion and
Flux verification. Supply task-specific acceptance commands with `--verify`.
For recovery when `ship` cannot run, use the owning subsystem runbook and
preserve the same machine identity and required status checks.

Use Forgejo's internal address from agent sessions: `http://git.internal:3000` for the web UI and `ssh://forgejo@git.internal:2222/<owner>/<repo>.git` for Git over SSH. The public `git.rupan.dev` hostname is protected by Cloudflare Access and can redirect an unauthenticated browser to the Access sign-in page. When that happens, switch to the internal address; the Forgejo web UI may still require its own login.

The `tea` CLI uses the login saved in `~/.config/tea/config.yml`. Check `tea login list` for an entry whose URL is `http://git.internal:3000`; never print or copy the token from that file. If the login is missing, follow the one-time setup above. Use `tea pr create --repo <owner>/<repo> --base main --head <branch> --title "<title>"` for repositories other than `JEFF7712/homelab`; the `just forgejo-pr` recipe above is scoped to the homelab repository.

For direct API access, send requests to `http://git.internal:3000/api/v1/...` with `Authorization: token <saved-token>`. Read the token programmatically from the `tea` login config and never print it or send it to the public host. Create a PR with `POST /api/v1/repos/<owner>/<repo>/pulls`, using `title`, `head`, `base`, and `body` fields.

Both `ci/woodpecker/validation-v2` and `policy/merge` must pass before merge.
Resolve failures through the [merge policy runbook](runbooks/merge-policy.md);
never bypass protection.
