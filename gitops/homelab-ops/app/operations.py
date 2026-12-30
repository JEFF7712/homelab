"""Closed set of operations. Build plans from current objects and use concurrency preconditions."""

import hashlib
import json
import re
import secrets
import ssl
import subprocess
import threading
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from redact import clean

TARGETS = json.loads(Path(__file__).with_name("targets.json").read_text())
DENIED = {
    "kube-system",
    "flux-system",
    "cert-manager",
    "cilium",
    "kube-public",
    "kube-node-lease",
}
KINDS = {
    "deployment": "apps/v1",
    "statefulset": "apps/v1",
    "daemonset": "apps/v1",
    "helmrelease": "helm.toolkit.fluxcd.io/v2",
    "kustomization": "kustomize.toolkit.fluxcd.io/v1",
    "cronjob": "batch/v1",
    "pod": "v1",
}
WORK = ["deployment", "statefulset", "daemonset"]
FLUX = ["helmrelease", "kustomization"]
HOST_OPS = {
    "restart_unit": ("unit", "service", "restart"),
    "start_timer": ("timer", "timer", "start"),
}
OPS = {
    **{key: [value[0]] for key, value in HOST_OPS.items()},
    "rollout_restart": WORK,
    "scale": WORK[:2],
    "delete_pod": ["pod"],
    "flux_reconcile": FLUX,
    "flux_suspend": FLUX,
    "flux_resume": FLUX,
    "run_cronjob_now": ["cronjob"],
}
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
NTFY = "http://ntfy-ntfy.observability.svc.cluster.local/homelab-alerts"
LOCK = threading.Lock()
writes: list[tuple[float, str]] = []


class Refused(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def schema(op: str) -> dict:
    fields = {
        "namespace": {"type": "string"},
        "name": {"type": "string"},
        "reason": {"type": "string", "minLength": 1, "maxLength": 300},
    }
    if op in HOST_OPS:
        del fields["namespace"], fields["name"]
        fields["host"] = {"type": "string", "enum": ["adguard-netbird-01"]}
        fields[HOST_OPS[op][0]] = {"type": "string"}
    if len(OPS[op]) > 1:
        fields["kind"] = {"type": "string", "enum": OPS[op]}
    if op == "scale":
        fields["replicas"] = {"type": "integer", "enum": [0, 1]}
    required = list(fields)
    fields["dry_run"] = {"type": "boolean", "default": True}
    if op == "flux_reconcile":
        fields["with_source"] = {"type": "boolean", "default": False}
    return {
        "type": "object",
        "properties": fields,
        "required": required,
        "additionalProperties": False,
    }


def validate(op: str, a: dict) -> str:
    if not isinstance(op, str) or op not in OPS or not isinstance(a, dict):
        raise Refused("Unknown operation")
    spec = schema(op)
    if set(spec["required"]) - a.keys() or a.keys() - spec["properties"].keys():
        raise Refused("Invalid arguments")
    for key, value in a.items():
        p = spec["properties"][key]
        if type(value) is not {"boolean": bool, "integer": int, "string": str}[
            p["type"]
        ] or ("enum" in p and value not in p["enum"]):
            raise Refused("Invalid argument")
    if (
        not a["reason"].strip()
        or len(a["reason"]) > 300
        or not a["reason"].isprintable()
    ):
        raise Refused("Supply a short printable reason")
    if op in HOST_OPS:
        field, suffix, _ = HOST_OPS[op]
        if a[field] not in [
            f"{unit}.{suffix}" for unit in TARGETS.get("hosts", {}).get(a["host"], [])
        ]:
            raise Refused("Forbidden host unit")
        return field
    ns, name = a["namespace"], a["name"]
    if ns in DENIED or not all(
        re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", v) for v in (ns, name)
    ):
        raise Refused("Forbidden target")
    kind = a.get("kind", OPS[op][0])
    if kind == "pod":
        if not any(TARGETS.get(k, {}).get(ns) for k in WORK):
            raise Refused("Forbidden namespace")
    elif name not in TARGETS.get(kind, {}).get(ns, []):
        raise Refused("Target is not allowed")
    if a.get("with_source"):
        raise Refused("No source is allowlisted. flux-system is denied.")
    return kind


def kube(path: str, method: str = "GET", body: dict | None = None) -> dict:
    headers = {
        "Authorization": "Bearer " + (SA / "token").read_text().strip(),
        "Content-Type": "application/merge-patch+json"
        if method == "PATCH"
        else "application/json",
    }
    req = urllib.request.Request(
        "https://kubernetes.default.svc" + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers=headers,
    )
    client = urllib.request.build_opener(
        NoRedirect(),
        urllib.request.HTTPSHandler(
            context=ssl.create_default_context(cafile=str(SA / "ca.crt"))
        ),
    )
    with client.open(req, timeout=10) as r:
        return json.loads(r.read(4096 * 1024))


def owner(obj: dict) -> dict:
    for ref in obj["metadata"].get("ownerReferences", []):
        if ref.get("controller") is True:
            return ref
    raise Refused("No owning controller")


def check_pod(ns: str, obj: dict) -> str:
    status = obj.get("status", {})
    waiting = [
        x.get("state", {}).get("waiting", {}).get("reason")
        for k in ("containerStatuses", "initContainerStatuses")
        for x in status.get(k, [])
    ]
    if not (
        status.get("phase") == "Unknown"
        or obj["metadata"].get("deletionTimestamp")
        or "CrashLoopBackOff" in waiting
    ):
        raise Refused("Pod is not stuck")
    ref = owner(obj)
    if ref["kind"] == "ReplicaSet":
        if not re.fullmatch("[a-z0-9-]+", ref["name"]):
            raise Refused("Invalid owner")
        rs = kube(f"/apis/apps/v1/namespaces/{ns}/replicasets/" + ref["name"])
        if ref["uid"] != rs["metadata"]["uid"]:
            raise Refused("Owner changed")
        ref = owner(rs)
    kind = ref["kind"].lower()
    if kind not in WORK or ref["name"] not in TARGETS.get(kind, {}).get(ns, []):
        raise Refused("Controller is not allowlisted")
    return ref["name"]


def plan(op: str, a: dict) -> tuple[str, str, dict, dict]:
    kind = validate(op, a)
    if op in HOST_OPS:
        host = a["host"]
        unit = a[kind]
        verb = HOST_OPS[op][2]
        details = {"host": host, "unit": unit, "operation": verb, "wait": False}
        return "SSH", host + "/" + unit, details, details
    ns, name = a["namespace"], a["name"]
    prefix = "/api/v1" if kind == "pod" else "/apis/" + KINDS[kind]
    path = f"{prefix}/namespaces/{ns}/{kind}s/{name}"
    obj = kube(path)
    meta = obj["metadata"]
    version = meta["resourceVersion"]
    patch = {"metadata": {"resourceVersion": version}}
    now = datetime.now(UTC).isoformat()
    if op == "delete_pod":
        controller = check_pod(ns, obj)
        return (
            "DELETE",
            path,
            {"preconditions": {"uid": meta["uid"], "resourceVersion": version}},
            {"controller": controller, "uid": meta["uid"], "grace": "default"},
        )
    if op == "run_cronjob_now":
        if obj.get("status", {}).get("active") or obj["spec"].get("suspend"):
            raise Refused("CronJob active or suspended")
        template = obj["spec"]["jobTemplate"]
        job = name + "-manual-" + secrets.token_hex(5)
        spec = template["spec"]
        body = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {
                "name": job,
                "namespace": ns,
                "labels": {"homelab-mcp/cronjob": name},
                "ownerReferences": [
                    {
                        "apiVersion": "batch/v1",
                        "kind": "CronJob",
                        "name": name,
                        "uid": meta["uid"],
                        "controller": True,
                    }
                ],
            },
            "spec": spec,
        }
        return (
            "POST",
            f"/apis/batch/v1/namespaces/{ns}/jobs",
            body,
            {
                "job": job,
                "cronjob": name,
                "version": version,
                "template_sha256": hashlib.sha256(
                    json.dumps(spec, sort_keys=True).encode()
                ).hexdigest(),
            },
        )
    if op == "rollout_restart":
        patch["spec"] = {
            "template": {
                "metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": now}}
            }
        }
    elif op == "scale":
        path += "/scale"
        patch["spec"] = {"replicas": a["replicas"]}
    elif op == "flux_reconcile":
        patch["metadata"]["annotations"] = {"reconcile.fluxcd.io/requestedAt": now}
    elif op in ("flux_suspend", "flux_resume"):
        patch["spec"] = {"suspend": op == "flux_suspend"}
    else:
        raise Refused("Unsupported operation")
    return "PATCH", path, patch, patch


def host_write(op: str, args: dict) -> None:
    field = validate(op, args)
    verb = HOST_OPS[op][2]
    try:
        subprocess.run(
            [
                "/usr/bin/ssh",
                "-F",
                "/dev/null",
                "-T",
                "-a",
                "-x",
                "-oBatchMode=yes",
                "-oIdentitiesOnly=yes",
                "-oStrictHostKeyChecking=yes",
                "-oGlobalKnownHostsFile=/dev/null",
                "-oUserKnownHostsFile=/app/known_hosts",
                "-oConnectTimeout=4",
                "-oClearAllForwardings=yes",
                "-i",
                "/keys/id_ed25519",
                "mcp-ops@10.0.30.10",
                verb + " " + args[field],
            ],
            check=True,
            timeout=15,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except subprocess.SubprocessError as exc:
        raise OSError("Host operation failed") from exc


def reserve(target: str) -> None:
    with LOCK:
        now = time.monotonic()
        writes[:] = [(t, k) for t, k in writes if now - t < 3600]
        if len(writes) >= 20 or any(target == k and now - t < 300 for t, k in writes):
            raise Refused("Write rate limited")
        writes.append((now, target))


def audit(event: dict) -> bool:
    line = json.dumps(event, separators=(",", ":"))
    print(line, flush=True)
    try:
        request = urllib.request.Request(
            NTFY,
            data=line.encode(),
            headers={
                "Authorization": "Bearer " + Path("/audit/token").read_text().strip(),
                "Title": "Homelab operations",
            },
        )
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=5) as r:
            return r.status == 200
    except OSError:
        return False


def invoke(caller: str, op: str, args: dict) -> dict:
    event = {
        "time": time.time(),
        "caller": caller,
        "op": op if isinstance(op, str) and op in OPS else "unknown",
        "result": "refused",
    }
    result = {"error": "Backend read or write failed"}
    try:
        validate(op, args)
        event["args"] = {
            k: clean(v) if isinstance(v, str) else v for k, v in args.items()
        }
        method, path, body, details = plan(op, args)
        dry = TARGETS.get("force_dry_run") is not False or args.get("dry_run", True)
        result = {"dry_run": dry, "method": method, "path": path, "action": details}
        if not dry:
            reserve(
                path.removesuffix("/scale")
                if method != "POST"
                else path + "/" + args["name"]
            )
            if not audit({**event, "result": "requested"}):
                raise Refused("Audit unavailable. No change made.")
            result = {
                "error": "Write did not return success. Check live state before retrying."
            }
            if method == "SSH":
                host_write(op, args)
            else:
                kube(path, method, body)
            result = {"dry_run": False, "action": details}
        event["result"] = "preview" if dry else "applied"
    except Refused as exc:
        result = {"error": str(exc)}
    except (KeyError, ValueError, OSError, TypeError, AttributeError):
        event["result"] = "backend_error"
    result["notified"] = audit(event)
    return {
        "isError": "error" in result,
        "content": [{"type": "text", "text": json.dumps(result)}],
    }
