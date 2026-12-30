# Private GPU workspaces

Use the [GPU SDK](gpu-sdk.md) login and an existing **trusted cluster operator**
kubectl context. Verify the current context before launching. The client checks
for pod read, exec and port-forward permissions in `gpu-hub` before submitting.
These permissions are powerful across the namespace. Do not grant them to
ordinary pool users for this feature. No RBAC changes are needed by the client.

Choose a trusted image by digest with Python 3 and JupyterLab or code-server
(VS Code in the browser) installed on PATH for UID 1000. The image must honor
[Jupyter token authentication](https://jupyter-server.readthedocs.io/en/latest/operators/security.html)
or the [code-server password](https://coder.com/docs/code-server/FAQ), without
custom authentication overrides. Set JUPYTER_IMAGE and CODE_IMAGE accordingly.

```sh
kubectl config current-context
scripts/dev python -m scripts.gpu_workspace jupyter --machine homelab-04 --image "$JUPYTER_IMAGE" --hours 2
# Record the job ID. Ctrl-C leaves the job running. Reconnect using the same client version.
scripts/dev python -m scripts.gpu_workspace attach "$JOB" --port 9123
# Save documents, then finish the job in another terminal.
scripts/dev python -m scripts.gpu_workspace stop "$JOB"
# Start a new job with a copy of the verified workspace.
scripts/dev python -m scripts.gpu_workspace code --machine homelab-05 --image "$CODE_IMAGE" --resume "$JOB"
```

Launch waits for placement, validates the current job and pod, then opens a
[loopback-only tunnel](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_port-forward/).
Open the displayed local URL on the same computer and paste the password from
the indicated temporary file. Retry after a few seconds if the editor is
starting. The file is private and removed on normal detach. Each attempt
creates a fresh credential in the container's temporary filesystem. Treat
all workspace code and extensions as trusted since they can read this secret.
Do not expose the tunnel or paste credentials into notebook cells.

Save files under the initial workspace folder. The hub periodically snapshots
that folder under `jobs/<id>/workspace` and performs final upload on exit.
Kernel RAM, unsaved edits, installed extensions and home directory changes
are ephemeral. Avoid symlinks and temporary file suffixes. Stop before the
time limit. After interruption, attach again once running. If stop times out,
check job status before resuming. Resume requires verified completion.
Cancel through the normal GPU CLI if the editor cannot start or attach.
Queued and detached jobs still count against applicable limits.
