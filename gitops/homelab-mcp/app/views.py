"""Shape raw Kubernetes, log and backup data into what an agent acts on."""

import re
from datetime import UTC, datetime
from typing import Any

from summary import condition

ANSI = re.compile(r"\x1b?\[[0-9;]*m")
POD_SUFFIX = re.compile(r"(-[0-9]{6,})?(-[a-z0-9]{6,10})?-[a-z0-9]{5}$")
LINE = 600


def iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")


def shape(text: str) -> str:
    """The same failure with other paths, names and numbers has the same shape."""
    text = re.sub(r"\"[^\"]*\"|'[^']*'", "*", ANSI.sub("", text))
    text = re.sub(r"(?<![\w/])/\S+", "*", text)
    return re.sub(r"\b[0-9a-f-]{8,}\b|\d+", "#", text)[:200]


def cut(text: str) -> str:
    text = ANSI.sub("", text)
    return text if len(text) <= LINE else text[:LINE] + " [cut]"


def log_entries(rows: list[dict], limit: int, group: bool, more: bool) -> dict:
    """rows are newest first with time, message and optionally pod."""
    result: dict[str, Any] = {"lines_read": len(rows), "older_lines_exist": more}
    if not group:
        entries = [{**r, "message": cut(r["message"])} for r in rows[:limit]]
        return {**result, "shown": len(entries), "entries": entries}
    groups: dict[str, dict] = {}
    for row in rows:
        entry = groups.setdefault(
            shape(row["message"]),
            {"count": 0, "last": row["time"], "example": cut(row["message"])},
        )
        entry["count"] += 1
        entry["first"] = row["time"]
    ranked = sorted(groups.values(), key=lambda g: -g["count"])
    shown = ranked[:limit]
    return {**result, "distinct": len(ranked), "shown": len(shown), "groups": shown}


def event_groups(items: list[dict], limit: int = 60) -> dict:
    """items are newest first."""
    groups: dict[tuple, dict] = {}
    for item in items:
        target = item.get("involvedObject") or {}
        name = target.get("name", "")
        base = POD_SUFFIX.sub("", name) if target.get("kind") == "Pod" else name
        message = item.get("message") or ""
        key = (
            target.get("namespace"),
            target.get("kind"),
            base,
            item.get("reason"),
            shape(message),
        )
        entry = groups.setdefault(
            key,
            {
                "namespace": target.get("namespace"),
                "object": f"{target.get('kind')}/{name}",
                "type": item.get("type"),
                "reason": item.get("reason"),
                "message": cut(message),
                "count": 0,
                "last": item["when"],
            },
        )
        entry["count"] += item.get("count") or 1
        # One Event object already stands for every repeat since firstTimestamp.
        first = item.get("firstTimestamp") or item["when"]
        entry["first"] = min(entry.get("first", first), first)
    shown = list(groups.values())[:limit]
    return {"events": len(items), "distinct": len(groups), "groups": shown}


def ready(obj: dict) -> dict:
    found = condition(obj, "Ready")
    return {"ready": found.get("status") == "True", "message": found.get("message")}


def pod(obj: dict) -> dict:
    status = obj.get("status", {})
    containers = status.get("containerStatuses") or []
    waiting = [
        c["state"]["waiting"].get("reason")
        for c in containers + (status.get("initContainerStatuses") or [])
        if c.get("state", {}).get("waiting")
    ]
    return {
        "phase": status.get("phase"),
        "ready": f"{sum(bool(c.get('ready')) for c in containers)}/{len(containers)}",
        "restarts": sum(c.get("restartCount", 0) for c in containers),
        "waiting": waiting,
        "reason": status.get("reason"),
        "node": obj.get("spec", {}).get("nodeName"),
    }


def node(obj: dict) -> dict:
    status = obj.get("status", {})
    allocatable = status.get("allocatable", {})
    return {
        **ready(obj),
        "since": condition(obj, "Ready").get("lastTransitionTime"),
        "cordoned": bool(obj.get("spec", {}).get("unschedulable")),
        "pressure": [
            c["type"]
            for c in status.get("conditions", [])
            if c["type"].endswith("Pressure") and c.get("status") == "True"
        ],
        "kubelet": status.get("nodeInfo", {}).get("kubeletVersion"),
        "cpu": allocatable.get("cpu"),
        "memory": allocatable.get("memory"),
        "addresses": [
            a["address"]
            for a in status.get("addresses", [])
            if a.get("type") == "InternalIP"
        ],
    }


def workload(obj: dict) -> dict:
    spec, status = obj.get("spec", {}), obj.get("status", {})
    wanted = status.get("desiredNumberScheduled", spec.get("replicas", 1))
    have = status.get("numberReady", status.get("readyReplicas", 0))
    template = spec.get("template", {}).get("spec", {})
    return {
        "ready": f"{have}/{wanted}",
        "images": [c["image"] for c in template.get("containers", [])],
    }


def job(obj: dict) -> dict:
    status = obj.get("status", {})
    failed = condition(obj, "Failed")
    return {
        **{k: status.get(k) for k in ("active", "succeeded", "failed", "startTime")},
        "completed": status.get("completionTime"),
        "failure": failed.get("reason") if failed.get("status") == "True" else None,
    }


def cronjob(obj: dict) -> dict:
    spec, status = obj.get("spec", {}), obj.get("status", {})
    return {
        "schedule": spec.get("schedule"),
        "timezone": spec.get("timeZone"),
        "suspended": bool(spec.get("suspend")),
        "last_run": status.get("lastScheduleTime"),
        "last_success": status.get("lastSuccessfulTime"),
    }


def generic(obj: dict) -> dict:
    """Small kinds: the few spec and status fields worth listing."""
    spec, status = obj.get("spec", {}), obj.get("status", {})
    picked = {k: spec.get(k) for k in ("type", "clusterIP", "storageClassName")}
    picked |= {
        k: status.get(k)
        for k in (
            "phase",
            "capacity",
            "notAfter",
            "instances",
            "readyInstances",
            "currentPrimary",
            "disruptionsAllowed",
            "lastAppliedRevision",
        )
    }
    if spec.get("ports"):
        picked["ports"] = [p.get("port") for p in spec["ports"]]
    if "rules" in spec:
        picked["hosts"] = [r.get("host") for r in spec["rules"]]
    if condition(obj, "Ready"):
        picked |= ready(obj)
    return picked


KINDS = {
    "Pod": pod,
    "Node": node,
    "Deployment": workload,
    "DaemonSet": workload,
    "StatefulSet": workload,
    "ReplicaSet": workload,
    "Job": job,
    "CronJob": cronjob,
}


def brief(obj: dict) -> dict:
    meta = obj["metadata"]
    if obj["kind"] == "Event":
        fields = {k: obj.get(k) for k in ("type", "reason", "message", "lastTimestamp")}
    else:
        fields = KINDS.get(obj["kind"], generic)(obj)
        fields["created"] = meta.get("creationTimestamp")
    row = {"namespace": meta.get("namespace"), "name": meta["name"], **fields}
    return {k: v for k, v in row.items() if v is not None and v != [] and v != ""}


LABELS = ("dataset", "host", "namespace", "cluster")


def fires_for(rule: dict, row: dict) -> bool:
    return any(
        alert.get("state") == "firing"
        and all(alert["labels"].get(k, row[k]) == row[k] for k in LABELS if k in row)
        for alert in rule.get("alerts") or []
    )


def backups(samples: list[dict], rules: list[dict], now: float) -> dict:
    """One row per backup, oldest first. Overdue is what its alert rule says."""
    rows: dict[tuple, dict] = {}
    for sample in samples:
        labels = sample["metric"]
        name = labels["__name__"]
        value = float(sample["value"][1])
        base = re.sub(r"_(result|status|success_timestamp_seconds)$", "", name)
        base = base.removesuffix("_last")
        base = re.sub(r"_last_(available|failed)_backup_timestamp$", "_backup", base)
        if "job" in labels and name.startswith("barman_"):
            labels = {**labels, "cluster": labels["job"].rpartition("/")[2]}
        where = {k: labels[k] for k in LABELS if k in labels}
        row = rows.setdefault((base, *where.items()), {"backup": base, **where})
        row.setdefault("_metrics", set()).add(name)
        if "timestamp" not in name:
            row["last_run"] = "ok" if value == 1 else "failed"
        elif value > 0:
            key = "last_failure" if "failed" in name else "last_success"
            row[key] = max(value, row.get(key, 0))
    result = []
    for row in rows.values():
        metrics = row.pop("_metrics")
        for key in ("last_success", "last_failure"):
            if key in row:
                if key == "last_success":
                    row["age_hours"] = round((now - row[key]) / 3600, 1)
                row[key] = iso(row[key])
        row["alerts"] = {
            r["name"]: "firing" if fires_for(r, row) else "ok"
            for r in rules
            if any(m in r["query"] for m in metrics)
        } or "no alert rule watches this, so judge its age yourself"
        result.append(row)
    result.sort(key=lambda r: -r.get("age_hours", float("inf")))
    return {
        "firing": [
            r
            for r in result
            if isinstance(r["alerts"], dict) and "firing" in r["alerts"].values()
        ],
        "backups": result,
    }


def alert_groups(items: list[dict]) -> list[dict]:
    """One row per alert name, critical first."""
    order = {"critical": 0, "warning": 1}
    groups: dict[str, dict] = {}
    for item in items:
        labels, notes = item["labels"], item.get("annotations", {})
        severity = labels.get("severity", "none")
        if severity not in order:
            continue
        entry = groups.setdefault(
            labels["alertname"],
            {
                "alert": labels["alertname"],
                "severity": severity,
                "since": item["startsAt"],
                "summary": cut(notes.get("summary") or notes.get("description", "")),
                "count": 0,
                "affected": [],
            },
        )
        entry["count"] += 1
        entry["since"] = min(entry["since"], item["startsAt"])
        hidden = {"alertname", "severity", "prometheus", "endpoint", "uid", "job"}
        if labels.get("job") == "kube-state-metrics":
            # These name the exporter, not what the alert is about.
            hidden |= {"instance", "service", "container"}
            if "kube-state-metrics" in labels.get("pod", ""):
                hidden |= {"pod"}
        affected = {k: v for k, v in labels.items() if k not in hidden}
        if len(entry["affected"]) < 5:
            entry["affected"].append(affected)
    return sorted(groups.values(), key=lambda g: (order[g["severity"]], g["since"]))
