"""Coordinate host shutdown from valid APC telemetry and authenticated replies."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .ups_shutdown_dry_run import OUTAGE_GRACE_SECONDS, Sample
else:
    from ups_shutdown_dry_run import OUTAGE_GRACE_SECONDS, Sample

COMPUTE = ("homelab-01", "homelab-02", "homelab-03")
BACKUP_HOST = "adguard-netbird-01"
CLIENTS = (*COMPUTE, BACKUP_HOST)
BACKUPS = (
    "immich-external-backup",
    "immich-external-backup-prune",
    "immich-external-backup-check",
    "immich-offsite-copy",
)
TIMER_UNITS = tuple(f"{name}.timer" for name in BACKUPS)
BACKUP_UNITS = tuple(f"{name}.service" for name in BACKUPS)
STATE = Path("/run/rack-ups-shutdown")
CLIENT_STATE = Path("/run/rack-ups-client")
STATUS = STATE / "status"
ACKS = STATE / "acks"
TOKEN = CLIENT_STATE / "token"
TIMERS = CLIENT_STATE / "timers"
POLL = 5
FRESHNESS = 20
CLIENT_URGENT_RUNTIME = 600
NAS_RESERVE = 300
DISPATCH_WINDOW = 15
OUTAGE_ID = re.compile(r"[0-9a-f]{32}")


def run(*args: str, timeout: int = 10) -> str:
    return subprocess.run(
        args, check=True, capture_output=True, text=True, timeout=timeout
    ).stdout.strip()


def log(message: str) -> None:
    print(message, flush=True)


def write_atomic(path: Path, content: str) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as draft:
        temp = Path(draft.name)
        try:
            draft.write(content)
            draft.close()
            temp.chmod(0o644)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        return ""


@dataclass
class Outage:
    first_battery: float | None = None
    token: str = ""
    dispatched_at: float | None = None

    def observe(self, sample: Sample | None, now: float) -> str:
        if sample is None:
            self.first_battery = None
            return "waiting"
        if "OL" in sample.flags:
            self.first_battery = None
            self.token = ""
            self.dispatched_at = None
            return "online"
        if self.first_battery is None:
            self.first_battery = now
        runtime = sample.runtime_seconds
        trigger = (
            "LB" in sample.flags
            or (runtime is not None and runtime <= CLIENT_URGENT_RUNTIME)
            or now - self.first_battery >= OUTAGE_GRACE_SECONDS
        )
        if not self.token and trigger:
            self.token = uuid.uuid4().hex
            self.dispatched_at = now
            log("On battery. Requested compute shutdown and backup quiescence.")
        return self.token or "waiting"

    def nas_reason(self, sample: Sample, now: float, ready: bool) -> str:
        if not self.token or "OB" not in sample.flags:
            return ""
        runtime = sample.runtime_seconds
        critical = "LB" in sample.flags or (
            runtime is not None and runtime <= NAS_RESERVE
        )
        dispatched = (
            self.dispatched_at is not None
            and now - self.dispatched_at >= DISPATCH_WINDOW
        )
        if critical and (dispatched or (runtime is not None and runtime <= 60)):
            return "UPS has reached the emergency battery reserve"
        if ready:
            return "clients acknowledged and all NFS connections have closed"
        return ""


def acknowledgements(token: str) -> bool:
    return all(read(ACKS / host) == token for host in CLIENTS)


def nfs_idle(ss: str) -> bool:
    return not run(ss, "-Htn", "state", "established", "( sport = :2049 )")


def controller(upsc: str, systemctl: str, ss: str) -> None:
    outage = Outage()
    last_status = ""
    # /run is cleared each boot. A service restart during an outage keeps its ID.
    previous = read(STATE / "outage")
    if OUTAGE_ID.fullmatch(previous):
        outage.token = previous
        outage.dispatched_at = time.monotonic()

    while True:
        try:
            sample = Sample.parse(run(upsc, "apc@127.0.0.1", timeout=3))
        except (OSError, subprocess.SubprocessError, UnicodeError):
            sample = None
        now = time.monotonic()
        status = outage.observe(sample, now)
        if status != last_status:
            if status == "online":
                log("UPS reports utility power. Shutdown requests are clear.")
            elif sample is None:
                log("UPS telemetry unavailable. Withholding new shutdown requests.")
            last_status = status
        if outage.token != previous:
            write_atomic(STATE / "outage", outage.token)
            previous = outage.token
        write_atomic(STATUS, f"{now} {status}")

        if OUTAGE_ID.fullmatch(status) and sample is not None:
            ready = False
            try:
                ready = acknowledgements(status) and nfs_idle(ss)
            except (OSError, subprocess.SubprocessError):
                log(
                    "Could not verify storage client closure. Holding NAS until the emergency reserve."
                )
            reason = outage.nas_reason(sample, now, ready)
            if reason:
                log(f"Requesting graceful NAS poweroff because {reason}.")
                run(systemctl, "poweroff", "--no-block")
                return
        time.sleep(POLL)


def published_status(now: float) -> str:
    stamp, _, status = read(STATUS).partition(" ")
    try:
        age = now - float(stamp)
    except ValueError:
        return "waiting"
    if 0 <= age <= FRESHNESS and (status == "online" or OUTAGE_ID.fullmatch(status)):
        return status
    return "waiting"


def reply(host: str) -> None:
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    status = published_status(time.monotonic())
    if host not in CLIENTS:
        sys.exit(1)
    if command == "status":
        print(status)
    elif command == f"ack {status}" and OUTAGE_ID.fullmatch(status):
        write_atomic(ACKS / host, status)
        print("ok")
    else:
        sys.exit(1)


def storage_unmounted() -> bool:
    for line in Path("/proc/1/mountinfo").read_text().splitlines():
        fields = line.split(" - ", 1)[1].split()
        if fields[0] in {"nfs", "nfs4", "fuse.sshfs"}:
            return False
    return True


def containers_stopped() -> bool:
    for process in Path("/proc").glob("[0-9]*/comm"):
        if read(process).startswith("containerd-shim"):
            return False
    return True


def client_ack(ssh: str, systemctl: str) -> None:
    token = read(TOKEN)
    if not OUTAGE_ID.fullmatch(token):
        return
    # This hook stops after k3s and before networking. Check the actual local
    # workload and storage state because stopping k3s alone can leave shims.
    state = run(systemctl, "show", "-p", "ActiveState", "--value", "k3s.service")
    if state not in {"inactive", "failed"}:
        return
    for _ in range(10):
        if containers_stopped() and storage_unmounted():
            if run(ssh, "ack", token) != "ok":
                raise RuntimeError("NAS did not accept the shutdown acknowledgement")
            log("NAS acknowledged storage client closure.")
            return
        time.sleep(2)
    log("Storage client closure is unconfirmed. Withholding acknowledgement.")


def stop_backups(systemctl: str) -> None:
    if not TIMERS.exists():
        states = run(systemctl, "show", "-p", "Id", "-p", "ActiveState", *TIMER_UNITS)
        active = [
            unit["Id"]
            for block in states.split("\n\n")
            if (unit := dict(line.split("=", 1) for line in block.splitlines())).get(
                "ActiveState"
            )
            == "active"
        ]
        write_atomic(TIMERS, json.dumps(active))
    run(systemctl, "stop", *TIMER_UNITS, *BACKUP_UNITS, timeout=180)


def resume_timers(systemctl: str) -> None:
    if TIMERS.exists():
        active = json.loads(read(TIMERS))
        if active:
            run(systemctl, "start", *active, timeout=30)
        TIMERS.unlink()


def client(ssh: str, systemctl: str, busctl: str, role: str) -> None:
    connected = False
    failed = False
    acknowledged = ""
    while True:
        try:
            status = run(ssh, "status")
            if not connected:
                log(
                    f"Authenticated UPS coordinator is reachable ({'on battery' if OUTAGE_ID.fullmatch(status) else status})."
                )
                connected = True
            if status == "online":
                if role == "backup":
                    resume_timers(systemctl)
                acknowledged = ""
            elif OUTAGE_ID.fullmatch(status):
                if role == "backup" and status != acknowledged:
                    stop_backups(systemctl)
                    if storage_unmounted() and run(ssh, "ack", status) == "ok":
                        acknowledged = status
                        log(
                            "Backup services stopped. NAS acknowledged storage client closure."
                        )
                elif role == "compute":
                    write_atomic(TOKEN, status)
                    log("Requested graceful Kubernetes node shutdown on UPS battery.")
                    try:
                        run(
                            busctl,
                            "call",
                            "org.freedesktop.login1",
                            "/org/freedesktop/login1",
                            "org.freedesktop.login1.Manager",
                            "PowerOff",
                            "b",
                            "false",
                        )
                    except (OSError, subprocess.SubprocessError):
                        TOKEN.unlink(missing_ok=True)
                        raise
                    return
            failed = False
        except (OSError, subprocess.SubprocessError) as exc:
            connected = False
            if not failed:
                log(f"UPS shutdown coordination unavailable: {exc}")
            failed = True
        time.sleep(POLL)


if __name__ == "__main__":
    {"controller": controller, "reply": reply, "client": client, "ack": client_ack}[
        sys.argv[1]
    ](*sys.argv[2:])
