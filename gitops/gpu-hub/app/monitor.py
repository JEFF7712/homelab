"""Cluster-only metrics and readiness. Liveness is independent of remote APIs."""

from __future__ import annotations

import json
import shutil
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

SENSORS = {
    "temperature_c": 150,
    "power_w": 5000,
    "utilization_pct": 100,
    "free_vram_mib": 1048576,
    "gpu_total_mib": 1048576,
}


def sanitize(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    result: dict[str, Any] = {}
    for sensor, maximum in SENSORS.items():
        value = data.get(sensor)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and 0 <= value <= maximum
        ):
            result[sensor] = value
    for sensor in ("compute_capability", "driver"):
        if isinstance(data.get(sensor), str):
            result[sensor] = data[sensor][:40]
    return result


def ages(hub: Any) -> tuple[float, float]:
    now = time.monotonic()
    return (
        now - hub.last_schedule,
        now - hub.last_reconcile if hub.last_reconcile is not None else 0.0,
    )


def ready(hub: Any) -> bool:
    scheduling, reconciling = ages(hub)
    return scheduling < 30 and reconciling < 120


def metrics(hub: Any, total_quota: int) -> bytes:
    scheduling, reconciling = ages(hub)
    now = hub.clock()
    gauges = {
        "scheduler_age_seconds": scheduling,
        "reconcile_age_seconds": reconciling,
        "disk_free_bytes": shutil.disk_usage(hub.data).free,
        "storage_quota_bytes": total_quota,
        "storage_used_bytes": sum(
            hub.used(p["name"]) for p in hub.all("select name from people")
        ),
        "oldest_wait_seconds": hub.one(
            "select coalesce(?-min(created),0) n from jobs where state='queued'", now
        )["n"],
        "oldest_start_seconds": hub.one(
            "select coalesce(?-min(assigned),0) n from jobs where state='starting'", now
        )["n"],
        "interruptions": hub.one("select coalesce(sum(interruptions),0) n from jobs")[
            "n"
        ],
        "delivery_failures_hour": hub.one(
            "select count(*) n from jobs where finished>? and state='failed' and (reason like '%upload%' or reason like '%result%')",
            now - 3600,
        )["n"],
    }
    for row in hub.all(
        "select machine,readings from telemetry join machines on name=machine where last_seen>?",
        now - 90,
    ):
        for sensor, value in sanitize(json.loads(row["readings"])).items():
            if sensor in SENSORS:
                gauges[f'lender_{sensor}{{machine="{row["machine"]}"}}'] = value
    for check in hub.all("select machine,submitted,passed,state from health_checks"):
        label = f'{{machine="{check["machine"]}"}}'
        gauges["probe_failed" + label] = int(check["state"] == "failed")
        gauges["probe_age_seconds" + label] = max(
            0, now - (check["passed"] or check["submitted"])
        )
    for outcome in ("done", "failed", "interrupted", "canceled"):
        gauges[f'attempts_hour{{outcome="{outcome}"}}'] = hub.one(
            "select count(*) n from attempts where ended>? and outcome=?",
            now - 3600,
            outcome,
        )["n"]
    gauges["oldest_upload_seconds"] = hub.one(
        "select coalesce(?-min(d.started),0) n from deliveries d join jobs j on d.job=j.id and d.attempt=j.attempt where d.verified is null and j.state='running'",
        now,
    )["n"]
    for state in ("queued", "starting", "running", "done", "failed", "canceled"):
        gauges[f'jobs{{state="{state}"}}'] = hub.one(
            "select count(*) n from jobs where state=?", state
        )["n"]
    for row in hub.all("select name,last_seen from machines"):
        gauges[f'machine_age_seconds{{machine="{row["name"]}"}}'] = max(
            0, now - row["last_seen"]
        )
    return "".join(
        f"gpu_pool_{key} {value}\n" for key, value in gauges.items()
    ).encode()


def serve(hub: Any, total_quota: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def do_GET(self) -> None:
            if self.path != "/metrics":
                return self.send_error(404)
            data = metrics(hub, total_quota)
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    HTTPServer(("0.0.0.0", 9091), Handler).serve_forever()
