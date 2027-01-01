"""Aggregate recent successful branch validations. Never persist raw logs."""

import base64
import json
import math
import re
import statistics
import sys
import time
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Any

BUDGETS = {"scoped": (25, 60), "full": (100, 180), "queue": (2, 15)}
LANES = {
    "python",
    "flake",
    "agent",
    "tests",
    "docs",
    "registry",
    "gitops",
    "tofu",
    "secrets",
    "home-assistant",
    "matrix",
    "nix",
    "topology",
    "nix-hosts",
}


def sample(pipeline: dict, workflow: dict, lines: list[str]) -> dict:
    queue = workflow["started"] - pipeline["created"]
    total = pipeline["finished"] - pipeline["created"]
    if not 0 <= queue <= total:
        raise ValueError("invalid workflow timestamps")
    fields = {
        "total": total,
        "queue": queue,
        "execution": total - queue,
        "substitutions": 0,
    }
    scope = "unknown"
    modules = {}
    for line in lines:
        if scope == "unknown" and (
            match := re.match(
                r"CI repository: (full|scoped|documentation|matrix) ", line
            )
        ):
            scope = match[1]
        if match := re.match(r"\s*(\d{1,6}\.\d)s exit=0 \S+/flake-", line):
            fields["slowest_flake_check"] = max(
                fields.get("slowest_flake_check", 0), float(match[1])
            )
        if line.startswith("copying path '/nix/store/"):
            fields["substitutions"] += 1
        if match := re.search(r"First timed command started ([0-9]{1,6}\.\d)s", line):
            fields["bootstrap"] = max(0, float(match[1]) - queue)
        if match := re.match(
            r"CI module (test_[a-z0-9_]{1,80}) (\d{1,5}\.\d{3})s", line
        ):
            if len(modules) < 512:
                modules[match[1]] = float(match[2])
        if match := re.match(
            r"\s*(\d{1,6}\.\d)s exit=0 \S+/(gate|check-[\w:-]+)\b", line
        ):
            lane = match[2].removeprefix("check-").split(":")[0]
            if lane in LANES:
                fields["lane_" + lane] = max(
                    fields.get("lane_" + lane, 0), float(match[1])
                )
            elif lane == "gate":
                for key, value in re.findall(
                    r"cgroup_(anon_peak|cpu_throttled)=([0-9]{1,9}(?:\.\d)?)", line
                ):
                    fields[key] = float(value)
    return {
        "scope": scope,
        "runner": int(workflow["agent_id"]),
        "fields": fields,
        "modules": modules,
    }


def summarize(rows: list[dict]) -> tuple[str, dict]:
    series = defaultdict(list)
    modules = defaultdict(list)
    output = []
    for suffix, description in {
        "collected_timestamp_seconds": "Unix time of the latest successful collection.",
        "samples": "Observations in the rolling pipeline window.",
        "seconds": "Duration in seconds over the rolling pipeline window.",
        "paths": "Nix store paths copied during validation.",
        "mib": "Peak anonymous cgroup memory in MiB.",
        "target_seconds": "Advisory latency objective in seconds.",
        "over_budget": "One when observed latency exceeds its advisory objective.",
    }.items():
        output.extend(
            [
                f"# HELP homelab_ci_{suffix} {description}",
                f"# TYPE homelab_ci_{suffix} gauge",
            ]
        )
    output.append(f"homelab_ci_collected_timestamp_seconds {int(time.time())}")
    for row in rows:
        for name, value in row["modules"].items():
            modules[name].append(value)
        for field, value in row["fields"].items():
            for runner in (
                ("all",) if row["scope"] == "delivery" else ("all", str(row["runner"]))
            ):
                series[row["scope"], runner, field].append(value)
            if field == "queue":
                series["all", "all", field].append(value)
    for (scope, runner, field), values in sorted(series.items()):
        labels = f'scope="{scope}",runner="{runner}",phase="{field}"'
        unit = {"substitutions": "paths", "anon_peak": "mib"}.get(field, "seconds")
        stats = (
            statistics.median(values),
            sorted(values)[math.ceil(len(values) * 0.95) - 1],
        )
        output.append(f"homelab_ci_samples{{{labels}}} {len(values)}")
        for i, q in enumerate(("p50", "p95")):
            tags = labels + f',stat="{q}"'
            output.append(f"homelab_ci_{unit}{{{tags}}} {stats[i]}")
            key = (
                scope
                if field == "total"
                else "queue"
                if field == "queue" and scope == "all"
                else ""
            )
            if runner == "all" and key in BUDGETS:
                limit = BUDGETS[key][i]
                output.append(f"homelab_ci_target_seconds{{{tags}}} {limit}")
                output.append(
                    f"homelab_ci_over_budget{{{tags}}} {int(stats[i] > limit)}"
                )
    return "\n".join(output) + "\n", {
        k: statistics.median(v) for k, v in modules.items()
    }


def collect(server: str, token: str, directory: Path) -> None:
    def get(path: str) -> Any:
        request = urllib.request.Request(
            f"{server}/api/repos/1/{path}", headers={"Authorization": "Bearer " + token}
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            return json.loads(response.read(32 * 1024 * 1024))

    cache = directory / "samples.json"
    history = json.loads(cache.read_text()) if cache.exists() else {}
    current = {}
    pipelines = {
        int(p["number"]): p
        for page in range(1, 11)
        for p in get(f"pipelines?perPage=50&page={page}")
    }
    for number, p in pipelines.items():
        if p["event"] != "push" or p["status"] != "success":
            continue
        key = f"{number}-{p['finished']}"
        if key not in history:
            flows = get(f"pipelines/{number}")["workflows"]
            if p["branch"] == "main" and not any(
                f["name"] == "main-backstop" for f in flows
            ):
                continue
            w = next((f for f in flows if f["name"] == "validation-v2"), None)
            if not w:
                continue
            step = next(
                (s for s in w["children"] if s["name"] == "validation-v2"), None
            )
            if not step:
                continue
            try:
                logs = get(f"logs/{number}/{int(step['id'])}")
                lines = [
                    base64.b64decode(e.get("data") or "").decode(errors="replace")
                    for e in logs
                ]
                if p["branch"] == "main":
                    reuse = re.search(
                        r"Reusing validation of the merged branch head from pipeline #(\d+)",
                        "\n".join(lines),
                    )
                    if not reuse:
                        continue
                    history[key] = {"branch": int(reuse[1])}
                else:
                    history[key] = sample(p, w, lines)
            except (ValueError, OSError):
                continue
        current[key] = history[key]
    rows = [r for r in current.values() if "scope" in r]
    for key, row in current.items():
        if "branch" not in row or row["branch"] not in pipelines:
            continue
        parent = int(key.split("-")[0])
        branch = pipelines[row["branch"]]
        if branch["branch"] == "main" or branch["event"] != "push":
            continue
        start = branch["created"]
        fields = {"push_to_main": pipelines[parent]["created"] - start}
        deployments = [
            d["finished"]
            for d in pipelines.values()
            if d["event"] == "deployment"
            and d["status"] == "success"
            and d["parent"] == parent
            and d["deploy_to"].startswith("deploy-")
        ]
        if deployments:
            fields["push_to_first_deploy"] = min(deployments) - start
        rows.append(
            {"scope": "delivery", "runner": "delivery", "modules": {}, "fields": fields}
        )
    metrics, modules = summarize(rows)
    for name, data in (
        ("samples.json", json.dumps(current)),
        ("modules.json", json.dumps(modules)),
        ("latency.prom", metrics),
    ):
        tmp = directory / (name + ".tmp")
        tmp.write_text(data)
        tmp.replace(directory / name)


if __name__ == "__main__":
    collect(
        "http://127.0.0.1:8000",
        Path(sys.argv[1]).read_text().strip(),
        Path("/run/woodpecker-latency"),
    )
