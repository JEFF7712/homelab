#!/usr/bin/env python3
"""Forward personal GPU pool job transitions to a private mobile ntfy topic."""

import argparse
import http.client
import importlib
import json
import os
import re
import stat
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "gitops/gpu-hub/app"))
cli = importlib.import_module("gpu_pool_cli")
sys.path.pop(0)

STATES = ("queued", "starting", "running", "done", "failed", "canceled")


def settings(path: Path) -> dict[str, str]:
    with os.fdopen(os.open(path, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK)) as f:
        meta = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.getuid()
            or meta.st_mode & 0o077
        ):
            raise ValueError("expected private file")
        config = json.load(f)
    if (
        not isinstance(config, dict)
        or not all(
            isinstance(config.get(k), str)
            and re.fullmatch(r"[A-Za-z0-9_-]+", config[k])
            for k in ("owner", "topic", "ntfy_token")
        )
        or not re.fullmatch(r"gpu-pool-[a-z0-9_-]{8,54}", config["topic"])
    ):
        raise ValueError("invalid configuration")
    return config


def request(host: str, path: str, token: str, body: bytes | None = None) -> bytes:
    # HTTPSConnection never follows redirects with a bearer token.
    conn = http.client.HTTPSConnection(host, timeout=20)
    try:
        headers = {"Authorization": f"Bearer {token}", "User-Agent": "gpu-pool/notify"}
        if body is not None:
            headers.update(
                {
                    "Content-Type": "text/plain",
                    "Title": "GPU pool",
                    "Cache": "no",
                    "Firebase": "no",
                }
            )
        conn.request(
            "GET" if body is None else "POST", path, body=body, headers=headers
        )
        result = conn.getresponse()
        if result.status != 200:
            raise ValueError("server rejected request")
        return result.read(16 * 1024 * 1024)
    finally:
        conn.close()


def poll(config: dict[str, str], previous: dict[str, str] | None) -> dict[str, str]:
    api = cli.saved_api()
    if api.url != "https://gpu.rupan.dev":
        raise ValueError("unexpected pool URL")
    status = json.loads(request("gpu.rupan.dev", "/api/status", api.key))
    owner = config["owner"]
    if status["me"]["name"] != owner:
        raise ValueError("unexpected pool account")
    current = {
        item["id"]: item["state"]
        for item in status["jobs"]
        if item.get("mine") is True
        and item.get("owner") == owner
        and item["state"] in STATES
    }
    if previous is not None:
        changes = Counter(
            state for job, state in current.items() if previous.get(job) != state
        )
        if changes:
            text = ", ".join(f"{changes[s]} {s}" for s in STATES if changes[s])
            request(
                "ntfy.rupan.dev",
                "/" + config["topic"],
                config["ntfy_token"],
                text.encode(),
            )
    return current


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=cli.config_folder() / "notify.json"
    )
    args = parser.parse_args()
    try:
        config = settings(args.config)
    except (OSError, ValueError):
        sys.exit("Check your GPU notification settings and file permissions (0600).")
    previous = None
    while True:
        try:
            previous = poll(config, previous)
        except (
            cli.Failure,
            OSError,
            http.client.HTTPException,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ):
            print(
                "GPU notification poll or delivery failed. Check credentials and network.",
                file=sys.stderr,
            )
        time.sleep(30)


if __name__ == "__main__":
    main()
