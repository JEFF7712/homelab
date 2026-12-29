"""Plan and perform a homelab shutdown from the operator's LAN workstation."""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path

INVENTORY = Path(__file__).resolve().parents[1] / "inventory/fleet.json"
WORKERS = ("homelab-04", "homelab-05")
CONTROL_PLANE = ("homelab-03", "homelab-02", "homelab-01")
DEPENDENCIES = ("nas-01", "adguard-netbird-01")
NODES = (*WORKERS, *CONTROL_PLANE)
# Sam's PC runs only GPU Jobs and is not ours to shut down.
GUEST_NODES = ("sam-pc",)
SYSTEMCTL = "/run/current-system/sw/bin/systemctl"
POWER_OFF = (SYSTEMCTL, "poweroff", "--no-block")
BACKUP_UNITS = {
    "nas-01": (
        "platform-backup.service",
        "platform-restore-drill.service",
        "platform-backup-maintenance.service",
        "nas-backup-local.service",
        "registry-backup.service",
    ),
    "adguard-netbird-01": (
        "immich-external-backup.service",
        "immich-external-backup-prune.service",
        "immich-external-backup-check.service",
        "immich-offsite-copy.service",
    ),
}


def run(*command: str, capture: bool = False, timeout: int = 30) -> str:
    result = subprocess.run(
        command,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        timeout=timeout,
    )
    return result.stdout.strip() if capture else ""


def ssh(host: str, command: str, *, capture: bool = False) -> str:
    return run(
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "ClearAllForwardings=yes",
        f"rupan@{host}",
        command,
        capture=capture,
    )


def confirm(instruction: str) -> None:
    if input(f"{instruction} Type yes to continue: ").strip() != "yes":
        raise RuntimeError("Stopped at the operator prompt.")


def check_backups(name: str, address: str) -> None:
    command = shlex.join(
        (SYSTEMCTL, "show", "-p", "Id", "-p", "ActiveState", *BACKUP_UNITS[name])
    )
    status = ssh(address, command, capture=True)
    units = [
        dict(line.split("=", 1) for line in item.splitlines())
        for item in status.split("\n\n")
    ]
    states = {unit["Id"]: unit["ActiveState"] for unit in units}
    busy = [
        unit
        for unit in BACKUP_UNITS[name]
        if states.get(unit) not in {"inactive", "failed"}
    ]
    if busy:
        raise RuntimeError(
            f"{name}: wait for active or unverified backup units: {', '.join(busy)}"
        )


def check_cluster(endpoint: str, addresses: dict[str, str]) -> list[str]:
    server = run(
        "kubectl",
        "config",
        "view",
        "--minify",
        "-o",
        "jsonpath={.clusters[0].cluster.server}",
        capture=True,
    )
    if server != endpoint:
        raise RuntimeError(
            f"Current kubeconfig points to {server!r}; expected {endpoint}."
        )

    data = json.loads(run("kubectl", "get", "nodes", "-o", "json", capture=True))
    observed = {
        node["metadata"]["name"]: {
            addr["address"]
            for addr in node["status"]["addresses"]
            if addr["type"] == "InternalIP"
        }
        for node in data["items"]
        if node["metadata"]["name"] not in GUEST_NODES
    }
    if set(observed) != set(NODES) or any(
        addresses[node] not in observed[node] for node in NODES
    ):
        raise RuntimeError(
            "Live Kubernetes node identities differ from the shutdown inventory."
        )

    run("kubectl", "auth", "can-i", "patch", "nodes", "--quiet")
    run("kubectl", "auth", "can-i", "delete", "pods", "--all-namespaces", "--quiet")
    return [
        node["metadata"]["name"]
        for node in data["items"]
        if node["metadata"]["name"] in NODES and not node["spec"].get("unschedulable")
    ]


def print_plan(
    addresses: dict[str, str], compute: tuple[str, ...], rack_only: bool
) -> None:
    print(
        "Cordon all five k3s nodes, then drain workers followed by control-plane nodes."
    )
    print("The drain permits the full outage and discards temporary emptyDir data.")
    if rack_only:
        print(
            "Keep homelab-04 and homelab-05 powered on. Kubernetes workloads stop in both modes."
        )
    print("Power off Linux hosts in order:")
    for name in (*compute, *DEPENDENCIES):
        print(f"  {name} ({addresses[name]})")
    print(
        "Halt OPNsense at its console, then power down the switches/APs you are rewiring."
    )
    print("Startup and interrupted shutdown: docs/runbooks/lab-shutdown.md", flush=True)


def execute(addresses: dict[str, str], endpoint: str, compute: tuple[str, ...]) -> None:
    if not sys.stdin.isatty():
        raise RuntimeError(
            "Run --execute from an interactive operator terminal on the LAN."
        )

    schedulable = check_cluster(endpoint, addresses)
    for name in (*compute, *DEPENDENCIES):
        address = addresses[name]
        if ssh(address, "hostname", capture=True) != name:
            raise RuntimeError(
                f"Unexpected SSH host identity at {address}; expected {name}."
            )
        ssh(address, shlex.join(("sudo", "-n", "-l", "--", *POWER_OFF)), capture=True)
    for name in DEPENDENCIES:
        check_backups(name, addresses[name])

    confirm(
        "Confirm guests are saved, important jobs and backups are finished, and you are ready for the outage."
    )
    if schedulable:
        print(
            f"Save this recovery command for after startup: kubectl uncordon {' '.join(schedulable)}",
            flush=True,
        )
    run("kubectl", "cordon", *NODES)
    for group in (WORKERS, CONTROL_PLANE):
        run(
            "kubectl",
            "drain",
            *group,
            "--ignore-daemonsets",
            "--delete-emptydir-data",
            "--disable-eviction",
            "--timeout=10m",
            timeout=660,
        )

    for name in compute:
        power_off(name, addresses[name])
    confirm(
        f"Physically verify {', '.join(compute)} have powered off before taking down storage."
    )
    for name in DEPENDENCIES:
        check_backups(name, addresses[name])
    for name in DEPENDENCIES:
        power_off(name, addresses[name])
        confirm(f"Physically verify {name} has powered off.")
    print(
        "Halt OPNsense at its local console. Once it is off, power down the network gear as needed."
    )


def power_off(name: str, address: str) -> None:
    print(f"Requesting poweroff on {name} ({address}).", flush=True)
    ssh(address, shlex.join(("sudo", "-n", "--", *POWER_OFF)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--plan", action="store_true", help="show the offline plan (default)"
    )
    mode.add_argument(
        "--execute", action="store_true", help="perform the shutdown as the operator"
    )
    parser.add_argument(
        "--rack-only",
        action="store_true",
        help="keep homelab-04 and homelab-05 powered on",
    )
    args = parser.parse_args()
    try:
        inventory = json.loads(INVENTORY.read_text())
        addresses = {name: host["ip"] for name, host in inventory["hosts"].items()}
        compute = CONTROL_PLANE if args.rack_only else NODES
        print_plan(addresses, compute, args.rack_only)
        if args.execute:
            execute(addresses, inventory["cluster_api"], compute)
    except (
        RuntimeError,
        OSError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
        EOFError,
        KeyboardInterrupt,
    ) as exc:
        print(
            f"Shutdown stopped: {exc or type(exc).__name__}. See docs/runbooks/lab-shutdown.md.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
