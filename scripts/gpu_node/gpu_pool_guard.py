#!/usr/bin/env python3
"""Give the GPU back to the owner of a borrowed GPU pool node.

  gpu-pool pause    stop pool Jobs now and take no new ones
  gpu-pool resume   accept Jobs again
  gpu-pool status

`gpu-pool guard` is the service. It also pauses by itself while a Steam game
runs and resumes a few minutes after the last one closes. A pause cordons and
taints the node: Jobs get 30 seconds to save, then go back in the queue. If the
cluster is unreachable or a Job overstays, its container is stopped here, which
fails the Job. Standard library only; installed by scripts/gpu_node/install.sh, see docs/runbooks/sams-pc.md.
"""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

STATE = Path("/var/lib/homelab-gpu-guard")
MANUAL = STATE / "paused"
CURRENT = STATE / "current"
CONTAINERD = Path("/run/k3s/containerd/containerd.sock")
TOKEN = Path("/etc/homelab-gpu/pause-token")
CA = Path("/etc/homelab-gpu/cluster-ca.crt")
# The k3s agent's own load balancer for the API servers.
NODE_URL = "https://127.0.0.1:6444/api/v1/nodes/sam-pc"
SYSTEM_NAMESPACES = {"kube-system"}
POLL_SECONDS = 3
RESUME_AFTER_SECONDS = 300
# Longer than the 30 seconds a Job gets (GRACE_SECONDS in scripts/gpu_run.py).
EVICTION_SECONDS = 45
SWEEP_SECONDS = 60
PAUSED_TAINT = "homelab.rupan.dev/paused"


def game_running(proc: Path = Path("/proc")) -> bool:
    """Steam starts every game, native or Proton, under this wrapper."""
    for cmdline in proc.glob("[0-9]*/cmdline"):
        try:
            arguments = cmdline.read_bytes().split(b"\0")
        except OSError:
            continue
        if b"SteamLaunch" in arguments:
            return True
    return False


def pause_reason(manual: bool, game: bool, since_game: float) -> str:
    if manual:
        return "paused by hand"
    if game:
        return "paused: a game is running"
    if since_game < RESUME_AFTER_SECONDS:
        return "paused: a game just closed"
    return ""


def job_containers(listing: dict[str, Any]) -> list[str]:
    return [
        container["id"]
        for container in listing.get("containers") or []
        if container.get("labels", {}).get("io.kubernetes.pod.namespace")
        not in SYSTEM_NAMESPACES
    ]


def crictl(*args: str) -> str:
    return subprocess.run(
        ["k3s", "crictl", *args],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=60,
    ).stdout


def running_jobs() -> list[str]:
    if not CONTAINERD.exists():
        return []
    return job_containers(json.loads(crictl("ps", "-o", "json")))


def stop_jobs() -> None:
    running = running_jobs()
    if running:
        print(f"stopping {len(running)} Job container(s)", flush=True)
        crictl("stop", "--timeout", "5", *running)


def node_patch(node: dict[str, Any], paused: bool) -> dict[str, Any]:
    """Taints are one list, so send all of them, bound to the version read."""
    taints = [
        taint
        for taint in node["spec"].get("taints") or []
        if taint["key"] != PAUSED_TAINT
    ]
    if paused:
        taints.append({"key": PAUSED_TAINT, "effect": "NoExecute"})
    return {
        "metadata": {"resourceVersion": node["metadata"]["resourceVersion"]},
        "spec": {"unschedulable": paused, "taints": taints},
    }


def node_request(method: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    request = urllib.request.Request(
        NODE_URL,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {TOKEN.read_text().strip()}",
            "Content-Type": "application/merge-patch+json",
        },
    )
    context = ssl.create_default_context(cafile=str(CA))
    with urllib.request.urlopen(request, timeout=5, context=context) as response:
        return json.load(response)


def tell_cluster(paused: bool) -> None:
    node_request("PATCH", node_patch(node_request("GET"), paused))


def attempt(action: Any, *args: Any) -> bool:
    try:
        action(*args)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(f"{action.__name__}: {error}", file=sys.stderr, flush=True)
        return False
    return True


def guard() -> None:
    applied: bool | None = None
    shown: str | None = None
    last_game = float("-inf")
    sweep_at = 0.0
    while True:
        now = time.monotonic()
        game = game_running()
        if game:
            last_game = now
        reason = pause_reason(MANUAL.exists(), game, now - last_game)
        paused = bool(reason)
        if reason != shown:
            CURRENT.write_text(reason)
            print(reason or "accepting Jobs", flush=True)
            if paused and not shown:
                sweep_at = now + EVICTION_SECONDS
            shown = reason
        if applied != paused and attempt(tell_cluster, paused):
            applied = paused
        # The eviction normally empties the node; asking containerd is slow, so
        # look for stragglers only now and then.
        if paused and (applied is not True or now >= sweep_at):
            attempt(stop_jobs)
            sweep_at = now + SWEEP_SECONDS
        time.sleep(POLL_SECONDS)


def wait_until_stopped() -> None:
    deadline = time.monotonic() + EVICTION_SECONDS + 15
    while time.monotonic() < deadline:
        time.sleep(1)
        if not running_jobs():
            print("paused; `gpu-pool resume` accepts Jobs again")
            return
    print("a Job is still running; see `journalctl -u homelab-gpu-guard`")


def main(argv: list[str]) -> int:
    action = argv[0] if len(argv) == 1 else ""
    if action == "status":
        reason = CURRENT.read_text() if CURRENT.exists() else "guard not running"
        if MANUAL.exists():
            reason = pause_reason(True, False, 0)
        print(reason or "accepting Jobs")
        return 0
    if action not in ("pause", "resume", "guard"):
        print(__doc__)
        return 2
    if os.geteuid():
        os.execvp("sudo", ["sudo", sys.argv[0], action])
    if action == "guard":
        guard()
    elif action == "pause":
        MANUAL.touch()
        print("pausing; a running Job has 30 seconds to save", flush=True)
        # Let the guard act first: a Job may only just have started.
        time.sleep(POLL_SECONDS)
        attempt(wait_until_stopped)
    else:
        MANUAL.unlink(missing_ok=True)
        print("resuming; a running game still keeps Jobs away")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
