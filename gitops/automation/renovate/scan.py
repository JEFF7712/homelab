"""Retry a rate-limited scan once, without pruning the deferred images' PRs."""

import json
import os
import subprocess
import sys

DEFERRED_IMAGES = (
    "ghcr.io/immich-app/immich-server",
    "ghcr.io/immich-app/immich-machine-learning",
    "lscr.io/linuxserver/radarr",
)


def scan(extra: dict[str, str]) -> tuple[int, bool]:
    limited = False
    failed = False
    with subprocess.Popen(
        ["renovate"],
        env={**os.environ, "LOG_FORMAT": "json", **extra},
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdout is not None
        for line in process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                print(line, end="", flush=True)
                continue
            # Keep the spaced JSON result field consumed by cluster-sentinel.
            print(json.dumps(event), flush=True)
            if not isinstance(event, dict):
                continue
            if (
                event.get("msg") == "Host error"
                and event.get("packageName") in DEFERRED_IMAGES
            ):
                message = (event.get("err") or {}).get("message", "")
                if message.startswith("Registry auth probe ") and message.endswith(
                    "failed with status 429"
                ):
                    limited = True
            if event.get("result") == "external-host-error":
                failed = True
    return process.returncode or int(failed), limited and failed


def main() -> int:
    status, retry = scan({})
    if not retry:
        return status
    print(
        "Registry rate limit. Deferring Immich and Radarr until the next full scan.",
        flush=True,
    )
    return scan(
        {
            "RENOVATE_IGNORE_DEPS": ",".join(DEFERRED_IMAGES),
            "RENOVATE_PRUNE_STALE_BRANCHES": "false",
        }
    )[0]


if __name__ == "__main__":
    sys.exit(main())
