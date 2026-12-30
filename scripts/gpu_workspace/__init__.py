"""Private, checkpointed interactive GPU workspaces for authorized lab operators."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
from pathlib import Path

from scripts import gpu_sdk as gpu

SERVER = Path(__file__).with_name("server.py").read_text()
PREFIX = ["python3", "-u", "-c", SERVER]
KUBE = ["kubectl", "-n", "gpu-hub"]
KINDS = ("jupyter", "code")


def launch(
    client: gpu.Client,
    kind: str,
    machine: str,
    image: str,
    *,
    hours: float = 1,
    memory: int = 2,
    resume: str | None = None,
) -> gpu.Job:
    if kind not in KINDS:
        raise ValueError("choose jupyter or code")
    inputs = []
    if resume:
        prior = client.job(resume).wait(0)
        if prior.read("workspace-info.json") != {"format": 1}:
            raise ValueError("unknown workspace format")
        inputs.append(prior.path)
    return client.submit(
        image,
        [*PREFIX, kind, resume or ""],
        machine=machine,
        inputs=inputs,
        max_hours=hours,
        memory_gib=memory,
    )


def _kubectl(*args: str) -> str:
    return subprocess.run(
        [*KUBE, *args], check=True, capture_output=True, text=True, timeout=30
    ).stdout.strip()


def pod_for(job: gpu.Job, wait: bool = False) -> str:
    while True:
        info = job.status()
        if info["state"] == "running":
            break
        if not wait or info["state"] in ("done", "failed", "canceled"):
            raise gpu.Error(f"{job.id} is {info['state']}")
        time.sleep(3)
    node = info["machine"]
    if node not in gpu.LAB_NODES or not any(
        m["name"] == node and m["kind"] == "cluster"
        for m in job.client.api.call("GET", "status")["machines"]
    ):
        raise gpu.Error("workspace must be on a lab cluster GPU")
    pod = f"gpu-run-hub-{job.id}-{int(info['attempt'])}"
    # Project just the identity and main command. Sidecars contain credentials.
    identity = _kubectl(
        "get",
        "pod",
        pod,
        "-o",
        'jsonpath={.metadata.labels.hub-job}{"\\n"}{.spec.nodeName}{"\\n"}{.spec.containers[?(@.name=="job")].command}',
    )
    job_id, machine, argv = identity.split("\n", 2)
    command = json.loads(argv)
    if (
        job_id != job.id
        or machine != node
        or command[:4] != PREFIX
        or len(command) != 6
        or command[4] not in KINDS
    ):
        raise gpu.Error("pod is not this client's workspace")
    return pod


def stop(job: gpu.Job) -> None:
    _kubectl(
        "exec",
        pod_for(job),
        "-c",
        "job",
        "--",
        "python3",
        "-c",
        "from pathlib import Path; Path('/tmp/gpu-workspace.stop').touch()",
    )
    job.wait(120)


def attach(job: gpu.Job, port: int) -> None:
    if not 1024 <= port <= 65535:
        raise ValueError("choose a port between 1024 and 65535")
    pod = pod_for(job, wait=True)
    token = _kubectl(
        "exec",
        pod,
        "-c",
        "job",
        "--",
        "python3",
        "-c",
        "import time\nfrom pathlib import Path\np=Path('/tmp/gpu-workspace.token')\n"
        "for _ in range(40):\n if p.exists() and p.stat().st_size==64: break\n time.sleep(.5)\n"
        "print(p.read_text())",
    )
    if not re.fullmatch("[a-f0-9]{64}", token):
        raise gpu.Error("workspace password unavailable")
    with tempfile.NamedTemporaryFile(mode="w") as password:
        password.write(token)
        password.flush()
        with subprocess.Popen(
            [
                *KUBE,
                "port-forward",
                "--address",
                "127.0.0.1",
                f"pod/{pod}",
                f"{port}:8888",
            ],
            stdout=subprocess.PIPE,
            text=True,
        ) as tunnel:
            try:
                assert tunnel.stdout
                if not tunnel.stdout.readline().startswith(
                    f"Forwarding from 127.0.0.1:{port} ->"
                ):
                    raise gpu.Error("could not establish private tunnel")
                print(
                    f"Open http://127.0.0.1:{port}/ and paste the password from {password.name}"
                )
                print("Ctrl-C detaches. Use stop to save and release this job.")
                for _ in tunnel.stdout:
                    pass
                if tunnel.wait():
                    raise gpu.Error(
                        "tunnel disconnected, check the job before reattaching"
                    )
            finally:
                if tunnel.poll() is None:
                    tunnel.terminate()
