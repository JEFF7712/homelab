"""The same closed schemas drive discovery and validation. Times are Unix seconds."""

import base64
import difflib
import json
import re
import time
from datetime import datetime
from typing import Any

import hosts
import summary
from backend import metric, read

NS = [
    "analytics",
    "ankibase",
    "apolline",
    "atuin",
    "backups",
    "bus-display",
    "canvas",
    "cert-manager",
    "cloudflare",
    "cluster-readers",
    "cnpg-system",
    "cr-demo",
    "darkbit",
    "default",
    "distrojeff",
    "external-secrets",
    "flux-system",
    "forgejo-mcp",
    "gpu-hub",
    "gpu-sam",
    "home-assistant",
    "homelab-mcp",
    "homelab-ops",
    "inference",
    "ism",
    "karakeep",
    "kube-node-lease",
    "kube-public",
    "kube-system",
    "led-matrix",
    "majorfinder",
    "media",
    "minecraft",
    "music-assistant",
    "music-studio",
    "nix",
    "nixagent",
    "observability",
    "obsidian",
    "offline",
    "photography",
    "pod-agent",
    "pulse",
    "reels",
    "residue",
    "romm",
    "rupan-dev",
    "rupanism",
    "soluble-rupan",
    "sovereign",
    "spatia",
    "storage",
    "uwagent",
    "voice",
]
HOSTS = list(hosts.ADDRESSES)
FLUX = {
    "kustomizations": "kustomize.toolkit.fluxcd.io/v1",
    "helmreleases": "helm.toolkit.fluxcd.io/v2",
    "gitrepositories": "source.toolkit.fluxcd.io/v1",
    "ocirepositories": "source.toolkit.fluxcd.io/v1",
}
GROUPS = {
    **FLUX,
    **dict.fromkeys(
        ["pods", "nodes", "services", "namespaces", "persistentvolumeclaims", "events"],
        "",
    ),
    **dict.fromkeys(
        ["deployments", "daemonsets", "statefulsets", "replicasets"], "apps/v1"
    ),
    "jobs": "batch/v1",
    "cronjobs": "batch/v1",
    "ingresses": "networking.k8s.io/v1",
    "poddisruptionbudgets": "policy/v1",
    "certificates": "cert-manager.io/v1",
    "clusters": "postgresql.cnpg.io/v1",
}
NAME = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*"
FIELDS = {
    "repo": ["homelab"],
    "id": (1, 2147483647),
    "status": ["failure"],
    "path": r"(?:gitops|config|flake|tofu|inventory|scripts)/[a-zA-Z0-9_./@+-]+[.](?:nix|py|yaml|yml|json|toml|tf|sh)",
    "ref_a": r"(?:main|[0-9a-f]{40})",
    "ref_b": r"(?:main|[0-9a-f]{40})",
    "pool": r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}",
    "priority": (0, 7),
    "host": HOSTS,
    "namespace": NS,
    "name": NAME,
    "pod": NAME,
    "container": NAME,
    "unit": r"[A-Za-z0-9@._:-]{1,96}\.(?:service|timer|socket|mount|target)",
    "severity": ["critical", "warning", "info"],
    "type": ["Normal", "Warning"],
    "alertname": r"[a-zA-Z_][a-zA-Z_0-9:]*",
    "dataset": NAME,
    "kind": list(GROUPS),
    "labels": r"[a-zA-Z0-9_./-]+=[a-zA-Z0-9_.-]+(?:,[a-zA-Z0-9_./-]+=[a-zA-Z0-9_.-]+)*",
    "since": (0, 4102444800),
    "until": (0, 4102444800),
    "tail": (1, 500),
    "previous": bool,
    "promql": r"[^\x00-\x1f]{1,2048}",
    "contains": r"[^\x00-\x1f]{1,256}",
    "range": (1, 604800),
    "step": (1, 604800),
}
TOOLS = {
    **hosts.HOST_TOOLS,
    "ci_pipeline": (
        "Woodpecker pipeline number, or main's combined commit status with its failed or killed run (else the latest failure in the last 50 homelab runs). Last 100 lines of first failed step.",
        "",
        "repo status id",
    ),
    "config_diff": (
        "Compare a homelab config file between main and full commit SHAs.",
        "path ref_a ref_b",
        "",
    ),
    "alerts_active": (
        "Firing alerts including fingerprints. Optional since filters startsAt.",
        "",
        "severity since",
    ),
    "alert_rule": (
        "Find the expression and annotations of a Prometheus alert.",
        "alertname",
        "",
    ),
    "prom_query": (
        "Instant or range PromQL. Range and step in seconds.",
        "promql",
        "range step",
    ),
    "backup_status": (
        "Last success and status of every backup, plus restore drill evidence. With dataset: that restore drill only.",
        "",
        "dataset",
    ),
    "logs": (
        "Loki journal by host and optional unit or pod by namespace and pod. Literal contains. Max 24 hours.",
        "since",
        "until namespace pod container host unit contains",
    ),
    "pod_logs": (
        "Current or previous container log tail.",
        "namespace pod",
        "container previous tail contains",
    ),
    "k8s_get": (
        "Sanitized object state or list. Labels use key=value.",
        "kind",
        "namespace name labels",
    ),
    "k8s_describe": ("Object state and related events.", "kind namespace name", ""),
    "k8s_events": ("Recent Kubernetes events.", "since", "namespace type"),
    "flux_status": ("Flux readiness and revision.", "kind", "name"),
    "deployed_revisions": (
        "Kustomization revisions vs the flux-system GitRepository source.",
        "",
        "name",
    ),
    "app_diag": (
        "Flux, workload, job and pod problems and warning events for an app namespace.",
        "name",
        "",
    ),
}


def schema(tool: str) -> dict:
    _, required, optional = TOOLS[tool]
    props = {}
    for key in (required + " " + optional).split():
        field = FIELDS[key]
        if tool == "flux_status" and key == "kind":
            field = list(FLUX)
        if isinstance(field, list):
            props[key] = {"type": "string", "enum": field}
        elif isinstance(field, tuple):
            props[key] = {"type": "integer", "minimum": field[0], "maximum": field[1]}
        elif field is bool:
            props[key] = {"type": "boolean"}
        else:
            props[key] = {
                "type": "string",
                "maxLength": 2048 if key == "promql" else 256,
                "pattern": "^" + field + "$",
            }
    return {
        "type": "object",
        "properties": props,
        "required": required.split(),
        "additionalProperties": False,
    }


def validate(tool: str, args: dict) -> None:
    if not isinstance(tool, str) or tool not in TOOLS or not isinstance(args, dict):
        raise ValueError
    spec = schema(tool)
    if set(spec["required"]) - args.keys() or args.keys() - spec["properties"].keys():
        raise ValueError
    for key, value in args.items():
        prop = spec["properties"][key]
        if (
            type(value)
            is not {"integer": int, "string": str, "boolean": bool}[prop["type"]]
        ):
            raise ValueError
        if "enum" in prop and value not in prop["enum"]:
            raise ValueError
        if "pattern" in prop and (
            len(value) > prop["maxLength"] or not re.fullmatch(prop["pattern"], value)
        ):
            raise ValueError
        if type(value) is int and not prop["minimum"] <= value <= prop["maximum"]:
            raise ValueError
    if tool == "ci_pipeline" and "id" in args and "status" in args:
        raise ValueError
    if tool == "config_diff":
        path = args["path"].lower()
        if any(
            x in path
            for x in ("secret", "sops", "credential", "token", "private", "password")
        ) or any(not k or k.startswith(".") for k in path.split("/")):
            raise ValueError
    if tool == "journal" and not time.time() - 86400 <= args["since"] <= time.time():
        raise ValueError
    if tool in ("logs", "pod_logs") and args.get("pod", "").startswith(
        ("immich-", "outreach-", "vaultwarden-", "authentik-")
    ):
        raise ValueError
    if tool == "logs":
        if "host" in args:
            if args.keys() & {"namespace", "pod", "container"}:
                raise ValueError
        elif "unit" in args or not {"namespace", "pod"} <= args.keys():
            raise ValueError
        now = int(time.time())
        if (
            not args["since"]
            < args.get("until", now)
            <= min(now, args["since"] + 86400)
        ):
            raise ValueError
    if tool == "app_diag" and args["name"] not in NS:
        raise ValueError
    if tool.startswith("k8s_") and "kind" in args:
        if args["kind"] in ("nodes", "namespaces"):
            if "namespace" in args:
                raise ValueError
        elif "name" in args and "namespace" not in args:
            raise ValueError


def kube(
    kind: str, namespace: str = "", name: str = "", labels: str = "", **params: Any
) -> Any:
    group = GROUPS[kind]
    path = "/apis/" + group if group else "/api/v1"
    if namespace:
        path += "/namespaces/" + namespace
    path += "/" + kind
    if name:
        return read("kube", path + "/" + name)
    if labels:
        params["labelSelector"] = labels
    result = read("kube", path, limit=500, **params)
    for obj in result["items"]:
        obj["kind"] = result["kind"].removesuffix("List")
    return result["items"]


def state(obj: dict) -> dict:
    meta = obj["metadata"]
    status = obj.get("status", {})
    return {
        "kind": obj["kind"],
        "metadata": {
            k: meta[k]
            for k in (
                "namespace",
                "name",
                "generation",
                "creationTimestamp",
                "ownerReferences",
                "labels",
            )
            if k in meta
        },
        "status": {
            k: v
            for k, v in status.items()
            if k not in ("inventory", "history", "managedFields")
        },
        "images": [c["image"] for c in obj.get("spec", {}).get("containers", [])],
    }


def timestamp(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def events(namespace: str = "", since: int = 0, type: str = "", uid: str = "") -> list:
    selector = "involvedObject.uid=" + uid if uid else ("type=" + type if type else "")
    items = kube("events", namespace, fieldSelector=selector)

    def when(x: dict) -> float:
        return timestamp(
            x.get("lastTimestamp")
            or x.get("eventTime")
            or x["metadata"]["creationTimestamp"]
        )

    return [
        {
            k: item.get(k)
            for k in (
                "lastTimestamp",
                "eventTime",
                "type",
                "reason",
                "message",
                "involvedObject",
            )
        }
        for item in sorted(items, key=when, reverse=True)
        if when(item) >= since
    ][:200]


def flux(kind: str, name: str = "") -> list:
    rows = []
    for obj in kube(kind):
        if name and obj["metadata"]["name"] != name:
            continue
        row = summary.kustomization_summary(obj)
        status = obj.get("status", {})
        row["namespace"] = obj["metadata"]["namespace"]
        row["revision"] = (
            row["revision"]
            or status.get("artifact", {}).get("revision")
            or status.get("lastAttemptedRevision")
        )
        rows.append(row)
    return rows


OBSERVATIONS = {"alerts_active", "alert_rule", "prom_query", "logs", "backup_status"}


def observe(tool: str, a: dict) -> Any:
    validate(tool, a)
    if tool not in OBSERVATIONS:
        raise ValueError
    if tool == "alerts_active":
        items = read(
            "alerts",
            "/api/v2/alerts",
            active="true",
            silenced="false",
            inhibited="false",
            unprocessed="false",
        )
        # Links and bookkeeping times make up most of the payload.
        return sorted(
            [
                {
                    k: v
                    for k, v in x.items()
                    if k not in ("generatorURL", "endsAt", "updatedAt")
                }
                for x in items
                if x["status"]["state"] == "active"
                and (
                    "severity" not in a or x["labels"].get("severity") == a["severity"]
                )
                and timestamp(x["startsAt"]) >= a.get("since", 0)
            ],
            key=lambda x: x["startsAt"],
            reverse=True,
        )[:100]
    if tool == "alert_rule":
        groups = read(
            "prom", "/api/v1/rules", type="alert", **{"rule_name[]": a["alertname"]}
        )["data"]["groups"]
        return [
            {
                k: r.get(k)
                for k in (
                    "name",
                    "query",
                    "duration",
                    "annotations",
                    "labels",
                    "health",
                )
            }
            for g in groups
            for r in g["rules"]
            if r["name"] == a["alertname"]
        ]
    if tool == "prom_query":
        return metric(a["promql"], a.get("range", 0), a.get("step", 60))
    if tool == "backup_status":
        return metric(
            '{__name__=~"homelab_restore_drill_last_(result|success_timestamp_seconds)'
            "|.+_backup_last_(status|success_timestamp_seconds)"
            '|barman_cloud_cloudnative_pg_io_last_(available|failed)_backup_timestamp"}'
        )
    if tool == "logs":
        labels = {
            ("hostname" if k == "host" else k): v
            for k, v in a.items()
            if k in ("host", "unit", "namespace", "pod", "container")
        }
        if "host" in a:
            labels["component"] = "system-journal"
        selector = (
            "{" + ",".join(k + "=" + json.dumps(v) for k, v in labels.items()) + "}"
        )
        streams = read(
            "loki",
            "/loki/api/v1/query_range",
            query=selector,
            start=a["since"] * 10**9,
            end=a.get("until", int(time.time())) * 10**9,
            limit=500,
        )["data"]["result"]
        return sorted(
            [v for s in streams for v in s["values"] if a.get("contains", "") in v[1]],
            reverse=True,
        )[:500]
    raise ValueError


FAILED = ("failure", "error")
LOG_TAIL = 100


def main_status() -> dict:
    """main's tip and each context of the combined status deploy_host gates on."""
    tip = read("forgejo", "/branches/main")["commit"]["id"]
    combined = read("forgejo", f"/commits/{tip}/status")
    return {
        "sha": tip,
        "state": combined.get("state"),
        "contexts": [
            {
                k: s.get(k)
                for k in (
                    "context",
                    "status",
                    "description",
                    "target_url",
                    "updated_at",
                )
            }
            for s in combined.get("statuses") or []
        ],
    }


def pipeline(a: dict) -> dict:
    number = a.get("id")
    main = None
    if number is None:
        main = main_status()
        recent = read("woodpecker", "/pipelines", perPage=50)
        # A killed run on main's tip fails its status as surely as a failed one.
        number = next(
            (
                p["number"]
                for p in recent
                if p.get("commit") == main["sha"] and p["status"] in (*FAILED, "killed")
            ),
            next((p["number"] for p in recent if p["status"] in FAILED), None),
        )
        if number is None:
            return {"message": "No failures in the last 50 pipelines", "main": main}
    number = int(number)
    p = read("woodpecker", f"/pipelines/{number}")
    result = {
        k: p.get(k)
        for k in ("number", "status", "commit", "branch", "started", "finished")
    }
    if main is not None:
        result["main"] = main
    for workflow in p.get("workflows") or []:
        for step in workflow.get("children") or []:
            if step.get("state") in ("failure", "error", "killed"):
                entries = read("woodpecker", f"/logs/{number}/{int(step['id'])}")
                lines = "\n".join(
                    base64.b64decode(e.get("data") or "").decode(errors="replace")
                    for e in entries or []
                ).splitlines()
                return {**result, "step": step["name"], "tail": lines[-LOG_TAIL:]}
    return result


def config_diff(a: dict) -> str:
    files = []
    for key in ("ref_a", "ref_b"):
        content = read("forgejo", "/raw/" + a["path"], raw=True, ref=a[key])
        if (
            len(content) > 131072
            or len(content.splitlines()) > 4000
            or "\x00" in content
        ):
            raise ValueError
        files.append(content.splitlines())
    return (
        "\n".join(
            difflib.unified_diff(
                *files, fromfile=a["ref_a"], tofile=a["ref_b"], lineterm=""
            )
        )
        or "No line changes"
    )


def run(tool: str, a: dict) -> Any:
    validate(tool, a)
    ns = a.get("namespace", "")
    name = a.get("name", "")
    if tool == "ci_pipeline":
        return pipeline(a)
    if tool == "config_diff":
        return config_diff(a)
    if tool in hosts.HOST_TOOLS:
        return hosts.query(tool, a)
    if tool in OBSERVATIONS:
        samples = read("relay", "/observe", tool=tool, args=json.dumps(a))
        if tool != "backup_status":
            return samples
        dataset = a.get("dataset")
        evidence = read(
            "kube", "/api/v1/namespaces/backups/configmaps/restore-drill-evidence"
        )["data"]
        return {
            "metrics": [
                x
                for x in samples
                if not dataset or x["metric"].get("dataset") == dataset
            ],
            "evidence": {
                k: v
                for k, v in evidence.items()
                if not dataset or k.startswith(dataset + ".")
            },
        }
    if tool == "pod_logs":
        params = {"container": a["container"]} if "container" in a else {}
        text = read(
            "kube",
            f"/api/v1/namespaces/{ns}/pods/{a['pod']}/log",
            raw=True,
            previous=str(a.get("previous", False)).lower(),
            tailLines=a.get("tail", 100),
            timestamps="true",
            **params,
        )
        return [x for x in text.splitlines()[-500:] if a.get("contains", "") in x]
    if tool == "k8s_events":
        return events(**a)
    if tool == "k8s_get":
        data = kube(**a)
        return state(data) if name else list(map(state, data))
    if tool == "k8s_describe":
        obj = kube(**a)
        return {"object": state(obj), "events": events(ns, uid=obj["metadata"]["uid"])}
    if tool == "flux_status":
        return flux(**a)
    if tool == "deployed_revisions":
        return {
            "main": read("forgejo", "/branches/main")["commit"]["id"],
            "source": flux("gitrepositories", "flux-system"),
            "applied": flux("kustomizations", name),
        }
    if tool == "app_diag":
        pods = kube("pods", name)
        return {
            "flux": flux("kustomizations", name),
            "workloads": summary.workload_summary(
                [
                    obj
                    for k in ("deployments", "daemonsets", "statefulsets")
                    for obj in kube(k, name)
                ]
            ),
            "pods": summary.pod_problems(pods),
            "jobs": summary.job_problems(kube("cronjobs", name), kube("jobs", name)),
            "warnings": events(name, type="Warning"),
        }
    raise ValueError
