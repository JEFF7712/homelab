from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import logging
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger("deploy_fleet")

Runner = Callable[..., subprocess.CompletedProcess[str]]
Sleeper = Callable[[float], None]
SocketChecker = Callable[[str, int, float], bool]
HttpChecker = Callable[[str, float], bool]
Notifier = Callable[[str, str, str, list[str] | None], bool]


APPLIANCE_SETTLE_ATTEMPTS = 20
# Crash-loop check. A service with Restart= that dies soon after every start
# spends most of its time `activating (auto-restart)`, never `failed`, so the
# failed-unit check passes: on 2026-11-16 monerod (RestartSec=30s) died with
# SIGSYS seconds after each start and stayed down for 28 minutes after a
# "successful" deploy. After the failed-unit check settles, the deployer samples
# NRestarts (automatic restarts only: the switch's own restarts, manual starts
# and timer activations do not count) every interval for the window. A unit is
# looping when it restarted CRASH_LOOP_MIN_RESTARTS times inside the window, or
# restarted once, or waits in its restart delay, and has not settled (up, or
# stopped cleanly); such a unit is observed for up to CRASH_LOOP_MAX_WINDOW
# before it is flagged, which covers two cycles of a 30s RestartSec loop.
CRASH_LOOP_INTERVAL = 10.0
CRASH_LOOP_WINDOW = 20.0
CRASH_LOOP_MAX_WINDOW = 80.0
CRASH_LOOP_MIN_RESTARTS = 2
CRASH_LOOP_PROBE = (
    "systemctl show --property=Id,NRestarts,ActiveState,SubState,"
    "ActiveEnterTimestamp '*.service'"
)
# Evictions are throttled client-side on a busy node, and a pod evicted while
# it is still starting can take minutes to stop: on 2026-11-10 Home Assistant,
# rescheduled from the previous node a minute earlier, stopped 128s after its
# eviction and failed a 120s drain of homelab-03.
DRAIN_TIMEOUT = 300.0
# The switch runs as the transient unit below and outlives its SSH session.
# On 2026-11-23 nas-01's switch waited 53 minutes on restarted backups; the
# 600s session timed out and the rollback failed at once, because the fixed
# unit name refused a second switch while the first still ran. After a
# timeout the deployer now waits for that unit to end and judges the host by
# the system it runs.
SWITCH_UNIT = "homelab-fleet-switch"
SWITCH_SESSION_TIMEOUT = 600.0
SWITCH_SETTLE_TIMEOUT = 2700.0
SWITCH_POLL_INTERVAL = 15.0
# A drain evicts running Job pods mid-run: on 2026-11-17 and 11-18 it killed
# the Immich library backup, whose restic lock then failed every retry. After
# cordoning, the deployer waits for pods of running Jobs on the node before
# draining; the cordon keeps new ones off. Past the limit it drains anyway.
JOB_WAIT_TIMEOUT = 1200.0
JOB_WAIT_INTERVAL = 30.0
# Pods of Jobs that resume on their next run carry this label and are drained
# without waiting. soularr runs about 80 minutes an hour, so every deploy of
# its node waited the full 1200s and then killed it anyway (three times in
# nine fleet deploys by 2026-11-22), holding the fleet lease the whole time.
INTERRUPTIBLE_LABEL = "homelab.fleet/interruptible"
# Marks a cordon the deployer placed. The CI host's switch kills the deploy
# job before it can uncordon, so the next run releases a marked cordon once
# the node runs the desired system healthily. Operator cordons carry no mark.
CORDON_MARK = "homelab.fleet/deploy-cordon"
EVAL_WORKERS = 3
K3S_TYPES = ("k3s-worker", "k3s-stateful")
# Units whose stop or restart disturbs the pods on a node. A switch that
# leaves them running does not need a drain, which took over 30 s per host and
# restarted every workload on it.
POD_UNITS = ("k3s", "containerd", "systemd-networkd", "network-", "NetworkManager")
# Printed by every completed dry activation; without it the preview is unread.
PREVIEW_COMPLETE = "would activate the configuration"
# Embedded etcd members carry this k3s node label. Restarting k3s on one
# restarts its member, so every member must answer healthy before one is
# taken down and again after it returns: two members down loses quorum.
ETCD_MEMBER_SELECTOR = "node-role.kubernetes.io/etcd=true"
# The loopback metrics listener exists with or without --etcd-expose-metrics.
# /health answers true only when the member has a leader and serves a
# quorum read.
ETCD_HEALTH = "curl -fsS --max-time 3 http://127.0.0.1:2381/health"
# Every CloudNativePG cluster, as (namespace, name); test_deploy_fleet checks
# this against gitops so a new cluster is not left out of the post-switch wait.
POSTGRES_CLUSTERS = (
    ("home-assistant", "home-assistant-cluster"),
    ("immich", "immich-cluster"),
    ("analytics", "umami-cluster"),
    ("identity", "identity-cluster"),
)


class FleetDeploymentError(Exception):
    """Raised when a fleet deployment step fails."""


class LockContentionError(FleetDeploymentError):
    """Raised when another fleet deployment currently holds the lock."""


@dataclass(frozen=True)
class HostConfig:
    name: str
    ip: str
    host_type: str  # "k3s-worker", "k3s-stateful", "appliance-dns", "appliance-nas"
    order: int


@dataclass(frozen=True)
class UnitSample:
    """One service's restart state from `systemctl show`."""

    restarts: int
    active_state: str
    sub_state: str
    active_enter: str


UnitSamples = dict[str, UnitSample]


def parse_unit_samples(text: str) -> UnitSamples:
    """Parse `systemctl show` output: blank-line separated Key=Value blocks.

    Property order within a block is systemd's, not the requested order.
    Blocks without an Id or an integer NRestarts (non-service units) are
    skipped.
    """
    samples: UnitSamples = {}
    for block in re.split(r"\n\s*\n", text):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        unit = fields.get("Id", "").strip()
        restarts = fields.get("NRestarts", "").strip()
        if not unit or not restarts.isdigit():
            continue
        samples[unit] = UnitSample(
            restarts=int(restarts),
            active_state=fields.get("ActiveState", "").strip(),
            sub_state=fields.get("SubState", "").strip(),
            active_enter=fields.get("ActiveEnterTimestamp", "").strip(),
        )
    return samples


def restarts_between(samples: Sequence[UnitSamples], unit: str) -> int:
    """Automatic restarts of a unit across consecutive samples.

    Only increases count; a lower NRestarts means a manual start reset the
    counter inside the interval, so the new value is the restarts since then.
    """
    counts = [sample[unit].restarts for sample in samples if unit in sample]
    return sum(
        current - previous if current >= previous else current
        for previous, current in zip(counts, counts[1:], strict=False)
    )


def unit_settled(samples: Sequence[UnitSamples], unit: str) -> bool:
    """Steady over the last interval: up, or stopped cleanly, with no restart.

    A unit in its restart delay is `activating`, and one that restarted inside
    the interval re-entered active, so neither counts as settled.
    """
    present = [sample[unit] for sample in samples if unit in sample]
    if len(present) < 2:
        return False
    previous, current = present[-2:]
    return (
        previous.active_state == current.active_state
        and current.active_state in ("active", "inactive")
        and previous.active_enter == current.active_enter
        and previous.restarts == current.restarts
    )


def classify_crash_loops(
    samples: Sequence[UnitSamples],
    *,
    exempt: set[str] | frozenset[str] = frozenset(),
    min_restarts: int = CRASH_LOOP_MIN_RESTARTS,
) -> tuple[dict[str, int], set[str]]:
    """Decide which units loop from samples taken after the switch settled.

    Returns (looping unit -> restarts inside the window, unsettled units).
    A unit is looping after `min_restarts` restarts in the window. One that
    restarted fewer times, or waits to restart, and has not settled is
    unsettled: the caller keeps observing it. Restarts before the first sample (during the switch or
    earlier) never count. A oneshot or timer-started service that runs and
    exits does not increase NRestarts. Exempt units looped before the switch.
    """
    looping: dict[str, int] = {}
    unsettled: set[str] = set()
    if len(samples) < 2:
        return looping, unsettled
    units = set().union(*(sample.keys() for sample in samples)) - set(exempt)
    for unit in sorted(units):
        restarts = restarts_between(samples, unit)
        if restarts >= min_restarts:
            looping[unit] = restarts
        elif not unit_settled(samples, unit) and (
            restarts
            or (unit in samples[-1] and samples[-1][unit].sub_state == "auto-restart")
        ):
            unsettled.add(unit)
    return looping, unsettled


def looping_before_switch(before: UnitSamples, after: UnitSamples) -> set[str]:
    """Units already restarting automatically before the switch began."""
    return {
        unit
        for unit, sample in after.items()
        if sample.sub_state == "auto-restart"
        or (unit in before and restarts_between([before, after], unit) > 0)
    }


def disturbs_pods(preview: str) -> bool:
    """Whether a dry activation would stop or restart a unit pods depend on.

    An unrecognized preview counts as disturbing, so the node is drained.
    """
    if PREVIEW_COMPLETE not in preview:
        return True
    units = [
        unit.strip()
        for line in preview.splitlines()
        if line.startswith(
            ("would stop the following units:", "would restart the following units:")
        )
        for unit in line.split(":", 1)[1].split(",")
    ]
    return any(unit.startswith(POD_UNITS) for unit in units)


FLEET_HOSTS: dict[str, HostConfig] = {
    name: HostConfig(**host)
    for name, host in json.loads(
        (Path(__file__).resolve().parents[1] / "inventory/fleet.json").read_text()
    )["hosts"].items()
}


class FleetLock:
    """Acquires a non-blocking exclusive flock on a lockfile."""

    def __init__(self, lock_path: Path, metadata: dict[str, Any] | None = None) -> None:
        self.lock_path = lock_path
        self.metadata = metadata or {}
        self._fd: int | None = None

    def __enter__(self) -> FleetLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        self.release()

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.ftruncate(self._fd, 0)
            content = json.dumps(
                {
                    "pid": os.getpid(),
                    "timestamp": datetime.now(UTC).isoformat(),
                    **self.metadata,
                }
            )
            os.write(self._fd, content.encode("utf-8"))
        except (BlockingIOError, OSError) as err:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            owner_info = "unknown"
            if self.lock_path.is_file():
                try:
                    owner_info = self.lock_path.read_text(encoding="utf-8").strip()
                except OSError:
                    pass
            raise LockContentionError(
                f"Fleet deployment lock ({self.lock_path}) is currently held by another process: {owner_info}"
            ) from err

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
            try:
                if self.lock_path.is_file():
                    self.lock_path.unlink()
            except OSError:
                pass


class ClusterLease:
    """Holds the fleet-wide Kubernetes Lease while hosts are changed.

    FleetLock is a file in the job's own container, and the CI deploy agent
    runs two jobs at once without enforcing the policy's per-resource limit,
    so on 2026-11-10 three fleet deployments of one commit switched hosts
    concurrently. Every run that changes hosts (deploy and reboot, not dry
    runs) takes this Lease first. A heartbeat renews it; a job killed
    mid-run (the CI host restarting its own agent) stops renewing, and the
    next run takes the Lease over once it has expired.
    """

    NAMESPACE = "kube-system"
    NAME = "homelab-fleet"

    def __init__(
        self,
        holder: str,
        *,
        runner: Runner = subprocess.run,
        duration_seconds: int = 300,
        renew_seconds: float = 60.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.holder = holder
        self.runner = runner
        self.duration_seconds = duration_seconds
        self.renew_seconds = renew_seconds
        self.clock = clock
        self._stop = threading.Event()
        self._heartbeat: threading.Thread | None = None

    def __enter__(self) -> ClusterLease:
        self.acquire()
        self._heartbeat = threading.Thread(target=self._renew_loop, daemon=True)
        self._heartbeat.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        self._stop.set()
        if self._heartbeat is not None:
            self._heartbeat.join(timeout=5.0)
        self.release()

    @staticmethod
    def timestamp(moment: datetime) -> str:
        return moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    def manifest(self, resource_version: str | None = None) -> dict[str, Any]:
        now = self.timestamp(self.clock())
        metadata: dict[str, Any] = {"name": self.NAME, "namespace": self.NAMESPACE}
        if resource_version is not None:
            metadata["resourceVersion"] = resource_version
        return {
            "apiVersion": "coordination.k8s.io/v1",
            "kind": "Lease",
            "metadata": metadata,
            "spec": {
                "holderIdentity": self.holder,
                "leaseDurationSeconds": self.duration_seconds,
                "acquireTime": now,
                "renewTime": now,
            },
        }

    def kubectl(self, *args: str, body: dict[str, Any] | None = None):
        if body is None:
            return run_command(
                ["kubectl", *args], runner=self.runner, timeout=30.0, check=False
            )
        with tempfile.NamedTemporaryFile("w", suffix=".json") as handle:
            json.dump(body, handle)
            handle.flush()
            return run_command(
                ["kubectl", *args, "-f", handle.name],
                runner=self.runner,
                timeout=30.0,
                check=False,
            )

    def acquire(self) -> None:
        created = self.kubectl("create", body=self.manifest())
        if created.returncode == 0:
            logger.info("Acquired fleet lease %s as %s", self.NAME, self.holder)
            return
        if "AlreadyExists" not in created.stderr:
            raise FleetDeploymentError(
                f"Cannot create fleet lease: {created.stderr.strip()}"
            )
        current = self.kubectl(
            "-n", self.NAMESPACE, "get", "lease", self.NAME, "-o", "json"
        )
        if current.returncode != 0:
            raise FleetDeploymentError(
                f"Cannot read fleet lease: {current.stderr.strip()}"
            )
        lease = json.loads(current.stdout)
        spec = lease.get("spec", {})
        holder = spec.get("holderIdentity", "unknown")
        try:
            renewed = datetime.strptime(
                spec["renewTime"], "%Y-%m-%dT%H:%M:%S.%fZ"
            ).replace(tzinfo=UTC)
            age = (self.clock() - renewed).total_seconds()
            expired = age > int(spec.get("leaseDurationSeconds", 0))
        except (KeyError, ValueError):
            age, expired = float("nan"), True
        if not expired:
            raise LockContentionError(
                f"Fleet lease is held by {holder} (renewed {age:.0f}s ago)"
            )
        # resourceVersion makes the takeover fail if another run renewed or
        # took the Lease since it was read.
        replaced = self.kubectl(
            "replace",
            body=self.manifest(lease["metadata"]["resourceVersion"]),
        )
        if replaced.returncode != 0:
            raise LockContentionError(
                f"Fleet lease changed while taking it over from {holder}: "
                + replaced.stderr.strip()
            )
        logger.warning(
            "Took over the fleet lease from %s, expired %.0fs ago",
            holder,
            age - int(spec.get("leaseDurationSeconds", 0)),
        )

    def renew(self) -> None:
        patch = json.dumps({"spec": {"renewTime": self.timestamp(self.clock())}})
        result = self.kubectl(
            "-n",
            self.NAMESPACE,
            "patch",
            "lease",
            self.NAME,
            "--type",
            "merge",
            "-p",
            patch,
        )
        if result.returncode != 0:
            logger.warning("Could not renew the fleet lease: %s", result.stderr.strip())

    def _renew_loop(self) -> None:
        while not self._stop.wait(self.renew_seconds):
            self.renew()

    def release(self) -> None:
        current = self.kubectl(
            "-n", self.NAMESPACE, "get", "lease", self.NAME, "-o", "json"
        )
        if current.returncode != 0:
            return
        if (
            json.loads(current.stdout).get("spec", {}).get("holderIdentity")
            != self.holder
        ):
            logger.warning(
                "Fleet lease is no longer held by %s; leaving it", self.holder
            )
            return
        self.kubectl("-n", self.NAMESPACE, "delete", "lease", self.NAME)


def lease_holder(operation: str) -> str:
    pipeline = os.getenv("CI_PIPELINE_NUMBER")
    origin = f"pipeline {pipeline}" if pipeline else socket.gethostname()
    return f"{operation} {origin} pid {os.getpid()}"


def run_command(
    argv: list[str],
    runner: Runner = subprocess.run,
    timeout: float = 300.0,
    check: bool = True,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    logger.info("Executing: %s (timeout=%.1fs)", " ".join(argv), timeout)
    try:
        result = runner(
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=max(0.1, timeout),
            **({"cwd": cwd} if cwd is not None else {}),
        )
    except subprocess.TimeoutExpired as err:
        msg = f"Command timed out after {timeout:.1f}s: {' '.join(argv)}"
        logger.error(msg)
        raise FleetDeploymentError(msg) from err
    except OSError as err:
        msg = f"Failed to execute command {' '.join(argv)}: {err}"
        logger.error(msg)
        raise FleetDeploymentError(msg) from err

    if check and result.returncode != 0:
        detail = (result.stdout + "\n" + result.stderr).strip()
        msg = f"Command failed with exit code {result.returncode}: {' '.join(argv)}\n{detail}"
        logger.error(msg)
        raise FleetDeploymentError(msg)
    return result


def default_socket_checker(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def default_http_checker(url: str, timeout: float = 5.0) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "deploy-fleet/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return bool(200 <= resp.status < 400)
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def default_ntfy_notifier(
    title: str,
    message: str,
    priority: str = "default",
    tags: list[str] | None = None,
    *,
    server_url: str | None = None,
    topic: str | None = None,
    token: str | None = None,
) -> bool:
    url_base = (server_url or os.getenv("NTFY_URL") or "https://ntfy.rupan.dev").rstrip(
        "/"
    )
    ntfy_topic = topic or os.getenv("NTFY_TOPIC")
    ntfy_token = token or os.getenv("NTFY_TOKEN")

    if not ntfy_topic:
        return False

    full_url = f"{url_base}/{ntfy_topic.lstrip('/')}"
    headers: dict[str, str] = {
        "Title": title,
        "Priority": priority,
    }
    if tags:
        headers["Tags"] = ",".join(tags)
    if ntfy_token:
        headers["Authorization"] = f"Bearer {ntfy_token}"

    try:
        req = urllib.request.Request(
            full_url,
            data=message.encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return bool(200 <= resp.status < 300)
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        logger.warning("Failed to send ntfy notification to %s: %s", full_url, err)
        return False


def verify_ssh(
    ip: str,
    user: str,
    runner: Runner = subprocess.run,
    timeout: float = 5.0,
    ssh_opts: Sequence[str] | None = None,
) -> bool:
    cmd = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        f"ConnectTimeout={int(max(1, timeout))}",
    ]
    if ssh_opts is not None:
        cmd.extend(ssh_opts)
    else:
        env_opts = os.getenv("NIX_SSHOPTS") or os.getenv("SSH_OPTS")
        if env_opts:
            cmd.extend(shlex.split(env_opts))
    cmd.extend([f"{user}@{ip}", "true"])
    res = run_command(cmd, runner=runner, timeout=timeout + 2.0, check=False)
    if res.returncode != 0:
        logger.warning(
            "SSH check to %s@%s failed (exit %d): %s",
            user,
            ip,
            res.returncode,
            (res.stdout + "\n" + res.stderr).strip(),
        )
    return res.returncode == 0


def verify_k3s_nodes_ready(
    runner: Runner = subprocess.run,
    timeout: float = 10.0,
) -> tuple[bool, str]:
    cmd = ["kubectl", "get", "nodes", "-o", "json"]
    res = run_command(cmd, runner=runner, timeout=timeout, check=False)
    if res.returncode != 0:
        return False, f"kubectl get nodes failed: {res.stderr.strip()}"

    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError as err:
        return False, f"Failed to parse kubectl output: {err}"

    items = data.get("items", [])
    if not items:
        return False, "No nodes returned by kubectl"

    expected_k3s = {
        "homelab-01",
        "homelab-02",
        "homelab-03",
        "homelab-04",
        "homelab-05",
    }
    found_nodes = set()

    for item in items:
        name = item.get("metadata", {}).get("name")
        if name not in expected_k3s:
            # Sam's PC goes offline whenever Sam turns it off.
            continue
        found_nodes.add(name)
        conditions = item.get("status", {}).get("conditions", [])
        is_ready = any(
            c.get("type") == "Ready" and c.get("status") == "True" for c in conditions
        )
        if not is_ready:
            return False, f"Node {name} is NotReady"

    missing = expected_k3s - found_nodes
    if missing:
        return False, f"Cluster missing expected nodes: {', '.join(sorted(missing))}"

    return True, "All K3s nodes are Ready"


def verify_bgp_peer(
    runner: Runner = subprocess.run,
    timeout: float = 15.0,
) -> tuple[bool, str]:
    cmd_find_pod = [
        "kubectl",
        "-n",
        "kube-system",
        "get",
        "pods",
        "-l",
        "app.kubernetes.io/name=cilium-agent",
        "--field-selector=spec.nodeName=homelab-01",
        "-o",
        "jsonpath={.items[0].metadata.name}",
    ]
    res_find = run_command(cmd_find_pod, runner=runner, timeout=timeout, check=False)
    pod_name = res_find.stdout.strip()
    if not pod_name or res_find.returncode != 0:
        return False, "Could not find cilium agent pod on homelab-01"

    cmd_check_bgp = [
        "kubectl",
        "-n",
        "kube-system",
        "exec",
        pod_name,
        "-c",
        "cilium-agent",
        "--",
        "cilium-dbg",
        "bgp",
        "peers",
    ]
    res_bgp = run_command(cmd_check_bgp, runner=runner, timeout=timeout, check=False)
    if res_bgp.returncode != 0:
        return False, f"cilium-dbg bgp peers check failed: {res_bgp.stderr.strip()}"

    output = res_bgp.stdout.lower()
    if "established" in output:
        return True, "BGP session established"
    return False, f"BGP session not established in output: {res_bgp.stdout.strip()}"


def parse_targets(target_args: Sequence[str] | None) -> list[HostConfig]:
    if not target_args:
        # Default full safe order
        return sorted(FLEET_HOSTS.values(), key=lambda h: h.order)

    chosen_names: set[str] = set()
    for arg in target_args:
        for item in arg.split(","):
            clean = item.strip()
            if clean:
                chosen_names.add(clean)

    for name in chosen_names:
        if name not in FLEET_HOSTS:
            valid = ", ".join(sorted(FLEET_HOSTS.keys()))
            raise FleetDeploymentError(
                f"Unknown target host '{name}'. Valid targets: {valid}"
            )

    selected = [FLEET_HOSTS[name] for name in chosen_names]
    # Always sort by canonical rollout order
    return sorted(selected, key=lambda h: h.order)


class FleetDeployer:
    """Executes the safe rolling deployment across the homelab fleet."""

    def __init__(
        self,
        targets: list[HostConfig],
        *,
        dry_run: bool = False,
        skip_preflight: bool = False,
        skip_drain: bool = False,
        skip_cooldown: bool = False,
        cooldown_seconds: float = 0.0,
        drain_timeout: float = DRAIN_TIMEOUT,
        job_wait_timeout: float = JOB_WAIT_TIMEOUT,
        ready_timeout: float = 180.0,
        ssh_user: str = "rupan",
        flake_path: str = "./flake",
        runner: Runner = subprocess.run,
        sleeper: Sleeper = time.sleep,
        socket_checker: SocketChecker = default_socket_checker,
        http_checker: HttpChecker = default_http_checker,
        enable_notifications: bool = True,
        ntfy_topic: str | None = None,
        ntfy_url: str | None = None,
        ntfy_token: str | None = None,
        notifier: Notifier | None = None,
        ssh_opts: Sequence[str] | None = None,
    ) -> None:
        self.roots: dict[str, str] = {}
        self.failed_before: dict[str, set[str]] = {}
        self.restarts_before: dict[str, UnitSamples] = {}
        self.looping_before: dict[str, set[str]] = {}
        self.prepared: dict[str, tuple[str, str]] = {}
        self.desired: dict[str, str] = {}
        self.previews: dict[str, str] = {}
        self.targets = targets
        self.dry_run = dry_run
        self.skip_preflight = skip_preflight
        self.skip_drain = skip_drain
        self.skip_cooldown = skip_cooldown
        self.cooldown_seconds = cooldown_seconds
        self.drain_timeout = drain_timeout
        self.job_wait_timeout = job_wait_timeout
        self.ready_timeout = ready_timeout
        self.ssh_user = ssh_user
        self.flake_path = flake_path
        self.runner = runner
        self.sleeper = sleeper
        self.socket_checker = socket_checker
        self.http_checker = http_checker
        self.enable_notifications = enable_notifications
        self.ntfy_topic = ntfy_topic
        self.ntfy_url = ntfy_url
        self.ntfy_token = ntfy_token
        self.notifier = notifier
        self.ssh_opts = list(ssh_opts) if ssh_opts is not None else None

    def notify(
        self,
        title: str,
        message: str,
        priority: str = "default",
        tags: list[str] | None = None,
    ) -> bool:
        if not self.enable_notifications:
            return False
        if self.notifier is not None:
            return self.notifier(title, message, priority, tags)
        return default_ntfy_notifier(
            title,
            message,
            priority,
            tags,
            server_url=self.ntfy_url,
            topic=self.ntfy_topic,
            token=self.ntfy_token,
        )

    def run_preflight(self) -> None:
        logger.info("=== Running Pre-flight Gate ===")
        # 1. SSH check on all targeted hosts
        for host in self.targets:
            logger.info("Checking SSH reachability to %s (%s)...", host.name, host.ip)
            if not verify_ssh(
                host.ip,
                self.ssh_user,
                runner=self.runner,
                timeout=5.0,
                ssh_opts=self.ssh_opts,
            ):
                raise FleetDeploymentError(
                    f"Preflight failed: SSH unreachable to {host.name} ({host.ip})"
                )
            logger.info("SSH reachability confirmed for %s", host.name)

        # 2. If any K3s host is targeted, verify cluster node health
        k3s_targeted = any(h.host_type in K3S_TYPES for h in self.targets)
        if k3s_targeted:
            logger.info("Checking K3s cluster node readiness...")
            ready, msg = verify_k3s_nodes_ready(runner=self.runner, timeout=10.0)
            if not ready:
                raise FleetDeploymentError(f"Preflight failed: {msg}")
            logger.info("K3s node check passed: %s", msg)

            logger.info("Checking Cilium BGP peering...")
            bgp_ok, bgp_msg = verify_bgp_peer(runner=self.runner, timeout=10.0)
            if not bgp_ok:
                logger.warning(
                    "Preflight BGP peer check warning: %s (proceeding)", bgp_msg
                )
            else:
                logger.info("Cilium BGP check passed: %s", bgp_msg)

        logger.info("=== Pre-flight Gate Passed ===")

    def cordon_node(self, node_name: str) -> None:
        logger.info("[%s] Cordoning node...", node_name)
        cmd = ["kubectl", "cordon", node_name]
        if self.dry_run:
            cmd.append("--dry-run=client")
        run_command(cmd, runner=self.runner, timeout=30.0)
        self.mark_cordon(node_name, True)

    def uncordon_node(self, node_name: str) -> None:
        logger.info("[%s] Uncordoning node...", node_name)
        cmd = ["kubectl", "uncordon", node_name]
        if self.dry_run:
            cmd.append("--dry-run=client")
        run_command(cmd, runner=self.runner, timeout=30.0)
        self.mark_cordon(node_name, False)

    def mark_cordon(self, node_name: str, marked: bool) -> None:
        cmd = ["kubectl", "annotate", "--overwrite", "node", node_name]
        cmd.append(f"{CORDON_MARK}=true" if marked else f"{CORDON_MARK}-")
        if self.dry_run:
            cmd.append("--dry-run=client")
        run_command(cmd, runner=self.runner, timeout=30.0)

    def hold_cordon(self, node_name: str) -> None:
        """Keep a failed host cordoned for the operator; runs never release it."""
        try:
            self.mark_cordon(node_name, False)
        except FleetDeploymentError as error:
            logger.error("[%s] Could not clear the cordon mark: %s", node_name, error)

    def release_stale_cordon(self, host: HostConfig) -> bool:
        """Uncordon a node a killed run left cordoned, once it is healthy.

        Only called for hosts already running the desired system. Returns
        whether the cordon was released.
        """
        result = run_command(
            ["kubectl", "get", "node", host.name, "-o", "json"],
            runner=self.runner,
            timeout=30.0,
            check=False,
        )
        try:
            node = json.loads(result.stdout) if result.returncode == 0 else {}
        except ValueError:
            node = {}
        if not isinstance(node, dict) or not node.get("spec", {}).get("unschedulable"):
            return False
        if node.get("metadata", {}).get("annotations", {}).get(CORDON_MARK) != "true":
            return False
        ready = any(
            c.get("type") == "Ready" and c.get("status") == "True"
            for c in node.get("status", {}).get("conditions", [])
        )
        failed = self.failed_units(host)
        if not ready or failed:
            logger.warning(
                "[%s] Left cordoned by an earlier deployment but not healthy "
                "(ready=%s, failed units: %s); leaving it cordoned",
                host.name,
                ready,
                ", ".join(sorted(failed)) or "none",
            )
            return False
        logger.info(
            "[%s] Releasing the cordon an interrupted deployment left", host.name
        )
        self.uncordon_node(host.name)
        return True

    def heal_cordons(self) -> dict[str, Any]:
        """Release cordons a killed deployment left, without deploying anything.

        The CI host's switch restarts Docker and kills the deploy job driving
        it, so nothing uncordons the host until the next deployment (two hours
        on 2026-11-16). A scheduled run of this releases such a cordon once the
        host runs the desired system healthily; a host on any other system
        stays cordoned for the next deployment or the operator.
        """
        marked = marked_cordons(self.runner)
        healed: list[str] = []
        kept: list[str] = []
        for host in self.targets:
            if host.name not in marked or host.host_type not in K3S_TYPES:
                continue
            desired = self.desired_system(host)
            running = self.running_system(host)
            if running != desired:
                logger.warning(
                    "[%s] Left cordoned while running %s, not %s; leaving it "
                    "for the next deployment",
                    host.name,
                    running,
                    desired,
                )
                kept.append(host.name)
            elif self.release_stale_cordon(host):
                healed.append(host.name)
            else:
                kept.append(host.name)
        return {"healed": healed, "kept": kept}

    def running_job_pods(self, node_name: str) -> list[str]:
        result = run_command(
            [
                "kubectl",
                "get",
                "pods",
                "--all-namespaces",
                "--field-selector",
                f"spec.nodeName={node_name},status.phase=Running",
                "-o",
                "json",
            ],
            runner=self.runner,
            timeout=30.0,
            check=False,
        )
        try:
            if result.returncode:
                raise ValueError(result.stderr.strip())
            pods = json.loads(result.stdout)["items"]
        except (ValueError, KeyError, TypeError):
            logger.warning(
                "[%s] Could not list pods; draining without waiting for Jobs",
                node_name,
            )
            return []
        return sorted(
            f"{pod['metadata']['namespace']}/{pod['metadata']['name']}"
            for pod in pods
            if any(
                owner.get("kind") == "Job"
                for owner in pod["metadata"].get("ownerReferences") or []
            )
            and (pod["metadata"].get("labels") or {}).get(INTERRUPTIBLE_LABEL) != "true"
        )

    def wait_for_jobs(self, node_name: str) -> None:
        """Let running Job pods on a cordoned node finish before the drain."""
        if self.dry_run:
            return
        waited = 0.0
        while pods := self.running_job_pods(node_name):
            if waited >= self.job_wait_timeout:
                logger.warning(
                    "[%s] Draining with Job pods still running after %.0fs: %s",
                    node_name,
                    waited,
                    ", ".join(pods),
                )
                return
            logger.info(
                "[%s] Waiting for Job pods to finish before draining: %s",
                node_name,
                ", ".join(pods),
            )
            self.sleeper(JOB_WAIT_INTERVAL)
            waited += JOB_WAIT_INTERVAL

    def drain_node(self, node_name: str, *, live_switch: bool = False) -> None:
        logger.info(
            "[%s] Draining node (timeout=%.0fs)...", node_name, self.drain_timeout
        )
        cmd = [
            "kubectl",
            "drain",
            node_name,
            "--ignore-daemonsets",
            "--delete-emptydir-data",
            "--force",
            f"--timeout={int(self.drain_timeout)}s",
        ]
        # Jellyfin cannot move off its local NVMe and Quick Sync host.
        # A live switch can leave it running. Reboots still drain everything.
        if live_switch and node_name == "homelab-05":
            cmd.append("--pod-selector=app!=jellyfin")
        if self.dry_run:
            cmd.append("--dry-run=client")
        run_command(cmd, runner=self.runner, timeout=self.drain_timeout + 10.0)

    @staticmethod
    def system_path(value: str) -> str:
        path = value.strip()
        if not re.fullmatch(r"/nix/store/[a-z0-9]{32}-nixos-system-[^/\s]+", path):
            raise FleetDeploymentError(f"Invalid system closure: {path!r}")
        return path

    def running_system(self, host: HostConfig) -> str:
        result = run_command(
            self.ssh_command(host.ip, "readlink -e /run/current-system"),
            runner=self.runner,
            timeout=30.0,
        )
        return self.system_path(result.stdout)

    def desired_system(self, host: HostConfig) -> str:
        result = run_command(
            [
                "nix",
                "eval",
                "--raw",
                "--no-write-lock-file",
                f"{self.flake_path}#nixosConfigurations.{host.name}.config.system.build.toplevel.outPath",
            ],
            runner=self.runner,
            timeout=120.0,
        )
        return self.system_path(result.stdout)

    def evaluate_targets(self) -> None:
        """Evaluate every target's system, three at a time (about 1 GB each)."""
        with ThreadPoolExecutor(max_workers=EVAL_WORKERS) as pool:
            systems = pool.map(self.desired_system, self.targets)
            self.desired = {
                host.name: system
                for host, system in zip(self.targets, systems, strict=True)
            }

    def prepare_host(self, host: HostConfig) -> bool:
        """Realize changed systems before any workload is disrupted."""
        desired = self.desired.get(host.name) or self.desired_system(host)
        previous = self.running_system(host)
        self.prepared[host.name] = (previous, desired)
        if desired == previous:
            logger.info("[%s] Already running %s; skipping", host.name, desired)
            return False
        if host.host_type == "appliance-nas":
            self.verify_nas_datasets(host)
        self.failed_before[host.name] = self.failed_units(host)
        self.restarts_before[host.name] = self.unit_samples(host)
        root = "/tmp/homelab-fleet-" + uuid.uuid4().hex
        self.roots[host.name] = root
        run_command(
            self.ssh_command(
                host.ip,
                shlex.join(["mkdir", "-m", "700", root])
                + " && "
                + shlex.join(
                    [
                        "nix-store",
                        "--realise",
                        previous,
                        "--add-root",
                        root + "/previous",
                        "--indirect",
                    ]
                ),
            ),
            runner=self.runner,
            timeout=30.0,
        )
        # This nixos-rebuild forwards --no-link to its eval command, which
        # rejects it. Keep the normal result link in an isolated directory.
        flake = (
            str(Path(self.flake_path).resolve())
            if Path(self.flake_path).exists()
            else self.flake_path
        )
        with tempfile.TemporaryDirectory(prefix="fleet-build-") as directory:
            run_command(
                [
                    "nixos-rebuild",
                    "build",
                    "--no-write-lock-file",
                    "--flake",
                    f"{flake}#{host.name}",
                    "--target-host",
                    f"{self.ssh_user}@{host.ip}",
                    "--build-host",
                    f"{self.ssh_user}@{host.ip}",
                    "--elevate=sudo",
                ],
                runner=self.runner,
                timeout=1800.0,
                cwd=Path(directory),
            )
        # Confirm the exact evaluated output exists on the target, rather than
        # rebuilding from a mutable source after draining.
        run_command(
            self.ssh_command(
                host.ip,
                shlex.join(["test", "-x", desired + "/bin/switch-to-configuration"]),
            ),
            runner=self.runner,
            timeout=30.0,
        )
        run_command(
            self.ssh_command(
                host.ip,
                shlex.join(
                    [
                        "nix-store",
                        "--realise",
                        desired,
                        "--add-root",
                        root + "/desired",
                        "--indirect",
                    ]
                ),
            ),
            runner=self.runner,
            timeout=30.0,
        )
        return True

    def activate_system(
        self, host: HostConfig, path: str, *, dry_run: bool = False
    ) -> str:
        """Switch the host to a system; a dry run returns what it would do."""
        action = "dry-activate" if dry_run else "switch"
        commands = []
        if not dry_run:
            commands.append(
                shlex.join(
                    [
                        "sudo",
                        "-n",
                        "nix-env",
                        "-p",
                        "/nix/var/nix/profiles/system",
                        "--set",
                        path,
                    ]
                )
            )
        switch = [path + "/bin/switch-to-configuration", action]
        if not dry_run:
            # Run the switch as its own transient unit, as nixos-rebuild does.
            # A switch that restarts Docker kills the CI job driving it (the
            # CI host deploys itself); in the SSH session the switch would die
            # with it and leave units such as k3s stopped. The fixed unit name
            # also refuses a second concurrent switch. No --pipe: the switch
            # writes to the journal, because with its output tied to the SSH
            # session it panicked on the broken pipe (exit 101) when the job
            # died, stranding homelab-04 again on 2026-11-03. Read the output
            # with `journalctl -u homelab-fleet-switch`.
            switch = [
                "systemd-run",
                f"--unit={SWITCH_UNIT}",
                "--collect",
                "--no-ask-password",
                "--quiet",
                "--service-type=exec",
                "--wait",
                *switch,
            ]
        commands.append(shlex.join(["sudo", "-n", *switch]))
        try:
            result = run_command(
                self.ssh_command(host.ip, " && ".join(commands)),
                runner=self.runner,
                timeout=SWITCH_SESSION_TIMEOUT,
            )
            return f"{result.stdout}\n{result.stderr}"
        except FleetDeploymentError as err:
            if dry_run or not isinstance(err.__cause__, subprocess.TimeoutExpired):
                raise
            self.await_switch(host, path)
            return ""

    def await_switch(self, host: HostConfig, path: str) -> None:
        """Wait for a switch that outlived its session, then check what it activated."""
        deadline = time.monotonic() + SWITCH_SETTLE_TIMEOUT
        while True:
            state = run_command(
                self.ssh_command(host.ip, f"systemctl is-active {SWITCH_UNIT}"),
                runner=self.runner,
                timeout=30.0,
                check=False,
            ).stdout.strip()
            if state not in {"active", "activating", "deactivating", "reloading"}:
                break
            if time.monotonic() >= deadline:
                raise FleetDeploymentError(
                    f"{host.name}: {SWITCH_UNIT} still running after "
                    f"{SWITCH_SESSION_TIMEOUT + SWITCH_SETTLE_TIMEOUT:.0f}s; let it "
                    "finish before restoring the previous system"
                )
            logger.info("[%s] Waiting for %s to finish", host.name, SWITCH_UNIT)
            self.sleeper(SWITCH_POLL_INTERVAL)
        running = self.running_system(host)
        if running != path:
            raise FleetDeploymentError(
                f"{host.name}: {SWITCH_UNIT} ended without activating {path} "
                f"(running {running})"
            )
        logger.warning(
            "[%s] Switch outlived its session but activated %s", host.name, path
        )

    def rebuild_host(self, host: HostConfig) -> None:
        if host.name not in self.prepared:
            if not self.prepare_host(host):
                return
        self.activate_system(host, self.prepared[host.name][1], dry_run=self.dry_run)

    def failed_units(self, host: HostConfig) -> set[str]:
        result = run_command(
            self.ssh_command(host.ip, "systemctl --failed --no-legend --plain"),
            runner=self.runner,
            timeout=30.0,
        )
        return {line.split()[0] for line in result.stdout.splitlines() if line.strip()}

    def unit_samples(self, host: HostConfig) -> UnitSamples:
        result = run_command(
            self.ssh_command(host.ip, CRASH_LOOP_PROBE),
            runner=self.runner,
            timeout=30.0,
        )
        return parse_unit_samples(result.stdout)

    def record_looping_before(self, host: HostConfig) -> None:
        """Exempt services that were restarting before this switch began.

        Compares the sample taken during preparation with one taken just
        before activation, as failed_before exempts units already failed.
        """
        if self.dry_run:
            return
        looping = looping_before_switch(
            self.restarts_before.get(host.name, {}), self.unit_samples(host)
        )
        self.looping_before[host.name] = looping
        if looping:
            logger.warning(
                "[%s] Services already restarting before the switch are exempt "
                "from the crash-loop check: %s",
                host.name,
                ", ".join(sorted(looping)),
            )

    def verify_no_crash_loops(self, host: HostConfig) -> None:
        """Fail like a failed unit when a service keeps restarting."""
        started = time.monotonic()
        exempt = self.looping_before.get(host.name, set())
        samples = [self.unit_samples(host)]
        observed = 0.0
        while True:
            self.sleeper(CRASH_LOOP_INTERVAL)
            observed += CRASH_LOOP_INTERVAL
            samples.append(self.unit_samples(host))
            if observed < CRASH_LOOP_WINDOW:
                continue
            looping, unsettled = classify_crash_loops(samples, exempt=exempt)
            if not unsettled or observed >= CRASH_LOOP_MAX_WINDOW:
                break
            logger.info(
                "[%s] Crash-loop check: still observing %s",
                host.name,
                ", ".join(sorted(unsettled)),
            )
        # Still not settled after the extended window: a slow loop.
        for unit in unsettled:
            looping[unit] = restarts_between(samples, unit)
        elapsed = time.monotonic() - started
        if looping:
            detail = ", ".join(
                f"{unit} ({count} restart{'' if count == 1 else 's'})"
                for unit, count in sorted(looping.items())
            )
            raise FleetDeploymentError(
                f"{host.name} has crash-looping systemd units "
                f"(restarts in {observed:.0f}s): {detail}"
            )
        logger.info(
            "[%s] Crash-loop check passed: %d services observed for %.0fs, "
            "none looping (%.1fs added)",
            host.name,
            len(samples[-1]),
            observed,
            elapsed,
        )

    def verify_host(self, host: HostConfig) -> None:
        if self.dry_run:
            return
        expected = self.prepared[host.name][1]
        if self.running_system(host) != expected:
            raise FleetDeploymentError(f"{host.name} did not activate {expected}")
        if not self.settled(
            lambda: (
                not (self.failed_units(host) - self.failed_before.get(host.name, set()))
            )
        ):
            raise FleetDeploymentError(f"{host.name} has newly failed systemd units")
        self.verify_no_crash_loops(host)
        if host.host_type in K3S_TYPES:
            self.wait_node_ready(host.name)
        elif host.host_type == "appliance-dns":
            self.verify_dns_appliance(host.ip)
        elif host.host_type == "appliance-nas":
            self.verify_nas_appliance(host.ip)

    def verify_nas_datasets(self, host: HostConfig) -> None:
        result = run_command(
            [
                "nix",
                "eval",
                "--json",
                f"{self.flake_path}#nixosConfigurations.{host.name}.config.fileSystems",
                "--apply",
                (
                    "filesystems: builtins.map (fs: fs.device) (builtins.filter "
                    '(fs: fs.fsType == "zfs") (builtins.attrValues filesystems))'
                ),
            ],
            runner=self.runner,
            timeout=120.0,
        )
        try:
            datasets = json.loads(result.stdout)
        except json.JSONDecodeError as err:
            raise FleetDeploymentError(
                "NAS storage evaluation returned invalid JSON"
            ) from err
        if not isinstance(datasets, list) or not all(
            isinstance(dataset, str) and dataset and not dataset.startswith("-")
            for dataset in datasets
        ):
            raise FleetDeploymentError(
                "NAS storage evaluation returned invalid datasets"
            )
        if not datasets:
            return
        result = run_command(
            self.ssh_command(
                host.ip,
                shlex.join(
                    ["sudo", "-n", "zfs", "list", "-H", "-o", "name", *datasets]
                ),
            ),
            runner=self.runner,
            timeout=30.0,
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stdout + "\n" + result.stderr).strip()
            raise FleetDeploymentError(
                f"NAS storage preflight failed on {host.name}: provision or restore the "
                f"configured ZFS datasets before rebuilding. NixOS rebuild does not "
                f"create Disko datasets.\n{detail}"
            )

    def wait_node_ready(self, node_name: str) -> None:
        if self.dry_run:
            logger.info("[%s] [DRY RUN] Would wait for node to report Ready", node_name)
            return

        logger.info(
            "[%s] Waiting for node to report Ready (timeout=%.0fs)...",
            node_name,
            self.ready_timeout,
        )
        cmd = [
            "kubectl",
            "get",
            "node",
            node_name,
            "-o",
            'jsonpath={.status.conditions[?(@.type=="Ready")].status}',
        ]
        started = time.monotonic()
        while time.monotonic() - started < self.ready_timeout:
            res = run_command(cmd, runner=self.runner, timeout=10.0, check=False)
            if res.returncode == 0 and res.stdout.strip() == "True":
                logger.info("[%s] Node is Ready", node_name)
                return
            self.sleeper(3.0)

        raise FleetDeploymentError(
            f"Node {node_name} failed to report Ready within {self.ready_timeout}s"
        )

    def wait_postgres_ready(self) -> None:
        if self.dry_run:
            logger.info(
                "[homelab-01] [DRY RUN] Would wait for PostgreSQL clusters to be Ready"
            )
            return

        logger.info(
            "[homelab-01] Waiting for PostgreSQL clusters to report Ready (timeout=%.0fs)...",
            self.ready_timeout,
        )
        for namespace, cluster in POSTGRES_CLUSTERS:
            logger.info(
                "[homelab-01] Waiting for PostgreSQL cluster %s in %s...",
                cluster,
                namespace,
            )
            cmd = [
                "kubectl",
                "wait",
                "--for=condition=Ready",
                f"clusters.postgresql.cnpg.io/{cluster}",
                "-n",
                namespace,
                f"--timeout={int(self.ready_timeout)}s",
            ]
            run_command(cmd, runner=self.runner, timeout=self.ready_timeout + 5.0)

    def verify_dns_appliance(self, ip: str) -> None:
        if self.dry_run:
            logger.info("[%s] [DRY RUN] Would verify DNS resolution on port 53", ip)
            return

        logger.info("Verifying DNS responsiveness on %s:53...", ip)
        # AdGuard Home takes seconds to listen again after the switch restarts
        # it; one immediate probe rolled back healthy deploys of the appliance
        # (pipeline #12632, 2026-11-10).
        if not self.settled(lambda: self.dns_answers(ip)):
            raise FleetDeploymentError(
                f"DNS verification failed on {ip}: port 53 not reachable"
            )

    def dns_answers(self, ip: str) -> bool:
        cmd = ["dig", f"@{ip}", "homelab.internal", "+short", "+timeout=2"]
        try:
            res = run_command(cmd, runner=self.runner, timeout=5.0, check=False)
            if res.returncode == 0 and res.stdout.strip():
                logger.info("DNS verification passed via dig for %s", ip)
                return True
        except FleetDeploymentError as err:
            logger.warning(
                "DNS verification via dig failed, falling back to socket check: %s", err
            )
        if self.socket_checker(ip, 53, 3.0):
            logger.info("DNS verification passed via port 53 socket check for %s", ip)
            return True
        return False

    def settled(self, check: Callable[[], bool]) -> bool:
        """Retry a post-switch probe while activation restarts its services.

        A single probe right after switch-to-configuration can land while
        systemd is still restarting units, which failed a healthy NAS deploy.
        """
        for attempt in range(APPLIANCE_SETTLE_ATTEMPTS):
            if check():
                return True
            if attempt + 1 < APPLIANCE_SETTLE_ATTEMPTS:
                self.sleeper(3.0)
        return False

    def etcd_members(self) -> list[HostConfig]:
        result = run_command(
            [
                "kubectl",
                "get",
                "nodes",
                "-l",
                ETCD_MEMBER_SELECTOR,
                "-o",
                "jsonpath={.items[*].metadata.name}",
            ],
            runner=self.runner,
            timeout=15.0,
            check=False,
        )
        if result.returncode != 0:
            raise FleetDeploymentError(
                f"Cannot list etcd members: {result.stderr.strip()}"
            )
        names = result.stdout.split()
        unknown = sorted(set(names) - set(FLEET_HOSTS))
        if unknown:
            raise FleetDeploymentError(
                f"etcd members outside the fleet inventory: {', '.join(unknown)}"
            )
        return [FLEET_HOSTS[name] for name in names]

    def etcd_healthy(self, member: HostConfig) -> bool:
        result = run_command(
            self.ssh_command(member.ip, ETCD_HEALTH),
            runner=self.runner,
            timeout=15.0,
            check=False,
        )
        if result.returncode != 0:
            return False
        try:
            return json.loads(result.stdout).get("health") == "true"
        except (ValueError, AttributeError):
            return False

    def wait_etcd_quorum(self, host: HostConfig) -> None:
        """Hold an etcd member's deployment until every member is healthy."""
        members = self.etcd_members()
        if host.name not in {member.name for member in members}:
            return
        if self.dry_run:
            logger.info("[%s] [DRY RUN] Would wait for etcd member health", host.name)
            return
        started = time.monotonic()
        while True:
            unhealthy = [m.name for m in members if not self.etcd_healthy(m)]
            if not unhealthy:
                logger.info(
                    "[%s] etcd healthy on all %d members", host.name, len(members)
                )
                return
            if time.monotonic() - started >= self.ready_timeout:
                raise FleetDeploymentError(
                    f"etcd members not healthy within {self.ready_timeout:.0f}s: "
                    + ", ".join(unhealthy)
                )
            logger.info("[%s] Waiting for etcd health on %s", host.name, unhealthy)
            self.sleeper(5.0)

    def ssh_command(self, ip: str, remote: str) -> list[str]:
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
        if self.ssh_opts is not None:
            cmd.extend(self.ssh_opts)
        else:
            cmd.extend(
                shlex.split(os.getenv("NIX_SSHOPTS") or os.getenv("SSH_OPTS") or "")
            )
        return [*cmd, f"{self.ssh_user}@{ip}", remote]

    def nfs_serving(self, ip: str) -> bool:
        # CI containers are firewalled off NFS (woodpecker.nix drops 111/2049
        # from docker bridges), so check the server on the NAS itself.
        result = run_command(
            self.ssh_command(
                ip,
                "systemctl is-active --quiet nfs-server.service && "
                "ss -Hltn 'sport = :2049' | grep -q LISTEN",
            ),
            runner=self.runner,
            timeout=15.0,
            check=False,
        )
        return result.returncode == 0

    def verify_nas_appliance(self, ip: str) -> None:
        if self.dry_run:
            logger.info(
                "[%s] [DRY RUN] Would verify the NFS server and niks3 (port 8090)",
                ip,
            )
            return

        logger.info("Verifying NFS server on %s...", ip)
        if not self.settled(lambda: self.nfs_serving(ip)):
            raise FleetDeploymentError(
                f"NAS verification failed: NFS server not listening on {ip}:2049"
            )
        logger.info("NFS server check passed for %s", ip)

        cache = f"http://{ip}:8090/nix-cache-info"
        logger.info("Verifying niks3 binary cache on %s...", cache)
        if not self.settled(lambda: self.http_checker(cache, 5.0)):
            raise FleetDeploymentError(
                f"NAS verification failed: niks3 cache on {cache} not responding"
            )
        logger.info("niks3 binary cache check passed for %s", ip)

    def undisturbed(self, host: HostConfig) -> bool:
        """Whether the preview showed that the switch leaves pods running."""
        if disturbs_pods(self.previews.get(host.name, "")):
            return False
        logger.info("[%s] Switch leaves pods running; not draining", host.name)
        return True

    def cooldown(self, host_name: str) -> None:
        if self.dry_run or self.skip_cooldown or self.cooldown_seconds <= 0:
            return
        logger.info(
            "[%s] Cooling down for %.1fs before next operation...",
            host_name,
            self.cooldown_seconds,
        )
        self.sleeper(self.cooldown_seconds)

    def deploy_host(self, host: HostConfig) -> None:
        logger.info(
            "----------------------------------------------------------------------"
        )
        logger.info(
            "Starting deployment of %s (IP: %s, Type: %s, Order: %d)",
            host.name,
            host.ip,
            host.host_type,
            host.order,
        )
        logger.info(
            "----------------------------------------------------------------------"
        )

        is_k3s = host.host_type in K3S_TYPES
        is_stateful_k3s = host.host_type == "k3s-stateful"
        cordoned = False
        activation_attempted = False

        try:
            # Detect another writer before disrupting this host.
            if self.running_system(host) != self.prepared[host.name][0]:
                raise FleetDeploymentError(
                    f"{host.name} changed since preparation; retry deployment"
                )
            # A member may go down only while the other two are healthy.
            if is_k3s:
                self.wait_etcd_quorum(host)
            # 1. Cordon & drain a K3s node whose pods the switch disturbs
            if is_k3s and not self.skip_drain and not self.undisturbed(host):
                self.cordon_node(host.name)
                cordoned = True
                self.wait_for_jobs(host.name)
                self.drain_node(host.name, live_switch=True)

            # 2. Activate the already prepared closure.
            self.record_looping_before(host)
            activation_attempted = True
            self.rebuild_host(host)
            self.verify_host(host)
            if is_k3s:
                self.wait_etcd_quorum(host)

            # 3. Post-switch actions
            if is_k3s:
                if cordoned:
                    self.uncordon_node(host.name)
                    cordoned = False

                if is_stateful_k3s:
                    self.wait_postgres_ready()
                    bgp_ok, bgp_msg = verify_bgp_peer(runner=self.runner, timeout=15.0)
                    if not bgp_ok:
                        logger.warning(
                            "Post-switch BGP peer check warning on %s: %s",
                            host.name,
                            bgp_msg,
                        )
                    else:
                        logger.info("Post-switch Cilium BGP verified on %s", host.name)

            # 4. Cooldown
            self.cooldown(host.name)
            logger.info("Successfully completed deployment for %s", host.name)

        except Exception as err:
            logger.error(
                "[CIRCUIT BREAKER] Host %s failed during deployment: %s",
                host.name,
                err,
            )
            if activation_attempted and not self.dry_run:
                previous, desired = self.prepared[host.name]
                logger.warning("[%s] Restoring previous system %s", host.name, previous)
                try:
                    self.activate_system(host, previous)
                    self.prepared[host.name] = (previous, previous)
                    self.verify_host(host)
                    if cordoned:
                        self.uncordon_node(host.name)
                        cordoned = False
                    if is_stateful_k3s:
                        self.wait_postgres_ready()
                    logger.info("[%s] Previous system restored and verified", host.name)
                except Exception as recovery_error:
                    if is_k3s and not cordoned:
                        self.cordon_node(host.name)
                        cordoned = True
                    if is_k3s:
                        self.hold_cordon(host.name)
                    raise FleetDeploymentError(
                        f"Deployment failed on {host.name}: {err}; recovery failed: {recovery_error}. "
                        f"Host remains cordoned when applicable; restore {previous} before continuing."
                    ) from recovery_error
                finally:
                    self.prepared[host.name] = (previous, desired)
            # Safe recovery attempt: if node is still cordoned, uncordon it
            if cordoned:
                logger.info(
                    "[CIRCUIT BREAKER] Attempting to uncordon %s during recovery...",
                    host.name,
                )
                try:
                    self.uncordon_node(host.name)
                except Exception as uncordon_err:
                    logger.error(
                        "Failed to uncordon %s during recovery: %s",
                        host.name,
                        uncordon_err,
                    )
            raise

    def execute(self) -> dict[str, Any]:
        started = time.monotonic()
        results: list[dict[str, Any]] = []

        try:
            if not self.skip_preflight:
                self.run_preflight()

            self.evaluate_targets()
            changed = []
            for host in self.targets:
                if self.prepare_host(host):
                    changed.append(host)
                else:
                    if not self.dry_run and host.host_type in K3S_TYPES:
                        self.release_stale_cordon(host)
                    results.append(
                        {
                            "host": host.name,
                            "status": "unchanged",
                            "duration_seconds": 0.0,
                        }
                    )
            if not self.dry_run:
                # Preview every activation before the first switch, so a
                # host whose activation would fail stops the run while the
                # fleet is untouched. This replaced the separate dry-run
                # operation that preceded every deployment (about 3 minutes).
                for host in changed:
                    self.previews[host.name] = self.activate_system(
                        host, self.prepared[host.name][1], dry_run=True
                    )
            for host in changed:
                host_started = time.monotonic()
                self.deploy_host(host)
                results.append(
                    {
                        "host": host.name,
                        "ip": host.ip,
                        "type": host.host_type,
                        "status": "success",
                        "duration_seconds": round(time.monotonic() - host_started, 2),
                    }
                )

            total_duration = round(time.monotonic() - started, 2)
            logger.info(
                "=== Fleet deployment completed successfully in %.2fs ===",
                total_duration,
            )
            if not self.dry_run:
                hosts_str = ", ".join(h.name for h in self.targets)
                self.notify(
                    title="Fleet Deployment Succeeded",
                    message=f"Verified {len(self.targets)} host(s) ({hosts_str}); deployed {len(changed)}, unchanged {len(self.targets) - len(changed)} in {total_duration:.1f}s",
                    priority="default",
                    tags=["white_check_mark", "rocket"],
                )
            return {
                "status": "success",
                "dry_run": self.dry_run,
                "total_duration_seconds": total_duration,
                "hosts": results,
            }
        except Exception as err:
            self.notify(
                title="[ALERT] Fleet Deployment Halted",
                message=f"Circuit breaker halted deployment: {err}",
                priority="urgent",
                tags=["rotating_light", "warning"],
            )
            raise
        finally:
            for name, root in self.roots.items():
                try:
                    run_command(
                        self.ssh_command(
                            FLEET_HOSTS[name].ip, shlex.join(["rm", "-rf", "--", root])
                        ),
                        runner=self.runner,
                        timeout=30.0,
                    )
                except FleetDeploymentError as error:
                    logger.warning(
                        "[%s] Could not remove temporary GC roots: %s", name, error
                    )


def marked_cordons(runner: Runner) -> set[str]:
    """Nodes still cordoned with the deployer's mark."""
    result = run_command(
        ["kubectl", "get", "nodes", "-o", "json"], runner=runner, timeout=30.0
    )
    try:
        nodes = json.loads(result.stdout).get("items", [])
    except (ValueError, AttributeError) as error:
        raise FleetDeploymentError(f"Cannot read nodes: {error}") from error
    return {
        node["metadata"]["name"]
        for node in nodes
        if node.get("spec", {}).get("unschedulable")
        and node["metadata"].get("annotations", {}).get(CORDON_MARK) == "true"
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Automated rolling fleet deployment orchestrator for homelab hosts."
    )
    parser.add_argument(
        "--target",
        dest="targets",
        action="append",
        help="Deploy only specified host(s). Can be specified multiple times or comma-separated.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate rolling deployment using dry-activate and client dry-runs.",
    )
    parser.add_argument(
        "--skip-preflight",
        action="store_true",
        help="Skip pre-flight connectivity and node readiness checks.",
    )
    parser.add_argument(
        "--skip-drain",
        action="store_true",
        help="Skip cordon and drain steps on K3s nodes.",
    )
    parser.add_argument(
        "--skip-cooldown",
        action="store_true",
        help="Skip cooldown waiting periods between hosts.",
    )
    parser.add_argument(
        "--cooldown-seconds",
        type=float,
        default=0.0,
        help="Optional extra delay after verified activation (default: 0).",
    )
    parser.add_argument(
        "--drain-timeout",
        type=float,
        default=DRAIN_TIMEOUT,
        help=f"Timeout in seconds for kubectl drain (default: {DRAIN_TIMEOUT}).",
    )
    parser.add_argument(
        "--ready-timeout",
        type=float,
        default=180.0,
        help="Timeout in seconds for node and workload readiness (default: 180.0).",
    )
    parser.add_argument(
        "--ssh-user",
        default="rupan",
        help="SSH username for remote targets (default: rupan).",
    )
    parser.add_argument(
        "--flake-path",
        default="./flake",
        help="Path to the NixOS flake (default: ./flake).",
    )
    parser.add_argument(
        "--lock-file",
        default="/tmp/deploy-fleet.lock",
        help="Path to the deployment lockfile (default: /tmp/deploy-fleet.lock).",
    )
    parser.add_argument(
        "--ntfy-topic",
        default=os.getenv("NTFY_TOPIC"),
        help="ntfy topic to send notifications to (default: $NTFY_TOPIC or homelab-alerts).",
    )
    parser.add_argument(
        "--ntfy-url",
        default=os.getenv("NTFY_URL"),
        help="ntfy server URL (default: $NTFY_URL or https://ntfy.rupan.dev).",
    )
    parser.add_argument(
        "--ntfy-token",
        default=os.getenv("NTFY_TOKEN"),
        help="Bearer token for ntfy authentication (default: $NTFY_TOKEN).",
    )
    parser.add_argument(
        "--no-notify",
        action="store_true",
        help="Disable ntfy push notifications.",
    )
    parser.add_argument(
        "--ssh-opts",
        default=None,
        help="Extra SSH options or flags (default: $NIX_SSHOPTS or $SSH_OPTS).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output structured JSON results upon completion.",
    )
    parser.add_argument(
        "--heal-cordons",
        action="store_true",
        help="Deploy nothing; release cordons a killed deployment left on "
        "healthy hosts already running the desired system.",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    runner: Runner = subprocess.run,
    sleeper: Sleeper = time.sleep,
    socket_checker: SocketChecker = default_socket_checker,
    http_checker: HttpChecker = default_http_checker,
    notifier: Notifier | None = None,
) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        targets = parse_targets(args.targets)
    except FleetDeploymentError as err:
        logger.error("Configuration error: %s", err)
        return 2

    ssh_opts_raw = args.ssh_opts or os.getenv("NIX_SSHOPTS") or os.getenv("SSH_OPTS")
    ssh_opts = shlex.split(ssh_opts_raw) if ssh_opts_raw else None

    lock = FleetLock(
        Path(args.lock_file),
        metadata={
            "targets": [asdict(t) for t in targets],
            "dry_run": args.dry_run,
        },
    )

    if args.heal_cordons:
        return heal(args, targets, runner, ssh_opts)

    try:
        with lock, contextlib.ExitStack() as held:
            if not args.dry_run:
                held.enter_context(
                    ClusterLease(lease_holder("deploy-fleet"), runner=runner)
                )
            deployer = FleetDeployer(
                targets,
                dry_run=args.dry_run,
                skip_preflight=args.skip_preflight,
                skip_drain=args.skip_drain,
                skip_cooldown=args.skip_cooldown,
                cooldown_seconds=args.cooldown_seconds,
                drain_timeout=args.drain_timeout,
                ready_timeout=args.ready_timeout,
                ssh_user=args.ssh_user,
                flake_path=args.flake_path,
                runner=runner,
                sleeper=sleeper,
                socket_checker=socket_checker,
                http_checker=http_checker,
                enable_notifications=not args.no_notify,
                ntfy_topic=args.ntfy_topic,
                ntfy_url=args.ntfy_url,
                ntfy_token=args.ntfy_token,
                notifier=notifier,
                ssh_opts=ssh_opts,
            )
            result = deployer.execute()
            if args.json:
                print(json.dumps(result, indent=2))
            return 0
    except LockContentionError as err:
        logger.error(str(err))
        return 3
    except FleetDeploymentError as err:
        logger.error("Fleet deployment halted by circuit breaker: %s", err)
        return 1
    except Exception as err:
        logger.exception("Unexpected error during fleet deployment: %s", err)
        return 1


def heal(
    args: argparse.Namespace,
    targets: list[HostConfig],
    runner: Runner,
    ssh_opts: list[str] | None,
) -> int:
    """--heal-cordons: a no-op unless a marked cordon exists and no run is live."""
    try:
        if not marked_cordons(runner):
            logger.info("No cordon left by a deployment")
            return 0
        with ClusterLease(lease_holder("deploy-fleet heal"), runner=runner):
            result = FleetDeployer(
                targets,
                skip_preflight=True,
                ssh_user=args.ssh_user,
                flake_path=args.flake_path,
                runner=runner,
                enable_notifications=False,
                ssh_opts=ssh_opts,
            ).heal_cordons()
    except LockContentionError as err:
        # A live deployment owns its cordons and releases them itself.
        logger.info("Deployment in progress, not healing: %s", err)
        return 0
    except FleetDeploymentError as err:
        logger.error("Cannot heal cordons: %s", err)
        return 1
    if args.json:
        print(json.dumps(result, indent=2))
    # A cordon kept on a host that is not healthy needs attention.
    return 1 if result["kept"] else 0


if __name__ == "__main__":
    sys.exit(main())
