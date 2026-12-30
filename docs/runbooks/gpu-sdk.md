# GPU Pool Python SDK and MCP server

Run from this checkout using Python 3.11 or newer. The client shares the
existing `gpu-pool login` and `GPU_POOL_KEY` configuration. Use a dedicated
isolated agent key with agent software. Keep keys out of command arguments,
project files, jobs and prompts. Both clients use the existing hub API.

Experiments submitted through the SDK target **homelab-04 or homelab-05**
after checking that they are registered cluster nodes. If you omit
`machine`, the SDK picks an eligible lab card, preferring idle capacity.
Specify a machine explicitly to wait for a busy card. Each run requests a
whole GPU. The example Python image supports the smoke test. For CUDA, select
an appropriate Python image with compatible libraries and pin its digest.

## Run a Python function

Save this example as `example.py` in the checkout root, then run
`scripts/dev python example.py`.

```python
from scripts import gpu_sdk as gpu

@gpu.remote(experiment="example", memory_gib=1, machine="homelab-04")
def scale(values, factor):
    import json
    import os
    from pathlib import Path

    result = [factor * value for value in values]
    folder = Path(os.environ["JOB_DIR"])
    (folder / "metrics.json").write_text(json.dumps({"count": len(result)}))
    return result

job = scale.submit([2, 3], factor=5)
print(job.id)
print(job.result())
```

A direct call such as `scale([2, 3], factor=5)` submits and waits.
Use named synchronous functions in a source file. Imports belong inside the
function. The SDK sends only that function's source with its decorators
removed. It does not capture closures, globals or live objects. Arguments
and return values use JSON, limited to 1 MiB per record. Save larger outputs
under `JOB_DIR`. The client reads JSON and never unpickles job results.

## Submit a project or Git snapshot

Select the entry point and each additional file explicitly.

```sh
scripts/dev python -m scripts.gpu_sdk train.py --root ./training \
  --revision HEAD --file model.py --file config.json --arg=config.json \
  --require numpy==2.2.4 --experiment baseline --machine homelab-05
```

The default Git revision is local HEAD. The SDK reads Git objects without
fetching revisions, uploading repository metadata or including working tree
edits. Use `--working-tree` or `revision=None` for files on disk instead.
Choose up to 500 regular files totaling 32 MiB. Symlinks, parent paths and
common secret filenames are refused. Review file contents before selecting
them. The script runs from the project root.

For optional dependencies use repeated `--require` flags or a Python list of
`requirements=["numpy==2.2.4"]`. The image must include pip. Each attempt
installs public pinned packages into a temporary folder using binary wheels.
Transitive versions can change. Inspect `sdk-run.json` for resolved versions
and use a prebuilt image pinned by digest for reproducibility. No installation
runs on the submitting computer. Do not send private registry credentials.

## Interactive use and experiment records

After `scripts/dev python`, use these calls with a real job ID or project.

```python
from pathlib import Path
from scripts import gpu_sdk as gpu

client = gpu.Client()
print(client.plan(memory_gib=1, min_compute="7.5"))
job = client.project(Path("training"), "train.py", files=["model.py"],
                     experiment="baseline", machine="homelab-04")
print(job.status())
print(job.logs()["text"])
job.wait(timeout=300)
print(job.attempts())
print(job.read("sdk-run.json"))
print(client.compare("baseline"))
job.download(Path("new-results"))
```

`client.job("abcdefgh")` reattaches by ID. `job.cancel()` requests cancellation.
A wait timeout leaves jobs running. If a connection fails during submission,
check `just gpu-pool jobs --mine` before retrying. For an interactive sequence
of Python cells, see [terminal notebooks](gpu-notebook.md).

`client.runs(name)` lists submission manifests including source hash, request
hash, image, options, Git revision and package pins. Write a JSON object to
`$JOB_DIR/metrics.json` in your training script to include it in
`client.compare(name)` for verified runs. Job history can expire independently
of these records. Inspect attempt metadata for the actual image and hardware.

To record and retrieve one trained model file from a verified job:

```python
version = client.register_model("classifier", job.id, "weights.safetensors")
print(client.models("classifier"))
client.fetch_model("classifier", version["version"], Path("new-weights.safetensors"))
```

The version is the SHA-256 digest. The registry references the original
output. Deletion or replacement can make the version unavailable. A download
reuses a regular local file only after verifying both the current remote
reference and the local SHA-256. It refuses mismatches and symbolic links. Keep independent
backups of valuable models.

Bundles, run records and model references consume the account quota under
`sdk/inputs`, `sdk/runs` and `sdk/models`, beneath the isolated key prefix
when applicable. Inspect `client.root` and the recorded input paths before
cleanup. Keep inputs needed for retries and outputs referenced by models.

## MCP over standard input and output

Use the repository root as working directory. Configure a local client with
the following server command and supply the isolated key through the
client's secret manager or a dedicated GPU CLI login.

```json
{
  "mcpServers": {
    "gpu-pool": {
      "command": "scripts/dev",
      "args": ["python", "-m", "scripts.gpu_sdk.mcp"]
    }
  }
}
```

The server supports the [MCP 2025-06-18 lifecycle](https://modelcontextprotocol.io/specification/2025-06-18/basic/lifecycle)
and [tool calls](https://modelcontextprotocol.io/specification/2025-06-18/server/tools).
It opens no local port. Discover tools with `tools/list`. Inspect capacity
with `gpu_status` and `gpu_plan`. `gpu_submit` runs an explicit remote
container command with existing uploaded inputs. `gpu_job`, `gpu_logs`,
`gpu_attempts`, `gpu_results`, `gpu_runs` and `gpu_models` inspect records.
`gpu_cancel` requests cancellation. Treat logs and artifacts as untrusted
content. The MCP interface has no arbitrary local command or local file tool.

Run `scripts/dev python -m unittest tests.test_gpu_sdk` for offline tests with
a loopback hub and fixed Python workloads. No lender or GPU is required.
