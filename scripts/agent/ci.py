"""Show the CI runs for a commit, with the log of each failing step."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from typing import Any

from .ship import Forgejo, ShipError, Woodpecker

FAILED = {"failure", "error", "killed"}


def steps(pipeline: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {**step, "workflow": workflow["name"]}
        for workflow in pipeline.get("workflows") or []
        for step in workflow.get("children") or []
    ]


def duration(item: dict[str, Any], now: float) -> str:
    if not item.get("started"):
        return "not started"
    seconds = int((item.get("finished") or now) - item["started"])
    return f"{seconds // 60}m{seconds % 60:02d}s"


def summarize(
    client: Woodpecker, pipeline: dict[str, Any], tail: int, step: str | None
) -> dict[str, Any]:
    """Failing steps with the end of their log, or one named step in full."""
    now = time.time()
    chosen = [
        item
        for item in steps(pipeline)
        if (item["name"] == step if step else item.get("state") in FAILED)
    ]
    logs = []
    for item in chosen:
        lines = client.step_log(pipeline["number"], item["id"]).splitlines()
        logs.append(
            {
                "workflow": item["workflow"],
                "step": item["name"],
                "state": item.get("state"),
                "log": "\n".join(lines if step else lines[-tail:]),
            }
        )
    return {
        "number": pipeline["number"],
        "event": pipeline.get("event"),
        "status": pipeline.get("status"),
        "commit": pipeline.get("commit"),
        "duration": duration(pipeline, now),
        "running": [
            f"{item['workflow']}/{item['name']} {duration(item, now)}"
            for item in steps(pipeline)
            if item.get("state") == "running"
        ],
        "steps": [item["name"] for item in steps(pipeline)],
        "logs": logs,
    }


def render(run: dict[str, Any]) -> str:
    lines = [
        f"#{run['number']} {run['event']} {run['status']} "
        f"{run['duration']} {str(run['commit'])[:12]}"
    ]
    lines.extend(f"  running: {item}" for item in run["running"])
    for item in run["logs"]:
        lines.append(f"--- {item['workflow']}/{item['step']} ({item['state']})")
        lines.append(item["log"])
    return "\n".join(lines)


def resolve(ref: str) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise ShipError(f"unknown commit or branch {ref}; fetch it, or use --pr N")
    return result.stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="just ci", description=__doc__)
    parser.add_argument(
        "target", nargs="?", default="HEAD", help="pipeline number, branch or commit"
    )
    parser.add_argument("--pr", type=int, help="use the head of this pull request")
    parser.add_argument("--step", help="print this step's whole log, failed or not")
    parser.add_argument("--tail", type=int, default=60, help="log lines per failure")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        client = Woodpecker()
        # An all-digit abbreviated commit is rarer than a pipeline number.
        if args.pr is None and args.target.isdigit() and len(args.target) < 40:
            numbers = [int(args.target)]
        else:
            sha = (
                Forgejo().call("GET", f"/pulls/{args.pr}")["head"]["sha"]
                if args.pr is not None
                else resolve(args.target)
            )
            numbers = [item["number"] for item in client.pipelines_for(sha)]
            if not numbers:
                raise ShipError(f"no recent CI run for {sha[:12]}; was it pushed?")
        runs = [
            summarize(client, client.pipeline(number), args.tail, args.step)
            for number in numbers
        ]
    except (ShipError, OSError) as error:
        print(f"ci: {error}", file=sys.stderr)
        return 2
    if args.step and not any(run["logs"] for run in runs):
        names = sorted({name for run in runs for name in run["steps"]})
        print(f"ci: no step {args.step}; steps: {', '.join(names)}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(runs, indent=2))
    else:
        print("\n".join(render(run) for run in runs))
    return int(any(run["status"] in FAILED for run in runs))


if __name__ == "__main__":
    sys.exit(main())
