# Set up the GPU pool for a coding agent

Instructions for a coding agent that was asked to set up this GPU pool on the
computer it runs on. People can follow them too. This file lives at
https://gpu.rupan.dev/setup.md.

The pool is one queue of container jobs over GPUs that friends share. You use it
with one command, `gpu-pool`.

## Rules

- Keep the key out of the conversation. Never ask the user to paste it to you,
  never look for one in other places, and never print it or
  `~/.config/gpu-pool/config.json`.
- Work as the user, never with `sudo`.
- Set up this computer for submitting jobs only. Do not lend its GPU unless the
  user asks for that.
- Check before each step and skip what is already done. This file can be
  followed again after an interruption.
- If a step fails twice, stop and show the user the error.

## 1. Say what you will do

Tell the user you will install one file at `~/.local/bin/gpu-pool`, add a skill
for coding agents in `~/.agents/skills` and `~/.claude/skills`, and run one small
test job. Go on once they agree.

## 2. Install the command

It needs Python 3.9 or newer and nothing else. Skip this if `gpu-pool --help`
already works.

```sh
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' && mkdir -p ~/.local/bin &&
  curl -fsSL https://gpu.rupan.dev/gpu-pool -o ~/.local/bin/gpu-pool.new &&
  chmod +x ~/.local/bin/gpu-pool.new && mv ~/.local/bin/gpu-pool.new ~/.local/bin/gpu-pool
```

If `~/.local/bin` is not on `PATH`, tell the user how to add it in their shell,
and use the full path until then.

## 3. Let the user sign in

Run `gpu-pool status`. If it lists machines, this computer is signed in: keep
that key and skip this step. If it says there is no key, ask the user to run this
in their own terminal and paste the key there. It does not show what they paste.

```sh
~/.local/bin/gpu-pool login
```

The key comes from "Connect an agent" on https://gpu.rupan.dev/#/agents. Wait until the
user says they are done, then run `gpu-pool status` again.

## 4. Install the skill

It tells you and other coding agents when and how to use the pool. Codex and
others read the first folder, Claude Code the second. If one already holds a
different `gpu-pool` skill, show the user the difference and ask before you
replace it.

```sh
for folder in ~/.agents/skills ~/.claude/skills; do
  mkdir -p "$folder/gpu-pool" &&
    curl -fsSL https://gpu.rupan.dev/skill.md -o "$folder/gpu-pool/SKILL.md"
done
```

Then read https://gpu.rupan.dev/agents.md.

## 5. Prove that it works

```sh
gpu-pool plan --memory 1
JOB=$(gpu-pool run --detach --priority low --memory 1 --max-hours 1 docker.io/library/python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f -- sh -c 'nvidia-smi -L > "$JOB_DIR/gpu.txt"')
gpu-pool wait "$JOB"
OUT=$(mktemp -d) && gpu-pool get "jobs/$JOB" "$OUT" && cat "$OUT/gpu.txt"
```

It prints the name of the card the job ran on. The job takes the next free card,
so it may wait. If nothing can run it now, tell the user why, leave it in the queue
and go on. If it fails, read `gpu-pool logs "$JOB"`.

## 6. Report

Tell the user, briefly:

- Whether the test job came back, and from which card.
- Your jobs show up under your key's name on https://gpu.rupan.dev/#/agents,
  where they can also revoke the key.
- The owner of a machine can read everything a job on it uses, so jobs must never
  carry credentials or private files.
- What they can ask for next, for example: "Train this model on the GPU pool."

To remove it: delete `~/.local/bin/gpu-pool`, `~/.config/gpu-pool` and the two
skill folders with the user's consent, and have them revoke the key.
