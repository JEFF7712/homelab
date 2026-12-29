"""Run one command on whichever cluster GPU frees up first.

Submits a Kubernetes Job that asks for a whole `nvidia.com/gpu`. The scheduler
keeps it Pending until a GPU node has the GPU and the memory free, so
submitting is queueing. A Job of higher priority interrupts a lower one, which
goes back in the queue and starts again. Follows the logs and exits with the command's own
status; interrupting stops the following, not the Job. See
docs/runbooks/gpu-jobs.md.
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import subprocess
import sys
import time
from typing import Any

# Jobs may run on Sam's PC, which has 12 GB of GPU memory and is tainted, only
# if it can mount their claims and pull their image (docs/runbooks/sams-pc.md).
PORTABLE_CLAIMS = {"pool"}
PRIVATE_IMAGES = "registry.rupan.dev/apps/"
GPU_MEMORY_LABEL = "homelab.rupan.dev/gpu-memory-gib"
SMALL_GPU_GIB = 4
# gitops/platform/gpu-priorities.yaml
PRIORITIES = ("low", "normal", "high")
# Time to save work between SIGTERM and SIGKILL. A pause on Sam's PC waits for
# it, so keep it short (scripts/gpu_node/gpu_pool_guard.py).
GRACE_SECONDS = 30


def new_name() -> str:
    # KubePodStuckPending ignores this prefix: waiting is normal here.
    return "gpu-run-" + "".join(secrets.choice("bcdfghjklmnpqrstvwxz") for _ in "12345")


def job_dir(args: argparse.Namespace) -> dict[str, str]:
    """A folder on the pool share that is the same every time the Job starts."""
    shared = [path for claim, path in args.pvc if claim in PORTABLE_CLAIMS]
    return {"JOB_DIR": f"{shared[0]}/jobs/{args.name}"} if shared else {}


def prefer(weight: int, **expression: Any) -> dict[str, Any]:
    return {"weight": weight, "preference": {"matchExpressions": [expression]}}


def fits_guest_node(args: argparse.Namespace) -> bool:
    claims = {claim for claim, _ in args.pvc}
    return claims <= PORTABLE_CLAIMS and not args.image.startswith(PRIVATE_IMAGES)


def job(args: argparse.Namespace) -> dict[str, Any]:
    volumes: list[dict[str, Any]] = [{"name": "tmp", "emptyDir": {}}]
    mounts = [{"name": "tmp", "mountPath": "/tmp"}]
    for index, (claim, path) in enumerate(args.pvc):
        name = f"pvc-{index}"
        volumes.append({"name": name, "persistentVolumeClaim": {"claimName": claim}})
        mounts.append({"name": name, "mountPath": path})
    env = {
        "HOME": "/tmp",
        "NVIDIA_VISIBLE_DEVICES": "all",
        "NVIDIA_DRIVER_CAPABILITIES": "compute,utility",
        "JOB_NAME": args.name,
        **job_dir(args),
        **dict(args.env),
    }
    container: dict[str, Any] = {
        "name": "job",
        "image": args.image,
        "env": [{"name": name, "value": value} for name, value in env.items()],
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {
                "cpu": "250m",
                "memory": args.memory,
                "nvidia.com/gpu": "1",
            },
            "limits": {
                "cpu": args.cpu,
                "memory": args.memory,
                "nvidia.com/gpu": "1",
            },
        },
        "volumeMounts": mounts,
    }
    if args.command:
        container["command"] = args.command
    placement: dict[str, Any] = {}
    if args.gpu_memory > SMALL_GPU_GIB:
        # Only GPUs larger than that carry the label.
        larger = {
            "key": GPU_MEMORY_LABEL,
            "operator": "Gt",
            "values": [str(args.gpu_memory - 1)],
        }
        placement["requiredDuringSchedulingIgnoredDuringExecution"] = {
            "nodeSelectorTerms": [{"matchExpressions": [larger]}]
        }
    tolerations = (
        [{"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}]
        if fits_guest_node(args)
        else []
    )
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": args.name, "labels": {"app": "gpu-run"}},
        "spec": {
            "backoffLimit": 0,
            # Making room for a higher priority, a pause on Sam's PC, a drain:
            # not the Job's fault, so it goes back in the queue. Anything else
            # fails it at once.
            "podFailurePolicy": {
                "rules": [
                    {
                        "action": "Ignore",
                        "onPodConditions": [{"type": "DisruptionTarget"}],
                    }
                ]
            },
            "ttlSecondsAfterFinished": 86400,
            "template": {
                "metadata": {"labels": {"app": "gpu-run"}},
                "spec": {
                    "restartPolicy": "Never",
                    "priorityClassName": f"gpu-{args.priority}",
                    "terminationGracePeriodSeconds": GRACE_SECONDS,
                    # On the pod, not the Job, so time in the queue is free.
                    "activeDeadlineSeconds": int(args.max_hours * 3600),
                    "runtimeClassName": "nvidia",
                    "nodeSelector": {"nvidia.com/gpu.present": "true"},
                    # The smallest card that fits: homelab-05, then homelab-04,
                    # which alone has the memory for the LLM server, then the
                    # labelled larger one.
                    "affinity": {
                        "nodeAffinity": {
                            **placement,
                            "preferredDuringSchedulingIgnoredDuringExecution": [
                                prefer(
                                    50, key=GPU_MEMORY_LABEL, operator="DoesNotExist"
                                ),
                                prefer(
                                    50,
                                    key="kubernetes.io/hostname",
                                    operator="In",
                                    values=["homelab-05"],
                                ),
                            ],
                        }
                    },
                    "tolerations": tolerations,
                    "automountServiceAccountToken": False,
                    "enableServiceLinks": False,
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 1000,
                        "runAsGroup": 1000,
                        "fsGroup": 1000,
                        "fsGroupChangePolicy": "OnRootMismatch",
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "containers": [container],
                    "volumes": volumes,
                },
            },
        },
    }


def kubectl(namespace: str, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(
        ["kubectl", "-n", namespace, *args],
        input=stdin,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    ).stdout


def latest_pod(namespace: str, name: str) -> dict[str, Any]:
    """The Job's current pod; an interrupted Job gets a new one each time."""
    selector = f"batch.kubernetes.io/job-name={name}"
    pods = json.loads(kubectl(namespace, "get", "pods", "-l", selector, "-o", "json"))
    return max(
        pods["items"],
        key=lambda pod: pod["metadata"]["creationTimestamp"],
        default={},
    )


def outcome(namespace: str, name: str) -> dict[str, str]:
    """The Job's final condition, or {} while it is queued or running."""
    status = json.loads(kubectl(namespace, "get", "job", name, "-o", "json"))["status"]
    for condition in status.get("conditions") or []:
        if condition["status"] == "True" and condition["type"] in (
            "Complete",
            "Failed",
        ):
            return condition
    return {}


def container_state(status: dict[str, Any]) -> dict[str, Any]:
    states = status.get("containerStatuses") or [{}]
    return states[0].get("state") or {}


def waiting_for(status: dict[str, Any]) -> str:
    waiting = container_state(status).get("waiting")
    if waiting:
        return f"{waiting.get('reason', '')} {waiting.get('message', '')}".strip()
    for condition in status.get("conditions") or []:
        if condition["type"] == "PodScheduled" and condition["status"] == "False":
            return f"queued: {condition.get('message', '')}"
    return status.get("phase", "starting")


def without_pod(namespace: str, name: str) -> str:
    """Why a Job has no pod yet."""
    selector = f"involvedObject.name={name},reason=FailedCreate"
    events = json.loads(
        kubectl(namespace, "get", "events", "--field-selector", selector, "-o", "json")
    )["items"]
    return f"no pod yet: {events[-1]['message']}" if events else "creating the pod"


def follow(namespace: str, name: str) -> int:
    """Print the output of every attempt; raises when the Job is deleted."""
    shown = ""
    logged: set[str] = set()
    while True:
        ended = outcome(namespace, name)
        pod = latest_pod(namespace, name)
        pod_name = pod.get("metadata", {}).get("name", "")
        status = pod.get("status", {})
        state = container_state(status)
        if pod_name not in logged and ("running" in state or "terminated" in state):
            if logged:
                print("started again", file=sys.stderr)
            logged.add(pod_name)
            subprocess.run(
                ["kubectl", "-n", namespace, "logs", "-f", pod_name], check=False
            )
            continue
        if ended:
            break
        if pod_name not in logged:
            reason = waiting_for(status) if status else without_pod(namespace, name)
            if logged:
                reason = f"interrupted, back in the queue: {reason}"
            if reason != shown:
                print(reason, file=sys.stderr)
                shown = reason
        time.sleep(3)
    if ended["type"] == "Complete":
        return 0
    terminated = state.get("terminated") or {}
    reason = status.get("reason") or terminated.get("reason") or ended.get("message")
    code = terminated.get("exitCode") or 1
    print(f"{name} failed: {reason}, exit {code}", file=sys.stderr)
    return code


def pair(separator: str, value: str) -> tuple[str, str]:
    left, found, right = value.partition(separator)
    if not (left and found and right):
        raise argparse.ArgumentTypeError(f"expected A{separator}B, got {value!r}")
    return left, right


def quantity(value: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]*(Mi|Gi)", value):
        raise argparse.ArgumentTypeError(f"expected e.g. 512Mi or 2Gi, got {value!r}")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="just gpu-run", description=__doc__)
    parser.add_argument("--memory", type=quantity, default="2Gi")
    parser.add_argument("--cpu", default="2", help="CPU limit")
    parser.add_argument(
        "--gpu-memory",
        type=int,
        default=0,
        metavar="GIB",
        help="wait for a GPU with at least this much memory",
    )
    parser.add_argument("--max-hours", type=float, default=6, help="once started")
    parser.add_argument(
        "--priority",
        choices=PRIORITIES,
        default="normal",
        help="a higher one interrupts a lower one, which starts again later",
    )
    parser.add_argument("--name", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--namespace", default="inference")
    parser.add_argument(
        "--env",
        action="append",
        default=[],
        type=lambda value: pair("=", value),
        metavar="NAME=VALUE",
    )
    parser.add_argument(
        "--pvc",
        action="append",
        default=[],
        type=lambda value: pair(":", value),
        metavar="CLAIM:/PATH",
        help="mount a claim from the namespace",
    )
    parser.add_argument("--detach", action="store_true", help="submit and return")
    parser.add_argument("image")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    args.name = args.name or new_name()
    if args.command[:1] == ["--"]:
        args.command = args.command[1:]
    if args.gpu_memory > SMALL_GPU_GIB and not fits_guest_node(args):
        parser.error("only Sam's PC has that much, and it cannot run this Job")

    try:
        created = kubectl(
            args.namespace,
            "create",
            "-f",
            "-",
            "-o",
            "json",
            stdin=json.dumps(job(args)),
        )
    except subprocess.CalledProcessError as error:
        return error.returncode
    name = json.loads(created)["metadata"]["name"]
    print(
        f"submitted {name}\n"
        f"  logs:   kubectl -n {args.namespace} logs -f job/{name}\n"
        f"  cancel: kubectl -n {args.namespace} delete job {name}",
        file=sys.stderr,
    )
    if args.detach:
        return 0
    try:
        return follow(args.namespace, name)
    except subprocess.CalledProcessError as error:
        return error.returncode
    except KeyboardInterrupt:
        print(f"\n{name} is still queued or running", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
