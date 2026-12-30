"""Runs hub Jobs on the lab's GPU nodes, one pod per attempt.

The pod fetches the Job's inputs and uploads its folder through the hub with the
same code a friend's PC uses (gpu_pool_cli.py), so a node needs no shared
storage. Pods use the gpu-* priority classes: work outside the hub, such as the
LLM server, can evict one, and the hub then queues the Job again.
"""

from __future__ import annotations

import datetime
import http.client
import json
import os
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

if TYPE_CHECKING:
    from hub import Hub

SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")
NAMESPACE = os.environ.get("NAMESPACE", "gpu-hub")
HUB_URL = os.environ.get("INTERNAL_URL", "http://gpu-hub.gpu-hub:8080")
HELPER_IMAGE = os.environ.get("HELPER_IMAGE", "")
CLASSES = ("gpu-low", "gpu-normal", "gpu-high")
# The value of each class (gitops/platform/gpu-priorities.yaml).
CLASS_VALUES = (-100, -50, -10)
POLL_SECONDS = 5
LEASE_PORT = 17881
RUN_TIMEOUT = "ran longer than its max hours"
START_SECONDS = 15 * 60
UNSCHEDULABLE_SECONDS = 90
GIB = 1024**3
UNITS = {"Ki": 1024, "Mi": 1024**2, "Gi": GIB, "Ti": 1024 * GIB, "k": 1e3, "M": 1e6}
UNITS |= {"G": 1e9, "m": 1e-3}


def quantity(value: str) -> float:
    for suffix, factor in UNITS.items():
        if value.endswith(suffix):
            return float(value.removesuffix(suffix)) * factor
    return float(value)


def outside_rank(priority: int) -> int:
    """The scheduler rank a pod's priority stands for; 3 cannot be displaced."""
    return sum(priority > value for value in CLASS_VALUES)


def pod_gpus(pod: dict[str, Any]) -> int:
    return sum(
        int(item.get("resources", {}).get("requests", {}).get("nvidia.com/gpu", 0))
        for item in pod["spec"]["containers"]
    )


def node_report(node: dict[str, Any], pods: list[dict[str, Any]]) -> dict[str, Any]:
    """What the hub should know about a node; `pods` are the node's."""
    ready = any(
        item["type"] == "Ready" and item["status"] == "True"
        for item in node["status"].get("conditions", [])
    )
    free = quantity(node["status"].get("allocatable", {}).get("memory", "0"))
    outside: int | None = None
    for pod in pods:
        if (
            pod["metadata"]["namespace"] == NAMESPACE
            and "hub-job" in pod["metadata"].get("labels", {})
        ) or pod["status"].get("phase") in ("Succeeded", "Failed"):
            continue
        priority = pod["spec"].get("priority", 0)
        holds = pod_gpus(pod) > 0
        if holds:
            outside = max(outside or 0, outside_rank(priority))
        # A Job that displaces low GPU work gets its memory too.
        if not (holds and outside_rank(priority) == 0):
            free -= sum(
                quantity(
                    item.get("resources", {}).get("requests", {}).get("memory", "0")
                )
                for item in pod["spec"]["containers"]
            )
    has_gpu = int(node["status"].get("allocatable", {}).get("nvidia.com/gpu", 0)) > 0
    return {
        "online": ready and has_gpu,
        "paused": "paused" if node["spec"].get("unschedulable") else "",
        # Leave room for the pod's file helper.
        "memory_gib": max(0.0, round(free / GIB - 0.3, 2)),
        "outside": outside,
    }


def pod_name(row: Any) -> str:
    # KubePodStuckPending ignores gpu-run-*.
    return f"gpu-run-hub-{row['id']}-{row['attempt']}"


def pod_manifest(row: Any, spec: dict[str, Any]) -> dict[str, Any]:
    confined = {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
    }
    folder = f"/work/jobs/{spec['id']}"
    memory = f"{int(spec['memory_gib'] * 1024)}Mi"
    helper = {
        "image": HELPER_IMAGE,
        "env": [
            {"name": "GPU_POOL_URL", "value": HUB_URL},
            {"name": "JOB_TOKEN", "value": spec["token"]},
            {"name": "JOB_ID", "value": spec["id"]},
            {"name": "JOB_INPUTS", "value": json.dumps(spec["inputs"])},
        ],
        "securityContext": {**confined, "readOnlyRootFilesystem": True},
        "resources": {
            "requests": {"cpu": "50m", "memory": "128Mi"},
            "limits": {"cpu": "1", "memory": "128Mi"},
        },
        "volumeMounts": [
            {"name": "work", "mountPath": "/work"},
            {"name": "code", "mountPath": "/app", "readOnly": True},
        ],
    }
    env = {
        "HOME": "/tmp",
        "NVIDIA_VISIBLE_DEVICES": "all",
        "NVIDIA_DRIVER_CAPABILITIES": "compute,utility",
        **spec["env"],
        "JOB_ID": spec["id"],
        "JOB_DIR": folder,
    }
    command = ["python", "-u", "/app/gpu_pool_cli.py"]
    main: dict[str, Any] = {
        "name": "job",
        "image": spec["image"],
        "workingDir": "/work",
        # Probe the trusted sidecar. Kubelet terminates the main container
        # locally on loss of permission, even when the API is unreachable.
        "livenessProbe": {
            "httpGet": {"path": "/lease", "port": LEASE_PORT},
            "periodSeconds": 3,
            "failureThreshold": 2,
            "terminationGracePeriodSeconds": 30,
        },
        # A literal $(NAME) in someone's command must stay as it is.
        "env": [
            {"name": name, "value": value.replace("$(", "$$(")}
            for name, value in env.items()
        ],
        "securityContext": confined,
        "resources": {
            "requests": {"cpu": "250m", "memory": memory, "nvidia.com/gpu": "1"},
            "limits": {
                "cpu": str(spec["cpus"]),
                "memory": memory,
                "nvidia.com/gpu": "1",
            },
        },
        "volumeMounts": [
            {"name": "work", "mountPath": "/work"},
            {"name": "tmp", "mountPath": "/tmp"},
            {"name": "shm", "mountPath": "/dev/shm"},
        ],
    }
    if spec["command"]:
        main["command"] = [word.replace("$(", "$$(") for word in spec["command"]]
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": pod_name(row), "labels": {"hub-job": spec["id"]}},
        "spec": {
            "restartPolicy": "Never",
            "priorityClassName": CLASSES[row["level"]],
            "nodeSelector": {"kubernetes.io/hostname": row["machine"]},
            "tolerations": [
                {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"}
            ],
            "runtimeClassName": "nvidia",
            # Hard backstop. The lease timer starts when the workload runs.
            "activeDeadlineSeconds": START_SECONDS
            + int(spec["max_hours"] * 3600)
            + 120,
            # The Job's 30 seconds to save, then the upload of what it saved.
            "terminationGracePeriodSeconds": 120,
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 1000,
                "runAsGroup": 1000,
                "fsGroup": 1000,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "initContainers": [
                {**helper, "name": "fetch", "command": [*command, "_fetch"]},
                {
                    **helper,
                    "name": "lease",
                    "command": [*command, "_lease"],
                    "restartPolicy": "Always",
                    "startupProbe": {
                        "httpGet": {"path": "/lease", "port": LEASE_PORT},
                        "periodSeconds": 2,
                        "failureThreshold": 30,
                    },
                },
                # Runs beside the Job and ends after it.
                {
                    **helper,
                    "name": "upload",
                    "command": [*command, "_upload"],
                    "restartPolicy": "Always",
                },
            ],
            "containers": [main],
            "volumes": [
                {"name": "work", "emptyDir": {"sizeLimit": "50Gi"}},
                {"name": "tmp", "emptyDir": {"sizeLimit": "20Gi"}},
                {"name": "shm", "emptyDir": {"medium": "Memory", "sizeLimit": "1Gi"}},
                {"name": "code", "configMap": {"name": "gpu-hub-helper"}},
            ],
        },
    }


class Kubernetes:
    def __init__(self) -> None:
        self.url = "https://kubernetes.default.svc"
        self.context = ssl.create_default_context(
            cafile=str(SERVICE_ACCOUNT / "ca.crt")
        )

    def open(
        self, method: str, path: str, body: Any = None, timeout: float = 15
    ) -> Any:
        token = (SERVICE_ACCOUNT / "token").read_text().strip()
        request = urllib.request.Request(
            self.url + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
        )
        return urllib.request.urlopen(request, timeout=timeout, context=self.context)

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        with self.open(method, path, body) as response:
            return json.load(response)


class Cluster:
    def __init__(self, hub: Hub, api: Any = None) -> None:
        self.hub = hub
        self.api = api or Kubernetes()
        self.followers: dict[str, threading.Thread] = {}
        self.pods = f"/api/v1/namespaces/{NAMESPACE}/pods"

    def run(self) -> None:
        while True:
            for task in (self.report_nodes, self.reconcile):
                try:
                    task()
                except Exception as error:  # noqa: BLE001 - keep the other loop alive
                    print(f"{task.__name__}: {error!r}", file=sys.stderr, flush=True)
            time.sleep(POLL_SECONDS)

    def report_nodes(self) -> None:
        for row in self.hub.all("select name from machines where kind='cluster'"):
            name = row["name"]
            try:
                node = self.api.call("GET", f"/api/v1/nodes/{name}")
                query = urlencode({"fieldSelector": f"spec.nodeName={name}"})
                pods = self.api.call("GET", f"/api/v1/pods?{query}")["items"]
                report = node_report(node, pods)
            except (OSError, ValueError, KeyError, http.client.HTTPException) as error:
                print(f"node {name}: {error!r}", file=sys.stderr, flush=True)
                continue
            if not report["online"]:
                continue
            with self.hub.change() as db:
                db.execute(
                    "update machines set last_seen=?, paused=?, memory_gib=?, "
                    "outside=? where name=? and kind='cluster'",
                    (
                        self.hub.clock(),
                        report["paused"],
                        report["memory_gib"],
                        report["outside"],
                        name,
                    ),
                )

    def reconcile(self) -> None:
        selector = urlencode({"labelSelector": "hub-job"})
        pods = {
            pod["metadata"]["name"]: pod
            for pod in self.api.call("GET", f"{self.pods}?{selector}")["items"]
        }
        wanted = set()
        healthy = True
        for row in self.hub.all(
            "select jobs.* from jobs join machines on machines.name=jobs.machine "
            "where state in ('starting', 'running') and kind='cluster'"
        ):
            name = pod_name(row)
            wanted.add(name)
            try:
                self.step(row, name, pods.get(name))
            except (OSError, KeyError, ValueError, http.client.HTTPException) as error:
                healthy = False
                print(f"pod {name}: {error!r}", file=sys.stderr, flush=True)
        for name, pod in pods.items():
            if name not in wanted:
                self.delete(pod)
        for name in set(self.followers) - wanted:
            self.followers.pop(name)
        if healthy:
            self.hub.last_reconcile = time.monotonic()

    def step(self, row: Any, name: str, pod: dict[str, Any] | None) -> None:
        job, attempt = row["id"], row["attempt"]
        if pod is None:
            if row["stopping"] or row["state"] == "running":
                self.hub.finish(job, attempt, None, True, row["stopping"] or "evicted")
            else:
                self.create(row)
            return
        status = pod["status"]
        states = {
            item["name"]: item.get("state", {})
            for item in status.get("containerStatuses") or []
        }
        main = states.get("job", {})
        # Once started let the liveness probe grant the application 30s to
        # exit. Deleting the whole pod would consume the uploader's grace.
        if row["stopping"] and "running" not in main and "terminated" not in main:
            self.delete(pod)
        if "running" in main or "terminated" in main:
            image_id = next(
                (
                    item.get("imageID")
                    for item in status.get("containerStatuses") or []
                    if item["name"] == "job"
                ),
                None,
            )
            self.hub.running(job, attempt, image_id)
            if row["running_at"] is None:
                started = main.get("running", main.get("terminated", {})).get(
                    "startedAt"
                )
                if started:
                    stamp = datetime.datetime.fromisoformat(started).timestamp()
                    with self.hub.change() as db:
                        db.execute(
                            "update jobs set running_at=min(running_at,?) where id=? and attempt=?",
                            (stamp, job, attempt),
                        )
            self.follow(job, name)
        if status.get("phase") in ("Succeeded", "Failed"):
            follower = self.followers.pop(name, None)
            if follower:
                follower.join(20)
            self.finish(row, status, main.get("terminated"))
            self.delete(pod)
        elif "running" not in main and "terminated" not in main and not row["stopping"]:
            self.check_start(row, status, pod)

    def finish(self, row: Any, status: dict[str, Any], ended: Any) -> None:
        disrupted = any(
            item["type"] == "DisruptionTarget" and item["status"] == "True"
            for item in status.get("conditions") or []
        )
        reason = (ended or {}).get("reason", "") or status.get("reason", "")
        code = (ended or {}).get("exitCode")
        timed_out = (
            status.get("reason") == "DeadlineExceeded" or row["reason"] == RUN_TIMEOUT
        )
        if ended and ended.get("startedAt") and ended.get("finishedAt"):
            runtime = datetime.datetime.fromisoformat(
                ended["finishedAt"]
            ) - datetime.datetime.fromisoformat(ended["startedAt"])
            timed_out = runtime.total_seconds() > row["max_hours"] * 3600
        if timed_out:
            reason = RUN_TIMEOUT
            code = 124
        elif reason == "OOMKilled":
            reason = "needed more memory than it asked for"
        elif reason in ("Completed", "Error"):
            reason = ""
        self.hub.finish(
            row["id"],
            row["attempt"],
            code,
            interrupted=disrupted and not timed_out,
            reason=reason,
            # The inputs could not be fetched.
            start_failed=ended is None and not disrupted and not timed_out,
        )

    def check_start(self, row: Any, status: dict[str, Any], pod: Any) -> None:
        waited = self.hub.clock() - (row["assigned"] or 0)
        stuck = any(
            item["type"] == "PodScheduled" and item["status"] == "False"
            for item in status.get("conditions") or []
        )
        pulls = [
            item["state"]["waiting"]
            for item in status.get("containerStatuses") or []
            if item.get("state", {}).get("waiting", {}).get("reason")
            in ("ErrImagePull", "ImagePullBackOff", "InvalidImageName")
        ]
        if stuck and waited > UNSCHEDULABLE_SECONDS:
            reason = "no room on the machine"
        elif pulls and waited > UNSCHEDULABLE_SECONDS:
            reason = f"image: {pulls[0].get('message', pulls[0]['reason'])}"
        elif waited > START_SECONDS and row["state"] == "starting":
            reason = "took too long to start"
        else:
            return
        self.delete(pod)
        self.hub.finish(row["id"], row["attempt"], None, False, reason, True)

    def create(self, row: Any) -> None:
        try:
            self.api.call("POST", self.pods, pod_manifest(row, self.hub.spec(row)))
        except urllib.error.HTTPError as error:
            if error.code == 409:
                return
            detail = error.read(2000).decode(errors="replace")
            print(f"create {row['id']}: {detail}", file=sys.stderr, flush=True)
            if error.code in (400, 403, 422):
                self.hub.finish(
                    row["id"], row["attempt"], None, False, "the cluster refused it"
                )
            else:
                raise

    def delete(self, pod: dict[str, Any]) -> None:
        if pod["metadata"].get("deletionTimestamp"):
            return
        try:
            self.api.call("DELETE", f"{self.pods}/{pod['metadata']['name']}")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise

    def follow(self, job: str, name: str) -> None:
        if name in self.followers and self.followers[name].is_alive():
            return
        thread = threading.Thread(target=self._follow, args=(job, name), daemon=True)
        self.followers[name] = thread
        thread.start()

    def _follow(self, job: str, name: str) -> None:
        # Request timestamped records. Kubernetes accepts sinceTime with
        # second precision. Replay that second and discard earlier records.
        cursor = "log:" + name
        saved = self.hub.one("select value from meta where key=?", cursor)
        stamp, count = json.loads(saved["value"]) if saved else ("", 0)
        options = {"container": "job", "follow": "true", "timestamps": "true"}
        if stamp:
            options["sinceTime"] = stamp[:19] + "Z"
        seen = 0
        previous = ""
        try:
            with self.api.open(
                "GET", f"{self.pods}/{name}/log?{urlencode(options)}", timeout=60
            ) as response:
                while line := response.readline(65536):
                    first, _, data = line.partition(b" ")
                    # Long lines continue without a timestamp.
                    if first[4:5] == b"-" and first.endswith(b"Z"):
                        current = first.decode("ascii")
                        seen = seen + 1 if current == previous else 1
                        previous = current
                    else:
                        current = previous
                        seen += 1
                        data = line
                    if (current, seen) <= (stamp, count):
                        continue
                    with self.hub.change() as db:
                        active = self.hub.one(
                            "select * from jobs where id=? and state in ('starting','running')",
                            job,
                        )
                        if not active or pod_name(active) != name:
                            return
                        self.hub.write_log(job, None, data)
                        db.execute(
                            "insert or replace into meta values (?,?)",
                            (cursor, json.dumps([current, seen])),
                        )
        except (OSError, http.client.HTTPException) as error:
            print(f"log of {job}: {error!r}", file=sys.stderr, flush=True)
