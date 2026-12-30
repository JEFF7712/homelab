# GPU terminal notebook

Run Python cells from a Linux terminal or WSL in this checkout. The client
uses your saved GPU pool login and the existing hub API. It opens no ports,
starts no server and requires no cluster credentials. Each cell is a separate
batch job with its own container, queue wait, resource limits and logs.
There is no Jupyter kernel, browser UI, live stdin, persistent process, or
shared GPU allocation between cells.

## Start a session

Use your personal login or an agent key authorized for its own jobs. Keep
using the same account and key. The client only accepts homelab-04 and
homelab-05, verifies cluster membership before each submission and pins
placement to the chosen node. An offline node can leave a cell queued.

From the repository root, try a CPU-only Python smoke test on a pool GPU.
This uses an ordinary Python image for the example. For CUDA, choose a trusted
public image with Python and your GPU libraries, preferably pinned by digest.
Use a new session name when switching images or machines.

```sh
just gpu-pool status
scripts/dev python -m scripts.gpu_node.gpu_notebook demo --machine homelab-05 --image docker.io/library/python:3.13-slim
```

Enter these lines at the prompt. A line containing `:run` submits everything
typed since the last submission. Use `print` to show results.

```text
state["n"] = 41
(files / "note.txt").write_text("ready")
:run
print((files / "note.txt").read_text(), state["n"] + 1)
:run
:history
:quit
```

Reopen with `scripts/dev python -m scripts.gpu_node.gpu_notebook demo`.
The session remembers the account, hub, image, target, job IDs and last
verified cell. `--memory` sets system RAM in GiB and `--max-hours` sets the
per-attempt limit. Both default to 1 for each invocation.

## Control a cell

| Command | Effect |
| --- | --- |
| `:run` | Submit up to 32 KiB of Python and follow output |
| `:send` | Submit and return to the prompt |
| `:wait` | Reattach to the pending cell and verify its results |
| `:status`, `:logs` | Inspect the most recent cell or replay its logs |
| `:cancel` | Request cancellation of the pending job and wait for it to stop |
| `:discard` | Drop a finished pending cell without adopting its state |
| `:history` | List job IDs and identify the last verified cell |
| `:clear` | Discard unsent lines |
| `:quit` | Leave pending jobs running and close this terminal session |

Ctrl-C during log following detaches. Return with `:wait`. A failed
connection during submission can leave the outcome unknown. Check
`just gpu-pool jobs --mine` before submitting again. Ordinary queue and
preemption rules apply. An interrupted job may restart from the beginning,
so keep external writes idempotent.

## State, recovery and storage

Only explicit data survives a successful cell. Use the `state` dictionary
for finite JSON numbers, strings, booleans, null, lists and dictionaries with
string keys. Its encoded record is limited to 1 MiB. Put larger data in
`files`, a Python Path under the job's output folder. Every cell loads the
previous verified cell as an input, copying that folder's files forward. The
`previous` variable points to the input directory or is None on the first
cell. Import libraries and reconstruct live GPU objects in each cell. The
client never unpickles results.

For long cells, call `checkpoint()` after updating `state`. It atomically
writes the local state record. The ordinary worker uploads progress about
once a minute and at the end. Recent work can be lost between uploads.
A restarted cell with a saved record sees `resuming` set to True. For example:

```text
for i in range(state.get("next", 0), 100):
    print(i)
    state["next"] = i + 1
    checkpoint()
:run
```

A failed or canceled cell leaves the previous verified cell selected.
The client checks the final delivery receipt and the returned state checksum
before advancing. If a completed cell has an invalid state, inspect its logs
and use `:discard` to continue from the previous cell.

The local session file lives under the GPU CLI config directory in
`notebooks/NAME.json`. It contains no login key. The hub keeps code in the
job command and stores outputs in `jobs/JOB`. Machine owners can read job
data. Never submit secrets. Each cell consumes storage for copied files.
Download results with `just gpu-pool get jobs/JOB ./results`. After checking
the copy, remove obsolete remote jobs' files with `just gpu-pool rm jobs/JOB`.
Keep the selected cell's files and any inputs still in use.

## Offline verification

`scripts/dev python -m unittest tests.test_gpu_notebook` exercises a temporary
loopback hub, its real API, scheduling and file helpers. It simulates the
worker by running fixed Python cells in temporary directories. It does not
verify a GPU driver or contact a real cluster.
