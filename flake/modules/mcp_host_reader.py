"""SSH forced command. Accept one small JSON request, never a command line."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SYSTEMCTL = "@systemd@/systemctl"
JOURNAL = "@systemd@/journalctl"
ZFS = "@zfs@"
UNIT = re.compile(r"[A-Za-z0-9@._:-]{1,96}\.(?:service|timer|socket|mount|target)")
FIELDS = {
    "failed_units": set(),
    "timers": set(),
    "host_overview": set(),
    "unit_status": {"unit"},
    "journal": {"unit", "since", "priority"},
    "zfs_status": {"pool"},
}


def validate(raw: str) -> dict[str, Any]:
    if not raw or len(raw) > 1024:
        raise ValueError
    request = json.loads(raw)
    if not isinstance(request, dict):
        raise TypeError
    op = request["op"]
    if op not in FIELDS or request.keys() - FIELDS[op] - {"op"}:
        raise ValueError
    if op in ("journal", "unit_status") and not UNIT.fullmatch(request["unit"]):
        raise ValueError
    if op == "journal":
        since = request["since"]
        priority = request.get("priority", 7)
        if (
            type(since) is not int
            or not time.time() - 86400 <= since <= time.time() + 5
        ):
            raise ValueError
        if type(priority) is not int or not 0 <= priority <= 7:
            raise ValueError
    if op == "zfs_status" and (
        not ZFS
        or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}", request.get("pool", "all"))
    ):
        raise ValueError
    return request


def command(*args: str) -> str:
    result = subprocess.run(
        list(args),
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=True,
        env={"LC_ALL": "C", "SYSTEMD_COLORS": "0", "SYSTEMD_PAGER": "cat"},
    )
    return result.stdout[:262144].decode(errors="replace")


def dispatch(raw: str) -> dict:
    req = validate(raw)
    op = req["op"]
    ctl = [SYSTEMCTL, "--no-pager", "--no-legend"]
    if op == "failed_units":
        return {"failed": command(*ctl, "list-units", "--failed", "--plain")}
    if op == "timers":
        return {
            "timers": json.loads(command(*ctl, "list-timers", "--all", "--output=json"))
        }
    if op == "host_overview":
        return {
            "kernel": os.uname().release,
            "load": os.getloadavg(),
            "uptime": Path("/proc/uptime").read_text().split()[0],
            "memory": Path("/proc/meminfo").read_text().splitlines()[:5],
            "disks": command("@coreutils@/df", "-hl"),
            "booted": os.path.realpath("/run/booted-system"),
            "current": os.path.realpath("/run/current-system"),
            "profile": os.readlink("/nix/var/nix/profiles/system"),
        }
    if op == "zfs_status":
        pool = [req["pool"]] if "pool" in req else []
        return {
            "health": command(ZFS + "/zpool", "status", "-x", *pool),
            "pools": command(ZFS + "/zpool", "list", *pool),
            "space": command(ZFS + "/zfs", "list", "-o", "space", "-r", *pool),
        }
    unit = req["unit"]
    journal = [JOURNAL, "--no-pager", "--quiet", "--output=short-iso", "--unit=" + unit]
    if op == "unit_status":
        return {
            "properties": command(
                *ctl,
                "show",
                "--property=Id,LoadState,ActiveState,SubState,Result,ExecMainStatus,NRestarts,ActiveEnterTimestamp,InactiveEnterTimestamp",
                "--",
                unit,
            ),
            "tail": command(*journal, "--lines=20").splitlines(),
        }
    return {
        "lines": command(
            *journal,
            "--lines=500",
            "--since=@" + str(req["since"]),
            "--priority=" + str(req.get("priority", 7)),
        ).splitlines()[-500:]
    }


if __name__ == "__main__":
    try:
        print(
            json.dumps(
                dispatch(os.environ.get("SSH_ORIGINAL_COMMAND", "")), ensure_ascii=True
            )
        )
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
        subprocess.SubprocessError,
    ):
        sys.exit(1)
