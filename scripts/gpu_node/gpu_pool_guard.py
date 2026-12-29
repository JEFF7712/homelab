#!/usr/bin/env python3
"""Give the GPU back to the owner of a borrowed GPU pool node.

  gpu-pool pause    stop pool Jobs now and take no new ones
  gpu-pool resume   accept Jobs again
  gpu-pool status

`gpu-pool guard` is the service. It also pauses by itself while a Steam game
runs and resumes a few minutes after the last one closes. A pause cordons the
node, so new Jobs go elsewhere, and stops the Job containers. Stopping needs
only this machine: it works when the cluster is unreachable. Standard library
only; installed by scripts/gpu_node/install.sh, see docs/runbooks/sams-pc.md.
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


def stop_jobs() -> None:
    running = job_containers(json.loads(crictl("ps", "-o", "json")))
    if running:
        print(f"stopping {len(running)} Job container(s)", flush=True)
        crictl("stop", "--timeout", "5", *running)


def cordon(paused: bool) -> None:
    request = urllib.request.Request(
        NODE_URL,
        method="PATCH",
        data=json.dumps({"spec": {"unschedulable": paused}}).encode(),
        headers={
            "Authorization": f"Bearer {TOKEN.read_text().strip()}",
            "Content-Type": "application/merge-patch+json",
        },
    )
    context = ssl.create_default_context(cafile=str(CA))
    urllib.request.urlopen(request, timeout=5, context=context).close()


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
    while True:
        game = game_running()
        if game:
            last_game = time.monotonic()
        reason = pause_reason(MANUAL.exists(), game, time.monotonic() - last_game)
        paused = bool(reason)
        if reason != shown:
            CURRENT.write_text(reason)
            print(reason or "accepting Jobs", flush=True)
            shown = reason
        if paused and CONTAINERD.exists():
            # Every round: a Job may have been on its way when the pause began.
            attempt(stop_jobs)
        if applied != paused and attempt(cordon, paused):
            applied = paused
        time.sleep(POLL_SECONDS)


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
        attempt(stop_jobs)
        print("paused; `gpu-pool resume` accepts Jobs again")
    else:
        MANUAL.unlink(missing_ok=True)
        print("resuming; a running game still keeps Jobs away")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
