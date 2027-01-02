# Repository guidelines

This repository runs the homelab: NixOS hosts, k3s through Flux, the router, Cloudflare and Home Assistant. Agents do all the work in it. A merge to `main` can deploy.

## Delivery

**Standing delivery authorization.** A request to make, fix, add, or deploy a change authorizes implementation, validation, push as `homelab-agent`, machine-managed PR and merge, application and infrastructure deployment, live verification, and necessary recovery. Use `just ship`; include task-specific acceptance commands with `--verify` when applicable. No code review or separate operator approval is required for infrastructure, application, networking or storage work within the requested scope. The operator decides two things, each by passkey approval of the exact change on the approvals dashboard: spending money (`config/spend.json` caps every paid consumer) and enforcement code (the merge and deployment gates, approvals, the authorization baseline store, branch protection, CI trust, secret recipients, and the list in `scripts/verifier/enforcement.py` itself). Agents decide everything else, including their own guards, operation grants, network and public exposure, and authorization changes on the router and Cloudflare; those are recorded. Three holds remain until the lab can recover from them on its own: persistent-data destruction (until restore drills publish evidence), host-level pod access and host root access (they reach the enforcement host), and management-connectivity or bulk destruction. `policy/merge` files the request; Forgejo reviews grant nothing; `just ship` prints the link and waits. Do not infer unrelated destructive changes from a service installation; verify backups and recovery before intended persistent-data destruction. Resolve merge conflicts, failed checks and recoverable deployment errors and continue autonomously. Ask only for unavoidable account/UI steps or missing information that prevents completing the task. Resume merged work with `just ship --resume <merge-sha> [--deploy <ops>]`. For necessary direct live mutations within the task, carry `HOMELAB_AUTHORIZED=1` for the mutation guard; no further confirmation is needed. Never bypass branch protection or hooks.

Work in your own Git worktree (`git worktree add .worktrees/<id> -b <branch> origin/main`, unless the client already made one); other agents are working at the same time. Preserve changes that are not yours. Keep commits atomic with imperative, scoped subjects, stage files by name, and review the final diff for accidental changes and secrets.

A green check or merge does not prove a deployment. Verify the live behavior you changed, and report what changed, what you verified and what you could not.

## Commands

Every `just` recipe runs in the pinned environment; prefix anything else with `scripts/dev`, for example `scripts/dev python -m unittest tests.test_agent_guard`.

| Need | Command |
| --- | --- |
| Find the owner, checks and runbook of something | `rg -i <term> AGENT_MAP.md` (one long line per area; search it, do not read it whole) |
| Check your change | `just check-changed`; `just fmt` to format |
| Deliver, deploy and verify | `just ship [--deploy <op>] [--verify '<command>']` |
| See why CI failed | `just ci` (also takes a branch, commit, pipeline number or `--pr N`) |
| Diagnose a live app | `just diag <app>`, which also names its runbooks |
| Live cluster or network state | `just status cluster`, `just status network` |
| Access problems | `just doctor --live`; `docs/runbooks/agent-environment.md` |

Leave `just check` and full flake check builds to CI: one build peaks near 5 GiB, and every session on the agent VM shares about 8 GiB.

## Where things live

`AGENT_MAP.md` maps each area to its source; `docs/README.md` indexes the runbooks, which are the authoritative procedures for live operations. Source states intent; only fresh observations show what is running.

- `flake/` hosts and NixOS modules; `inventory/` shared fleet identities and networks.
- `gitops/` Kubernetes desired state, owned by Flux.
- `tofu/` OPNsense, Cloudflare and switches, rendered from Nix; `opnsense_reconciler/` covers what the OPNsense provider cannot.
- `home-assistant/` with `scripts/home_assistant/`; `registry/` with `scripts/registry/`.
- `scripts/ci/`, `scripts/verifier/` and `.woodpecker/`: CI, merge policy and deployment.
- `scripts/agent/`, `hooks/` and `skills/`: agent tooling (`docs/agent-workflow.md`).

## Code

- Give each resource one owner and fix the owning source, never generated output.
- Separate reconciliation decisions from I/O. Make mutations idempotent, and validate before writing.
- Add no compatibility layer or abstraction without a caller.
- Prefer an automated check over a prose rule. When a mistake can recur, add the check; its error should say how to fix it.
- Add a regression test when a failure could weaken a merge or deployment gate, expose a credential or the network, lose data, contact people or spend money, or break fleet, registry or backup operations unnoticed. Do not test cosmetic or hobby behavior, one-off scripts, or that a file contains the text it contains. Keep tests offline and credential-free, and prefer evaluated configuration and rendered manifests over source strings.
- Update the runbook and the `AGENT_MAP.md` row with the behavior they describe. Improve a skill when it misled you.

## Infrastructure

Agents reach fleet hosts over SSH only as the read-only `agent-observer` account (journal, unit states, files; no sudo). Anything needing root goes through CI operations (`just ship --deploy <op>`) or the operator. Keep secrets SOPS-encrypted and preserve TLS verification. Before deployment, verify target identity, review the plan, and identify recovery. Use CI for OpenTofu and OPNsense changes and Flux for Kubernetes. Verify live state after authorized deployment.
