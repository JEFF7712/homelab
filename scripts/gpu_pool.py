"""Submit and manage Jobs on the shared cluster GPUs from any machine with
kubectl.

  gpu_pool.py status                       GPUs, who holds them, your Jobs
  gpu_pool.py run [options] IMAGE -- CMD   queue a Job (options of gpu_run.py)
  gpu_pool.py logs JOB                     output so far
  gpu_pool.py wait JOB                     follow a Job, exit with its status
  gpu_pool.py cancel JOB                   stop a Job or take it off the queue
  gpu_pool.py put LOCAL_DIR REMOTE_DIR     upload a directory's contents
  gpu_pool.py get REMOTE_DIR LOCAL_DIR     download a directory's contents
  gpu_pool.py ls [REMOTE_DIR]              list files
  gpu_pool.py rm REMOTE_PATH               delete files

Remote paths are relative to /work, which every Job mounts and which outlives
it. $JOB_DIR is a folder there that a Job finds again if it is interrupted. GPU_POOL_NAMESPACE selects another namespace that has the same inbox. See
docs/runbooks/gpu-jobs.md.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Any

if __package__:
    from scripts import gpu_run
else:
    import gpu_run  # type: ignore[no-redef]

GPU = "nvidia.com/gpu"


def remote_path(value: str) -> str:
    path = PurePosixPath("/work") / value
    if ".." in path.parts or not path.is_relative_to("/work"):
        raise argparse.ArgumentTypeError(f"{value!r} is outside /work")
    return str(path)


def pod_gpus(pod: dict[str, Any]) -> int:
    return sum(
        int(container.get("resources", {}).get("requests", {}).get(GPU, 0))
        for container in pod["spec"]["containers"]
    )


def gpu_lines(nodes: list[dict[str, Any]], pods: list[dict[str, Any]]) -> list[str]:
    lines = []
    for node in nodes:
        name = node["metadata"]["name"]
        total = int(node["status"].get("allocatable", {}).get(GPU, 0))
        if not total:
            continue
        ready = any(
            condition["type"] == "Ready" and condition["status"] == "True"
            for condition in node["status"].get("conditions", [])
        )
        holders = [
            f"{pod['metadata']['namespace']}/{pod['metadata']['name']}"
            f" ({pod['spec'].get('priorityClassName', 'service')})"
            for pod in pods
            if pod["spec"].get("nodeName") == name
            and pod["status"].get("phase") not in ("Succeeded", "Failed")
            and pod_gpus(pod)
        ]
        if not ready:
            state = "offline"
        elif node["spec"].get("unschedulable"):
            state = "paused"
        else:
            state = "busy" if len(holders) >= total else "free"
        labels = node["metadata"].get("labels", {})
        memory = labels.get(gpu_run.GPU_MEMORY_LABEL, gpu_run.SMALL_GPU_GIB)
        lines.append("  ".join([name, f"{memory} GB", state, *holders]))
    return lines


def job_state(job: dict[str, Any]) -> str:
    status = job.get("status", {})
    for condition in status.get("conditions") or []:
        if condition["status"] == "True" and condition["type"] in (
            "Complete",
            "Failed",
        ):
            return "done" if condition["type"] == "Complete" else "failed"
    # `active` counts Pending pods too; `ready` only started ones.
    return "running" if status.get("ready") else "queued"


def items(*args: str) -> list[dict[str, Any]]:
    output = subprocess.run(
        ["kubectl", "get", *args, "-o", "json"],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout
    return json.loads(output)["items"]


def show_status(namespace: str) -> int:
    print("GPUs")
    for line in gpu_lines(items("nodes"), items("pods", "-A")):
        print(f"  {line}")
    print(f"Jobs in {namespace}")
    jobs = items("jobs", "-n", namespace)
    for job in sorted(jobs, key=lambda job: job["metadata"]["creationTimestamp"]):
        meta = job["metadata"]
        spec = job["spec"]["template"]["spec"]
        priority = spec.get("priorityClassName", "").removeprefix("gpu-")
        columns = (
            meta["name"],
            job_state(job),
            priority,
            meta["creationTimestamp"],
            spec["containers"][0]["image"],
        )
        print("  " + "  ".join(columns))
    return 0


def inbox(namespace: str, *command: str, stdin: bool = False) -> list[str]:
    flags = ["-i"] if stdin else []
    return ["kubectl", "-n", namespace, "exec", *flags, "deploy/inbox", "--", *command]


def pipe(source: list[str], sink: list[str]) -> int:
    with subprocess.Popen(source, stdout=subprocess.PIPE) as producer:
        consumer = subprocess.run(sink, stdin=producer.stdout, check=False)
        assert producer.stdout is not None
        producer.stdout.close()
    return producer.returncode or consumer.returncode


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    namespace = os.environ.get("GPU_POOL_NAMESPACE", "gpu-sam")
    if argv[:1] == ["run"]:
        # Before argparse, which would swallow the "--" ahead of the command.
        name = gpu_run.new_name()
        if argv[1:2] not in (["-h"], ["--help"]):
            made = subprocess.run(
                inbox(namespace, "mkdir", "-p", f"/work/jobs/{name}"), check=False
            )
            if made.returncode:
                return made.returncode
        shared = ["--namespace", namespace, "--pvc", "pool:/work", "--name", name]
        return gpu_run.main([*shared, *argv[1:]])
    parser = argparse.ArgumentParser(
        prog="gpu_pool.py",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    commands.add_parser("run", help="see run --help")
    for action in ("logs", "wait", "cancel"):
        commands.add_parser(action).add_argument("job")
    put = commands.add_parser("put")
    put.add_argument("local", type=Path)
    put.add_argument("remote", type=remote_path)
    get = commands.add_parser("get")
    get.add_argument("remote", type=remote_path)
    get.add_argument("local", type=Path)
    commands.add_parser("ls").add_argument(
        "remote", type=remote_path, nargs="?", default="/work"
    )
    commands.add_parser("rm").add_argument("remote", type=remote_path)
    args = parser.parse_args(argv)

    kubectl = ["kubectl", "-n", namespace]
    try:
        if args.action == "status":
            return show_status(namespace)
        if args.action == "wait":
            return gpu_run.follow(namespace, args.job)
    except subprocess.CalledProcessError as error:
        return error.returncode
    if args.action == "logs":
        command = [*kubectl, "logs", f"job/{args.job}"]
    elif args.action == "cancel":
        command = [*kubectl, "delete", "job", args.job]
    elif args.action == "ls":
        command = inbox(namespace, "ls", "-lh", args.remote)
    elif args.action == "rm":
        if args.remote == "/work":
            parser.error("name a path inside /work to delete")
        command = inbox(namespace, "rm", "-rf", "--", args.remote)
    elif args.action == "put":
        if not args.local.is_dir():
            parser.error(f"{args.local} is not a directory")
        unpack = 'mkdir -p "$1" && tar -C "$1" -xf -'
        return pipe(
            ["tar", "-C", str(args.local), "-cf", "-", "."],
            inbox(namespace, "sh", "-c", unpack, "sh", args.remote, stdin=True),
        )
    else:
        args.local.mkdir(parents=True, exist_ok=True)
        return pipe(
            inbox(namespace, "tar", "-C", args.remote, "-cf", "-", "."),
            ["tar", "-C", str(args.local), "-xf", "-"],
        )
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
