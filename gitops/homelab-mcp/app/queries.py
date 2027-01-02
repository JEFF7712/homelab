"""The same closed schemas drive discovery and validation. Times are Unix seconds."""

import base64
import difflib
import json
import re
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import hosts
import summary
import views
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
# Left out on purpose: personal data or credentials. Their workload state still
# appears in cluster-wide lists, events and health_overview.
PRIVATE = {"automation", "identity", "immich", "secret-source", "vaultwarden"}
PRIVATE_PODS = ("immich-", "outreach-", "vaultwarden-", "authentik-")


class BadInput(ValueError):
    """A refusal whose text is safe and useful to return to the client."""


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
    "limit": (1, 500),
    "workload": NAME,
    "detail": ["summary", "full"],
    "group": bool,
    "previous": bool,
    "promql": r"[^\x00-\x1f]{1,2048}",
    "contains": r"[^\x00-\x1f]{1,256}",
    "range": (1, 604800),
    "step": (1, 604800),
}
HELP = {
    "workload": "Pod name prefix such as a Deployment, CronJob or Job name. Finds deleted pods too.",
    "group": "Merge lines that differ only in names, paths and numbers, with counts.",
    "detail": "summary (default) or the full object status.",
    "limit": "Most entries to return, newest first. Default 100.",
    "since": "Unix seconds.",
    "until": "Unix seconds.",
}
TOOLS = {
    "health_overview": (
        "Start here. Current problems only, across alerts, nodes, workloads, pods, jobs, Flux, backups, ZFS and main's CI.",
        "",
        "",
    ),
    **hosts.HOST_TOOLS,
    "ci_pipeline": (
        "main's CI state and, if main failed, its failed step's last 100 lines. With id: that Woodpecker run. With status=failure: the latest failed run on any branch.",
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
        "Age of every backup, oldest first, the alert rules that watch it, and restore drill evidence. With dataset: that restore drill only.",
        "",
        "dataset",
    ),
    "logs": (
        "Stored logs, including deleted pods and finished jobs. Give host (optional unit) or namespace (optional workload or pod). Literal contains. Max 24 hours.",
        "since",
        "until namespace workload pod container host unit contains limit group",
    ),
    "pod_logs": (
        "Current or previous container log tail.",
        "namespace pod",
        "container previous tail contains",
    ),
    "k8s_get": (
        "Objects as short rows, or one named object in full. Labels use key=value.",
        "kind",
        "namespace name labels detail",
    ),
    "k8s_describe": (
        "Object state and related events. Nodes and namespaces take no namespace.",
        "kind name",
        "namespace",
    ),
    "k8s_events": (
        "Kubernetes events, merged by object and message, newest first.",
        "since",
        "namespace type",
    ),
    "flux_status": ("Flux readiness and revision.", "kind", "name"),
    "deployed_revisions": (
        "Kustomization revisions vs the flux-system GitRepository source.",
        "",
        "name",
    ),
    "app_diag": (
        "What is wrong now in an app namespace, kept apart from what already recovered.",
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
        if key in HELP:
            props[key]["description"] = HELP[key]
    return {
        "type": "object",
        "properties": props,
        "required": required.split(),
        "additionalProperties": False,
    }


def listed(values: list[str]) -> str:
    return ", ".join(values)


def check_value(key: str, value: Any, prop: dict) -> None:
    expected = {"integer": int, "string": str, "boolean": bool}[prop["type"]]
    if type(value) is not expected:
        raise BadInput(f"{key} must be of type {prop['type']}.")
    if "enum" in prop and value not in prop["enum"]:
        if key == "namespace" and value in PRIVATE:
            raise BadInput(
                f"Namespace {value} is private, so this connector cannot read it. "
                "health_overview and cluster-wide k8s_get lists still show its state."
            )
        if key == "host":
            raise BadInput(
                f"No host reader there. Hosts: {listed(HOSTS)}. For other nodes use "
                "k8s_get kind=nodes, k8s_events or prom_query."
            )
        raise BadInput(f"{key} must be one of: {listed(prop['enum'])}.")
    if "pattern" in prop and (
        len(value) > prop["maxLength"] or not re.fullmatch(prop["pattern"], value)
    ):
        raise BadInput(f"{key} does not match {prop['pattern']}")
    if type(value) is int and not prop["minimum"] <= value <= prop["maximum"]:
        raise BadInput(f"{key} must be {prop['minimum']} to {prop['maximum']}.")


def validate(tool: str, args: dict) -> None:
    if not isinstance(tool, str) or tool not in TOOLS or not isinstance(args, dict):
        raise BadInput("Unknown tool or arguments that are not an object.")
    spec = schema(tool)
    missing = sorted(set(spec["required"]) - args.keys())
    if missing:
        raise BadInput(f"Missing: {listed(missing)}.")
    if args.keys() - spec["properties"].keys():
        raise BadInput(
            f"Unknown argument. {tool} accepts: {listed(list(spec['properties']))}."
        )
    for key, value in args.items():
        check_value(key, value, spec["properties"][key])
    if tool == "ci_pipeline" and "id" in args and "status" in args:
        raise BadInput("Give id or status, not both.")
    if tool == "config_diff":
        path = args["path"].lower()
        if any(
            x in path
            for x in ("secret", "sops", "credential", "token", "private", "password")
        ) or any(not k or k.startswith(".") for k in path.split("/")):
            raise BadInput("This connector does not read that path.")
    if tool == "journal" and not time.time() - 86400 <= args["since"] <= time.time():
        raise BadInput(f"since must be in the past 24 hours. Now: {int(time.time())}.")
    if tool in ("logs", "pod_logs") and args.get("pod", "").startswith(PRIVATE_PODS):
        raise BadInput("This connector does not read that app's logs.")
    if tool == "logs":
        check_logs(args)
    if tool == "app_diag" and args["name"] not in NS:
        if args["name"] in PRIVATE:
            check_value("namespace", args["name"], {"type": "string", "enum": NS})
        raise BadInput(f"name is the app's namespace, one of: {listed(NS)}.")
    if tool.startswith("k8s_") and "kind" in args:
        cluster = args["kind"] in ("nodes", "namespaces")
        if cluster and "namespace" in args:
            raise BadInput(f"{args['kind']} are cluster-wide. Leave out namespace.")
        if not cluster and "name" in args and "namespace" not in args:
            raise BadInput("A named object of this kind also needs its namespace.")


def check_logs(args: dict) -> None:
    if ("host" in args) == ("namespace" in args):
        raise BadInput("Give either host or namespace.")
    if "host" in args and args.keys() & {"pod", "container", "workload"}:
        raise BadInput("pod, container and workload go with namespace, not host.")
    if "unit" in args and "host" not in args:
        raise BadInput("unit goes with host.")
    if "pod" in args and "workload" in args:
        raise BadInput("Give pod or workload, not both.")
    now = int(time.time())
    until = args.get("until", now)
    if not args["since"] < until <= min(now, args["since"] + 86400):
        raise BadInput(
            f"The window must be at most 24 hours and end by now ({now}). "
            "For older logs give until as well."
        )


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
            and (obj["kind"], k) != ("Node", "images")
        },
        **views.KINDS.get(obj["kind"], lambda _: {})(obj),
    }


def timestamp(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def events(
    namespace: str = "", since: int = 0, type: str = "", about: str = ""
) -> dict:
    selector = about or ("type=" + type if type else "")
    items = kube("events", namespace, fieldSelector=selector)
    for item in items:
        item["when"] = (
            item.get("lastTimestamp")
            or item.get("eventTime")
            or item["metadata"]["creationTimestamp"]
        )
    items.sort(key=lambda x: timestamp(x["when"]), reverse=True)
    return views.event_groups([x for x in items if timestamp(x["when"]) >= since])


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


def stored_logs(a: dict) -> dict:
    labels = {
        ("hostname" if k == "host" else k): v
        for k, v in a.items()
        if k in ("host", "unit", "namespace", "pod", "container")
    }
    if "host" in a:
        labels["component"] = "system-journal"
    terms = [k + "=" + json.dumps(v) for k, v in labels.items()]
    if "namespace" in a and "pod" not in a:
        private = "|".join(PRIVATE_PODS)
        terms.append("pod!~" + json.dumps(f"({private}).*"))
    if "workload" in a:
        # Dots are the only special character a Kubernetes name can hold.
        prefix = a["workload"].replace(".", "[.]")
        terms.append("pod=~" + json.dumps(prefix + "(-.*)?"))
    query = "{" + ",".join(terms) + "}"
    if "contains" in a:
        # Filter in Loki: filtering afterwards misses matches past the newest lines.
        query += " |= " + json.dumps(a["contains"], ensure_ascii=False)
    limit = a.get("limit", 100)
    fetch = 2000 if a.get("group") else limit
    streams = read(
        "loki",
        "/loki/api/v1/query_range",
        query=query,
        start=a["since"] * 10**9,
        end=a.get("until", int(time.time())) * 10**9,
        limit=fetch,
    )["data"]["result"]
    rows = sorted(
        (
            (int(at), text, s["stream"].get("pod"))
            for s in streams
            for at, text in s["values"]
        ),
        key=lambda row: row[0],
        reverse=True,
    )
    show_pod = "namespace" in a and "pod" not in a
    return views.log_entries(
        [
            {
                "time": views.iso(at / 10**9),
                **({"pod": pod} if show_pod else {}),
                "message": text,
            }
            for at, text, pod in rows
        ],
        limit,
        a.get("group", False),
        len(rows) >= fetch,
    )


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
        groups = read("prom", "/api/v1/rules", type="alert")["data"]["groups"]
        rules = [
            {k: r.get(k) for k in ("name", "query", "alerts")}
            for g in groups
            for r in g["rules"]
            if re.search("backup|restore_drill", r["query"])
        ]
        samples = metric(
            '{__name__=~"homelab_restore_drill_last_(result|success_timestamp_seconds)'
            "|.+_backup_last_(status|success_timestamp_seconds)"
            '|barman_cloud_cloudnative_pg_io_last_(available|failed)_backup_timestamp"}'
        )
        dataset = a.get("dataset")
        return views.backups(
            [
                x
                for x in samples
                if not dataset or x["metric"].get("dataset") == dataset
            ],
            rules,
            time.time(),
        )
    if tool == "logs":
        return stored_logs(a)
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
        if main["state"] in ("success", "pending") and "status" not in a:
            return {
                "main": main,
                "message": "main has not failed. status=failure shows the latest failed run on any branch.",
            }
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
        result["is_main_tip"] = p.get("commit") == main["sha"]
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
    files: list[list[str]] = []
    missing: list[str] = []
    for key in ("ref_a", "ref_b"):
        try:
            content = read("forgejo", "/raw/" + a["path"], raw=True, ref=a[key])
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            content = None
            missing.append(key)
            try:
                read("forgejo", "/git/commits/" + a[key])
            except urllib.error.HTTPError as unknown:
                if unknown.code != 404:
                    raise
                raise BadInput(f"{key} is not a commit in this repository.") from None
            files.append([])
            continue
        if (
            len(content) > 131072
            or len(content.splitlines()) > 4000
            or "\x00" in content
        ):
            raise BadInput("The file is too large or not text.")
        files.append(content.splitlines())
    if len(missing) == 2:
        raise BadInput("The file exists in neither revision.")
    names = ["/dev/null" if k in missing else a[k] for k in ("ref_a", "ref_b")]
    return (
        "\n".join(
            difflib.unified_diff(
                *files, fromfile=names[0], tofile=names[1], lineterm=""
            )
        )
        or "No line changes"
    )


def workloads(namespace: str = "") -> list[dict]:
    return summary.workload_summary(
        [
            obj
            for k in ("deployments", "daemonsets", "statefulsets")
            for obj in kube(k, namespace)
        ]
    )


def broken(pod: dict) -> bool:
    return not pod["ready"] and pod["phase"] not in ("Failed", "Succeeded")


def app_diag(name: str) -> dict:
    rows = workloads(name)
    pods = summary.pod_problems(kube("pods", name))
    jobs = summary.job_problems(kube("cronjobs", name), kube("jobs", name))
    applied = flux("kustomizations", name)
    current = {
        "flux": [k for k in applied if not k["ready"]],
        "workloads": [w for w in rows if not w["healthy"]],
        "pods": [p for p in pods if broken(p)],
        "jobs": jobs,
    }
    return {
        "current_problems": {k: v for k, v in current.items() if v},
        "healthy_workloads": sum(w["healthy"] for w in rows),
        "revision": [k["revision"] for k in applied],
        "past_restarts_and_failures": [p for p in pods if not broken(p)],
        "recent_warnings": events(name, type="Warning"),
    }


def health_overview() -> dict:
    """Each part fails on its own, so one broken source cannot hide the rest."""

    def nodes() -> list:
        rows = [views.brief(n) for n in kube("nodes")]
        return [n for n in rows if not n["ready"] or n["cordoned"] or "pressure" in n]

    def relayed(tool: str) -> Any:
        return read("relay", "/observe", tool=tool, args="{}")

    def zfs() -> list:
        health = hosts.query("zfs_status", {})["health"].strip()
        return [] if health == "all pools are healthy" else [health]

    def ci() -> list:
        main = main_status()
        return [] if main["state"] in ("success", "pending") else [main]

    parts = {
        "alerts": lambda: views.alert_groups(relayed("alerts_active")),
        "nodes": nodes,
        "workloads": lambda: [w for w in workloads() if not w["healthy"]],
        "pods": lambda: list(filter(broken, summary.pod_problems(kube("pods")))),
        "jobs": lambda: summary.job_problems(kube("cronjobs"), kube("jobs")),
        "flux": lambda: [k for k in flux("kustomizations") if not k["ready"]],
        "backups": lambda: relayed("backup_status")["firing"],
        "zfs": zfs,
        "main_ci": ci,
    }
    problems, unchecked = {}, {}
    with ThreadPoolExecutor(3) as pool:
        futures = {key: pool.submit(part) for key, part in parts.items()}
        for key, future in futures.items():
            try:
                if rows := future.result():
                    problems[key] = rows
            except Exception as exc:  # noqa: BLE001
                unchecked[key] = type(exc).__name__
    return {
        "status": "problems" if problems else "incomplete" if unchecked else "ok",
        "problems": problems,
        "ok": [k for k in parts if k not in problems and k not in unchecked],
        "could_not_check": unchecked,
        "next": "app_diag for a namespace, logs for its history, host_overview and failed_units for a host.",
    }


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
        drills: dict[str, dict] = {}
        for key, value in evidence.items():
            drill, _, field = key.rpartition(".")
            if not dataset or drill == dataset:
                stamp = field in ("checked", "passed") and value.isdigit()
                drills.setdefault(drill, {})[field] = (
                    views.iso(int(value)) if stamp else value
                )
        return {**samples, "restore_drills": drills}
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
        full = a.get("detail", "full" if name else "summary") == "full"
        show = state if full else views.brief
        data = kube(**{k: v for k, v in a.items() if k != "detail"})
        return show(data) if name else list(map(show, data))
    if tool == "k8s_describe":
        obj = kube(**a)
        about = "involvedObject.uid=" + obj["metadata"]["uid"]
        if a["kind"] == "nodes":
            # Kubelet events carry the node's name as its uid.
            about = "involvedObject.kind=Node,involvedObject.name=" + name
        return {"object": state(obj), "events": events(ns, about=about)}
    if tool == "flux_status":
        return flux(**a)
    if tool == "deployed_revisions":
        return {
            "main": read("forgejo", "/branches/main")["commit"]["id"],
            "source": flux("gitrepositories", "flux-system"),
            "applied": flux("kustomizations", name),
        }
    if tool == "app_diag":
        return app_diag(name)
    if tool == "health_overview":
        return health_overview()
    raise ValueError
