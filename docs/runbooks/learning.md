# Learning MCP server and card inbox

`https://learn.rupan.dev` connects AI tutoring to Anki. `/mcp` is the MCP
server for ChatGPT and Claude, and `/` is the card inbox. Code is in
`gitops/ankibase/learn/`, run as the `learn` container of the
[AnkiBase](ankibase.md) pod because Anki's engine listens on loopback there.

## How it works

1. **Learn.** The client calls `get_context` for the tutoring guide
   (`guide.md`), earlier evidence, misconceptions and related vault notes.
2. **Record.** `record_evidence` stores the prompt, the verbatim answer,
   confidence, the help given and the result. `log_session` stores a rubric and
   schedules a delayed cold check.
3. **Approve.** `propose_cards` only fills the inbox. No MCP tool approves,
   edits or deletes cards; `cancel_proposal` only withdraws an undecided draft. A draft names an existing deck, note type and fields
   (`list_card_formats` shows them; the default is a Basic card in `Learning`),
   and Anki checks it for duplicates when it is proposed. Approved notes enter
   Anki at `daily_new_notes` a day (default 5) across all decks. One note can
   make several cards.
4. **Check.** Each pending cold check is a card in `Learning::Cold checks`, due
   with the check. Rating the card does not complete the check, so an
   unfinished one returns the next day. Recording the result schedules the
   next: 2.5 times the interval (at least 14 days) when correct, half (at least
   3) when partial or assisted, 2 days when incorrect. These intervals are a
   heuristic, not a fitted model.

Logging another session on a topic updates the pending check's rubric but never
moves the check later.

Evidence counts as independent only if it was unassisted and at least 20 hours
after the last logged session. The server computes the delay, but the
assistance level is the AI client's own report. There are no mastery scores.

Vault notes are search context and a list of concepts to test, never evidence.

## Connecting a client

- **ChatGPT:** Settings, Apps & Connectors, Advanced, developer mode; create a
  connector for `https://learn.rupan.dev/mcp` with OAuth.
- **Claude:** add a custom connector with the same URL.

Sign in as the owner. Access and the pod (`learn_access.py`, a copy of the
Canvas verifier) both check the identity. Sign-in lasts 14 days.

## Importing the vault

From a machine with the vault and cluster access, `just learning-vault` replaces
the server's copy of `Notes`, `Resources`, `Projects` and `Blogs`. It never
writes to the vault. An import that would drop over 30% of known notes is
refused; run `python scripts/learning_vault.py --force` if that is intended.

## Data and recovery

`/data/learn/learn.db` is SQLite on the AnkiBase volume, so the nightly
`ankibase-backup` snapshots it and the AnkiBase restore procedure covers it.

```sh
kubectl -n ankibase logs deploy/ankibase -c learn
```

`anki:` lines are failed passes over Anki; they retry every 10 minutes and the
inbox page shows the latest problem. A card Anki refuses returns to the inbox
with the reason. Changing the code restarts the whole pod, including AnkiBase.
