"""Pull deployment of main's CI-built system for the Homelab MCP deploy_host operation.

The homelab-ops server reaches this script only through the mcp-deploy SSH
forced command (`dispatch`). It never names a store path: the host resolves
main's tip on Forgejo, requires a successful combined CI status, evaluates its
own toplevel from that exact revision and only substitutes it from the binary
cache (an opaque store path cannot be built locally).

`run` is the root half, started by the mcp-host-deploy unit. It activates with
`switch-to-configuration test` in a transient unit, checks for newly failed
units, then waits for the operations server to confirm over SSH. Without the
confirmation, or on any failure, it restores the previously running system.
Only a confirmed system becomes the boot default.
"""

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

FORGEJO = "https://git.rupan.dev"
REPO = "JEFF7712/homelab"
REV = re.compile("[0-9a-f]{40}")
COMMAND = re.compile(f"preview|status|(apply|confirm) {REV.pattern}")
HOST = os.environ.get("MCP_DEPLOY_HOST", "")
TOKEN_FILE = os.environ.get("MCP_DEPLOY_TOKEN_FILE", "")
SOURCE_USER = os.environ.get("MCP_DEPLOY_SOURCE_USER", "homelab-ci-source")
REQUESTS = os.environ.get("MCP_DEPLOY_REQUEST_DIR", "/run/mcp-deploy")
STATE = os.environ.get("MCP_DEPLOY_STATE_DIR", "/run/mcp-host-deploy")
CONFIRM_SECONDS = int(os.environ.get("MCP_DEPLOY_CONFIRM_SECONDS", "180"))
SETTLE_SECONDS = int(os.environ.get("MCP_DEPLOY_SETTLE_SECONDS", "15"))
SWITCH_UNIT = "mcp-host-deploy-switch"
FLEET_SWITCH_UNIT = "homelab-fleet-switch.service"
NIX = ["nix", "--extra-experimental-features", "nix-command flakes"]
DIFF_LIMIT = 8000
DATA_MARK = "etc/homelab/data-layout"


class Refusal(Exception):
    pass


def token() -> str:
    with open(TOKEN_FILE) as handle:
        value = handle.read().strip()
    if not value:
        raise Refusal("source token is empty")
    return value


def forgejo(path: str) -> dict:
    request = urllib.request.Request(
        f"{FORGEJO}/api/v1/repos/{REPO}{path}",
        headers={"Authorization": "token " + token()},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read(1 << 20))


def git_environment(directory: str) -> dict:
    """Let Nix's git fetcher authenticate without the token on a command line."""
    askpass = os.path.join(directory, "askpass")
    with open(askpass, "w") as handle:
        handle.write(
            "#!/bin/sh\n"
            'case "$1" in\n'
            f"  *Username*) printf '%s\\n' '{SOURCE_USER}' ;;\n"
            f'  *Password*) cat "{TOKEN_FILE}" ;;\n'
            "  *) exit 1 ;;\n"
            "esac\n"
        )
    os.chmod(askpass, 0o700)
    return dict(
        os.environ,
        GIT_ASKPASS=askpass,
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_NOSYSTEM="1",
    )


def resolve() -> tuple[str, str]:
    """main's tip and its toplevel, realised from the cache only."""
    if not re.fullmatch("[a-z0-9-]+", HOST):
        raise Refusal("host name is not configured")
    tip = forgejo("/branches/main")["commit"]["id"]
    if not REV.fullmatch(tip):
        raise Refusal("unexpected main revision")
    state = forgejo(f"/commits/{tip}/status").get("state")
    if state != "success":
        raise Refusal(f"main {tip[:12]} CI status is {state}, not success")
    flake = f"git+{FORGEJO}/{REPO}.git?ref=main&rev={tip}&dir=flake"
    attribute = f"nixosConfigurations.{HOST}.config.system.build.toplevel.outPath"
    with tempfile.TemporaryDirectory(prefix="mcp-deploy-") as directory:
        environment = git_environment(directory)
        target = subprocess.run(
            [*NIX, "eval", "--raw", f"{flake}#{attribute}"],
            check=True,
            capture_output=True,
            text=True,
            env=environment,
            timeout=900,
        ).stdout.strip()
    if not re.fullmatch(
        r"/nix/store/[0-9a-z]{32}-nixos-system-[A-Za-z0-9._+-]+", target
    ):
        raise Refusal("evaluation returned an unexpected path")
    # An opaque output path can only be substituted, never built here.
    realised = subprocess.run(
        ["nix-store", "--realise", target],
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if realised.returncode:
        raise Refusal(f"main {tip[:12]} is not in the binary cache yet")
    check_data_layout(current(), target)
    return tip, target


def data_layout(system: str) -> str:
    """Digest of the disk and NAS data modules a system was built from."""
    try:
        with open(os.path.join(system, DATA_MARK)) as handle:
            value = handle.read().strip()
    except OSError:
        value = ""
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise Refusal("the data layout digest is missing; deploy through the fleet")
    return value


def check_data_layout(running: str, target: str) -> None:
    """The fleet deployment gate holds these files for the operator's passkey.

    A system without the digest is refused rather than assumed unchanged."""
    if data_layout(target) != data_layout(running):
        raise Refusal(
            "main changes disk or NAS data config on this host: deliver it with "
            "the deploy-fleet operation, which asks Rupan for a passkey"
        )


def current() -> str:
    return os.path.realpath("/run/current-system")


def respond(data: dict) -> None:
    print(json.dumps(data))


def preview() -> None:
    try:
        tip, target = resolve()
    except Refusal as exc:
        return respond({"error": str(exc)})
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return respond({"error": "preview failed: " + type(exc).__name__})
    running = current()
    diff = ""
    if target != running:
        diff = subprocess.run(
            [*NIX, "store", "diff-closures", running, target],
            capture_output=True,
            text=True,
            timeout=120,
        ).stdout
    respond(
        {
            "rev": tip,
            "current": running,
            "target": target,
            "changed": target != running,
            "diff": diff[:DIFF_LIMIT]
            + ("\n[truncated]" if len(diff) > DIFF_LIMIT else ""),
        }
    )


def write_request(name: str, rev: str) -> None:
    temporary = os.path.join(REQUESTS, f".{name}.{os.getpid()}")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(rev)
    os.replace(temporary, os.path.join(REQUESTS, name))


def read_request(name: str) -> str | None:
    """Read a file the unprivileged user wrote without following links."""
    try:
        descriptor = os.open(os.path.join(REQUESTS, name), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    with os.fdopen(descriptor) as handle:
        value = handle.read(64).strip()
    return value if REV.fullmatch(value) else None


def status() -> None:
    try:
        with open(os.path.join(STATE, "state.json")) as handle:
            respond(json.load(handle))
    except (OSError, ValueError):
        respond({"phase": "idle"})


def dispatch() -> None:
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    if not COMMAND.fullmatch(command):
        sys.exit(64)
    verb, _, rev = command.partition(" ")
    if verb == "preview":
        return preview()
    if verb == "status":
        return status()
    if verb == "confirm":
        write_request("confirm", rev)
        return respond({"confirmed": rev})
    write_request("request", rev)
    os.execv(
        "/run/wrappers/bin/sudo",
        [
            "sudo",
            "-n",
            "--",
            os.environ["MCP_DEPLOY_SYSTEMCTL"],
            "--no-block",
            "start",
            "mcp-host-deploy.service",
        ],
    )


def record(phase: str, **fields: object) -> None:
    """Root writes state only in its own directory."""
    data = {"phase": phase, "time": int(time.time()), **fields}
    temporary = os.path.join(STATE, ".state.json")
    with open(temporary, "w") as handle:
        json.dump(data, handle)
    os.chmod(temporary, 0o644)
    os.replace(temporary, os.path.join(STATE, "state.json"))


def failed_units() -> set[str]:
    output = subprocess.run(
        ["systemctl", "list-units", "--failed", "--plain", "--no-legend"],
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout
    return {line.split()[0] for line in output.splitlines() if line.strip()}


def switch(system: str, action: str) -> int:
    """Activate in a transient unit, which no activation stops or restarts."""
    return subprocess.run(
        [
            "systemd-run",
            "--unit",
            SWITCH_UNIT,
            "--collect",
            "--wait",
            "--quiet",
            "--property",
            "TimeoutStartSec=20min",
            f"{system}/bin/switch-to-configuration",
            action,
        ],
        timeout=1500,
    ).returncode


def preflight() -> None:
    active = subprocess.run(
        ["systemctl", "is-active", "--quiet", FLEET_SWITCH_UNIT], timeout=30
    )
    if active.returncode == 0:
        raise Refusal("the fleet deployer is switching this host")
    zpool = "/run/current-system/sw/bin/zpool"
    if os.path.exists(zpool):
        health = subprocess.run(
            [zpool, "status", "-x"], capture_output=True, text=True, timeout=60
        )
        if health.returncode or health.stdout.strip() != "all pools are healthy":
            raise Refusal("ZFS pools are not healthy")


def run() -> None:
    rev = read_request("request")
    if rev is None:
        return record("failed", reason="no valid request")
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(REQUESTS, "confirm"))
    previous = current()
    record("checking", rev=rev, previous=previous)
    try:
        preflight()
        tip, target = resolve()
        if tip != rev:
            raise Refusal(f"main moved to {tip[:12]}; preview again")
    except Refusal as exc:
        return record("failed", rev=rev, reason=str(exc))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        return record("failed", rev=rev, reason="resolve failed: " + type(exc).__name__)
    if target == previous:
        return record("current", rev=rev, target=target)
    before = failed_units()
    record("activating", rev=rev, target=target, previous=previous)
    reason = None
    if switch(target, "test"):
        reason = "activation failed"
    else:
        time.sleep(SETTLE_SECONDS)
        new = sorted(failed_units() - before)
        if new:
            reason = "newly failed units: " + ", ".join(new[:10])
    if reason is None:
        deadline = int(time.time()) + CONFIRM_SECONDS
        record(
            "awaiting-confirm",
            rev=rev,
            target=target,
            previous=previous,
            deadline=deadline,
        )
        while read_request("confirm") != rev:
            if time.time() > deadline:
                reason = "no confirmation from the operations server"
                break
            time.sleep(2)
    if reason is not None:
        if switch(previous, "test"):
            return record(
                "failed",
                rev=rev,
                target=target,
                previous=previous,
                reason=reason + "; restoring the previous system also failed",
            )
        return record(
            "rolled-back", rev=rev, target=target, previous=previous, reason=reason
        )
    subprocess.run(
        ["nix-env", "-p", "/nix/var/nix/profiles/system", "--set", target],
        check=True,
        timeout=300,
    )
    if switch(target, "boot"):
        return record(
            "failed",
            rev=rev,
            target=target,
            previous=previous,
            reason="running the new system but installing the boot entry failed",
        )
    record("switched", rev=rev, target=target, previous=previous)


if __name__ == "__main__":
    actions = {"dispatch": dispatch, "run": run}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        sys.exit(64)
    actions[sys.argv[1]]()
