# Agent tooling review, 2027-01-02

The harness was built in September 2026 for agents that lost track of long work
and needed prompting to verify it. This review compared it with current guidance
and with how agents use it.

## Evidence

- Task records: the last export was committed on 2026-10-18, and no checkout on the agent VM held a record. Delivery had moved to `just ship`, whose PRs carry the same handoff. Limits: the VM kept only about six hours of transcripts, and the laptop was not inspected.
- Stop reminder: it was sent as `systemMessage`, which Claude Code shows to the user and not to the model. It also depended on task records.
- Failure records: nothing read `.agent-state/evidence/hooks/`. The client already shows the model each failure.
- Session context: much of it repeated `AGENTS.md`, which the client loads anyway.
- CI logs: one session wrote its own Woodpecker client inline, because only `just ship` could print a failing step. Another opened the evidence file to see why `just check-changed` failed.
- Navigation: 21 of the runbooks were missing from `docs/README.md`, and nothing checked the paths in `AGENT_MAP.md`.

## Guidance

- [Claude Code best practices](https://code.claude.com/docs/en/best-practices): keep always-loaded instructions to what the agent cannot work out from the code, enforce hard rules with hooks, and give the agent a check it can run.
- [Claude Code memory](https://code.claude.com/docs/en/memory): aim for under 200 lines; longer files reduce adherence.
- [OpenAI, harness engineering](https://openai.com/index/harness-engineering/): `AGENTS.md` as a table of contents of about 100 lines, invariants in linters, and remediation in error messages.
- [Evaluating AGENTS.md](https://arxiv.org/abs/2602.11988): context files did not generally improve success and raised cost by over 20% on average; repository overviews did not help, while non-standard practices were worth stating. It measured benchmark issues, not infrastructure work.

## Changes

- Removed task records, `agent-run`, `agent-verify`, the client smoke probe, the stop and failure hooks, and the Antigravity and Muse adapters, which carried only context and failure records.
- Added `just ci`, and made `just check-changed` print the log of a failing check.
- `just check-docs` now fails on a stale path in `AGENT_MAP.md` or a runbook missing from the index.
- Shortened `AGENTS.md`, the session context and the workflow guide.
- Kept the mutation guard, its rules and its denial log unchanged.
