"""Entrypoint copied into the trusted workspace container as source."""

import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path


def serve(kind: str, previous: str) -> int:
    out = Path(os.environ["JOB_DIR"])
    root = out / "workspace"
    marker = out / "workspace-info.json"
    root.mkdir(parents=True, exist_ok=True)
    if not marker.exists():
        prior = Path("jobs") / previous / "workspace"
        if previous and prior.is_dir():
            shutil.copytree(prior, root, dirs_exist_ok=True)
        marker.write_text('{"format":1}')

    token = secrets.token_hex(32)
    private = Path("/tmp/gpu-workspace.token")
    stop = Path("/tmp/gpu-workspace.stop")
    if kind == "jupyter":
        os.environ["JUPYTER_TOKEN"] = token
        command = [
            "jupyter",
            "lab",
            "--no-browser",
            "--ip=127.0.0.1",
            "--port=8888",
            "--ServerApp.port_retries=0",
        ]
    else:
        os.environ["PASSWORD"] = token
        command = [
            "code-server",
            "--bind-addr",
            "127.0.0.1:8888",
            "--auth",
            "password",
            "--disable-telemetry",
            "--disable-update-check",
            str(root),
        ]

    signal.signal(signal.SIGTERM, lambda *_: stop.touch())
    # Both applications may log login URLs. Keep their output out of job logs.
    with subprocess.Popen(
        command, cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ) as child:
        try:
            private.touch(mode=0o600, exist_ok=False)
            private.write_text(token)
            while child.poll() is None:
                if stop.exists():
                    child.terminate()
                    child.wait(timeout=20)
                    return 0
                time.sleep(1)
            print("Workspace server exited", child.returncode)
            return child.returncode
        finally:
            private.unlink(missing_ok=True)
            if child.poll() is None:
                child.kill()


if __name__ == "__main__":
    sys.exit(serve(*sys.argv[1:]))
