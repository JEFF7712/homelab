"""Have the registry fetch an upstream image before a workload needs it.

Zot fetches a missing `upstream/**` digest on first use, but the first use is
slow for a large image and fails while upstream is down. A Recreate workload
stops its old pod first, so its image must be local before Flux applies the
change. This runs one short-lived pod that pulls the image with the node's own
registry credential and never starts its program, then prints the commit
trailer scripts/registry/ordering.py asks for.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from typing import Any

from .ordering import REFERENCE, TRAILER

NAMESPACE = "default"
CONTAINER = "prefetch"


def pod(repository: str, digest: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": f"registry-prefetch-{digest.removeprefix('sha256:')[:12]}",
            "namespace": NAMESPACE,
        },
        "spec": {
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 65534,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": CONTAINER,
                    "image": f"registry.rupan.dev/{repository}@{digest}",
                    # Always asks the registry, even when the node has the image.
                    "imagePullPolicy": "Always",
                    # Does not exist, so the pull completes and nothing runs.
                    "command": ["/registry-prefetch"],
                    "resources": {
                        "requests": {"cpu": "10m", "memory": "16Mi"},
                        "limits": {"memory": "64Mi"},
                    },
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                }
            ],
        },
    }


def pulled(status: Mapping[str, Any], digest: str) -> bool:
    """Whether the kubelet reports the container's image pulled by this digest."""
    return any(
        str(container.get("imageID", "")).endswith(digest)
        for container in status.get("containerStatuses") or []
    )


def waiting(status: Mapping[str, Any]) -> str:
    for container in status.get("containerStatuses") or []:
        state = (container.get("state") or {}).get("waiting") or {}
        if state:
            return f"{state.get('reason')}: {state.get('message', '')}"[:300]
    return str(status.get("phase", "no status"))


def kubectl(*args: str, stdin: str | None = None) -> str:
    return subprocess.run(
        [os.environ.get("KUBECTL", "kubectl"), "-n", NAMESPACE, *args],
        input=stdin,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def prefetch(repository: str, digest: str, timeout: float) -> str | None:
    """None once the image is pulled, else why it was not within `timeout`."""
    manifest = pod(repository, digest)
    name = manifest["metadata"]["name"]
    kubectl("delete", "pod", name, "--ignore-not-found")
    kubectl("create", "-f", "-", stdin=json.dumps(manifest))
    deadline = time.monotonic() + timeout
    try:
        while True:
            status = json.loads(kubectl("get", "pod", name, "-o", "json"))["status"]
            if pulled(status, digest):
                return None
            if time.monotonic() >= deadline:
                return waiting(status)
            time.sleep(3)
    finally:
        kubectl("delete", "pod", name, "--ignore-not-found", "--wait=false")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.registry.prefetch")
    parser.add_argument(
        "references",
        nargs="+",
        help="registry.rupan.dev/upstream/<registry>/<repository>@sha256:<digest>",
    )
    parser.add_argument("--timeout", type=float, default=3600)
    args = parser.parse_args(argv)
    targets = []
    for reference in args.references:
        match = REFERENCE.fullmatch(reference)
        if match is None:
            parser.error(f"not an upstream mirror digest reference: {reference}")
        targets.append((match[1], match[2]))
    failed = False
    for repository, digest in targets:
        reason = prefetch(repository, digest, args.timeout)
        if reason is None:
            print(f"{TRAILER}: {repository}@{digest}")
        else:
            failed = True
            print(f"{repository}@{digest} was not pulled: {reason}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
