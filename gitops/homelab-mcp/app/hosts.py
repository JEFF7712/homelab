"""Only pinned host keys and the forced-command identity. No interactive SSH."""

import json
import subprocess

ADDRESSES = {
    **{f"homelab-0{i}": f"10.0.30.1{i}" for i in range(1, 6)},
    "nas-01": "10.0.30.20",
    "adguard-netbird-01": "10.0.30.10",
}
HOST_TOOLS = {
    "failed_units": ("Failed systemd units.", "host", ""),
    "timers": ("Timer activations and previous and next times.", "host", ""),
    "unit_status": (
        "Selected systemd properties and a short journal tail.",
        "host unit",
        "",
    ),
    "journal": (
        "Fallback unit journal. Unix seconds within the past day, priority 0 through 7.",
        "host unit since",
        "priority contains",
    ),
    "host_overview": (
        "Uptime, memory, load, disks and system generations.",
        "host",
        "",
    ),
    "zfs_status": ("Unprivileged status and space on nas-01.", "", "pool"),
}


def query(tool: str, args: dict) -> dict:
    if tool not in HOST_TOOLS:
        raise ValueError
    address = ADDRESSES["nas-01" if tool == "zfs_status" else args["host"]]
    route = []
    if address == ADDRESSES["homelab-04"]:
        route = ["-oHostKeyAlias=" + address, "-p", "8022"]
        address = "observations.homelab-mcp"
    request = {
        "op": tool,
        **{k: v for k, v in args.items() if k in ("unit", "since", "priority", "pool")},
    }
    result = subprocess.run(
        [
            "/usr/bin/ssh",
            "-F",
            "/dev/null",
            "-T",
            "-a",
            "-x",
            "-oBatchMode=yes",
            "-oIdentitiesOnly=yes",
            "-oStrictHostKeyChecking=yes",
            "-oGlobalKnownHostsFile=/dev/null",
            "-oUserKnownHostsFile=/app/known_hosts",
            "-oConnectTimeout=4",
            "-oClearAllForwardings=yes",
            "-i",
            "/keys/id_ed25519",
            *route,
            "mcp-reader@" + address,
            json.dumps(request, separators=(",", ":")),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=15,
        shell=False,
        check=False,
    )
    if result.returncode:
        raise OSError("host read failed")
    data = json.loads(result.stdout)
    if tool == "journal":
        data["lines"] = [
            line for line in data["lines"][-500:] if args.get("contains", "") in line
        ]
    return data
