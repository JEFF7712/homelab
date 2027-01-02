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
    "external-secrets",
    "secret-source",
    "cnpg-system",
    "storage",
    "cloudflare",
    "identity",
    "vaultwarden",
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
DEPLOY = "deploy_host"
REV = re.compile("[0-9a-f]{40}")
# Host phases that mean a deploy of the requested revision is still running.
ACTIVE = {"checking", "activating", "awaiting-confirm"}
DONE = {"current", "switched", "rolled-back", "failed"}
OPS = {
    **{key: [value[0]] for key, value in HOST_OPS.items()},
    DEPLOY: ["host"],
    "rollout_restart": WORK,
    "scale": WORK[:2],
    "delete_pod": ["pod"],
    "flux_reconcile": FLUX,
    "flux_suspend": FLUX,
    "flux_resume": FLUX,
    "run_cronjob_now": ["cronjob"],
}
DESCRIPTIONS = {
    "restart_unit": "Restart one allowlisted systemd unit on a host. Returns once systemd accepts it, not when it finishes.",
    "start_timer": "Turn on a timer's schedule. It does not run the service now: use restart_unit for that.",
    DEPLOY: "Deploy main to one host. A preview evaluates the system and can take 30 seconds.",
    "rollout_restart": "Restart an app's pods.",
    "scale": "Set a deployment to 0 or 1 replicas.",
    "delete_pod": "Delete a stuck pod (crash looping, terminating or unknown). Healthy pods are refused.",
    "flux_reconcile": "Retry an app's Flux deploy from the current main.",
    "flux_suspend": "Pause Flux for a HelmRelease.",
    "flux_resume": "Resume Flux for a HelmRelease.",
    "run_cronjob_now": "Start one Job from a CronJob's current template.",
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
    if op == DEPLOY:
        del fields["namespace"], fields["name"]
        fields["host"] = {
            "type": "string",
            "enum": sorted(TARGETS.get("deploy_hosts", {})),
        }
    if len(OPS[op]) > 1:
        fields["kind"] = {"type": "string", "enum": OPS[op]}
    if op == "scale":
        fields["replicas"] = {"type": "integer", "enum": [0, 1]}
    required = list(fields)
    fields["dry_run"] = {"type": "boolean", "default": True}
    if op == DEPLOY:
        # Only a precondition: the host deploys main's tip and refuses any
        # other revision. Copy it from the preview.
        fields["rev"] = {
            "type": "string",
            "pattern": REV.pattern,
            "description": "Required with dry_run=false: the rev from a preview. "
            "Show Rupan the preview's rev and closure diff and get his explicit "
            "approval for this host before every dry_run=false call.",
        }
    return {
        "type": "object",
        "properties": fields,
        "required": required,
        "additionalProperties": False,
    }


def allowed_actions(a: dict) -> dict:
    """What the writes may target, so clients need not probe with refusals."""
    namespace = a.get("namespace")
    if set(a) - {"namespace"} or not isinstance(namespace, str | None):
        raise Refused("Only an optional namespace is accepted")
    lists = {
        "rollout_restart": TARGETS.get("deployment", {}),
        "delete_pod (only when stuck)": TARGETS.get("deployment", {}),
        "scale": TARGETS.get("scale", {}),
        "flux_reconcile kustomization": TARGETS.get("kustomization", {}),
        "flux_reconcile, flux_suspend, flux_resume helmrelease": TARGETS.get(
            "helmrelease", {}
        ),
        "run_cronjob_now": TARGETS.get("cronjob", {}),
    }
    if namespace:
        return {k: v[namespace] for k, v in lists.items() if namespace in v}
    hosts = TARGETS.get("hosts", {})
    return {
        **lists,
        "deploy_host": sorted(TARGETS.get("deploy_hosts", {})),
        "restart_unit": {h: [u + ".service" for u in v] for h, v in hosts.items()},
        "start_timer": {h: [u + ".timer" for u in v] for h, v in hosts.items()},
    }


def impact(obj: dict) -> dict:
    spec, status = obj.get("spec", {}), obj.get("status", {})
    recreate = spec.get("strategy", {}).get("type") == "Recreate"
    wanted = spec.get("replicas", 1)
    return {
        "ready": f"{status.get('readyReplicas', 0)}/{wanted}",
        "strategy": spec.get("strategy", {}).get("type"),
        "expect": "nothing runs, so a restart does nothing"
        if not wanted
        else "an outage while the old pod stops and the new one starts"
        if recreate
        else "no outage if the new pod becomes ready",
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
    if op == DEPLOY:
        if a["host"] not in TARGETS.get("deploy_hosts", {}):
            raise Refused("Host is not allowed")
        if "rev" in a and not REV.fullmatch(a["rev"]):
            raise Refused("rev must be the 40-character main revision from the preview")
        if a.get("dry_run", True) is False and "rev" not in a:
            raise Refused("Preview first and pass its rev")
        return "host"
    if op in HOST_OPS:
        field, suffix, _ = HOST_OPS[op]
        if a[field] not in [
            f"{unit}.{suffix}" for unit in TARGETS.get("hosts", {}).get(a["host"], [])
        ]:
            raise Refused("Forbidden host unit")
        return field
    ns, name = a["namespace"], a["name"]
    kind = a.get("kind", OPS[op][0])
    # App Kustomizations live in flux-system. Retrying one re-applies main;
    # nothing else in that namespace is reachable.
    retry = op == "flux_reconcile" and (kind, ns) == ("kustomization", "flux-system")
    if kind == "kustomization" and not retry:
        raise Refused("Kustomizations can only be reconciled, in flux-system")
    if (ns in DENIED and not retry) or not all(
        re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", v) for v in (ns, name)
    ):
        raise Refused("Forbidden target")
    allowed = TARGETS.get("scale" if op == "scale" else kind, {})
    if op == "scale" and kind != "deployment":
        raise Refused("Only deployments can be scaled")
    if kind == "pod":
        if not any(TARGETS.get(k, {}).get(ns) for k in WORK):
            raise Refused("Forbidden namespace")
    elif name not in allowed.get(ns, []):
        known = ", ".join(allowed.get(ns, [])) or "nothing"
        raise Refused(f"Target is not allowed. {op} can target in {ns}: {known}")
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
    if op == DEPLOY:
        host = a["host"]
        details = {"host": host, "source": "main", "rev": a.get("rev")}
        return "DEPLOY", "deploy/" + host, details, details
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
        return "PATCH", path, patch, {**patch, "impact": impact(obj)}
    if op == "scale":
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


def deploy_ssh(host: str, command: str, timeout: float) -> dict:
    """Run one fixed command through the host's mcp-deploy forced command."""
    try:
        done = subprocess.run(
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
                "mcp-deploy@" + TARGETS["deploy_hosts"][host],
                command,
            ],
            check=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
            capture_output=True,
        )
        result = json.loads(done.stdout[:65536] or b"{}")
    except (subprocess.SubprocessError, ValueError) as exc:
        raise OSError("Host deploy command failed") from exc
    if not isinstance(result, dict):
        raise OSError("Host deploy command failed")
    return result


def deploy_preview(host: str) -> dict:
    """main's tip, its CI-built closure and the diff against the running system.

    The host refuses a tip without successful CI and builds nothing locally,
    so the closure must already be in the binary cache."""
    preview = deploy_ssh(host, "preview", 85)
    return {
        k: clean(v) if isinstance(v, str) else v
        for k, v in preview.items()
        if k in ("rev", "current", "target", "changed", "diff", "error")
    }


def wait_phase(
    host: str, rev: str, phases: set[str], seconds: float, since: float = 0
) -> dict:
    """Poll until this rev reaches a phase, ignoring state older than `since`."""
    deadline = time.monotonic() + seconds
    while True:
        status = deploy_ssh(host, "status", 10)
        fresh = isinstance(status.get("time"), int) and status["time"] >= since
        if fresh and status.get("rev") == rev and status.get("phase") in phases:
            return status
        if time.monotonic() > deadline:
            return status
        time.sleep(3)


def deploy_apply(host: str, rev: str, start: bool) -> dict:
    """Start (or resume) the host-side deploy and confirm reachability.

    The host activates with `switch-to-configuration test` and keeps the old
    boot entry. It makes the new system permanent only after this server
    confirms over SSH, and restores the previous system on its own when the
    confirmation does not arrive or health checks fail."""
    since = 0
    if start:
        # Allow for a little clock skew; older state belongs to an earlier run.
        since = int(time.time()) - 5
        deploy_ssh(host, "apply " + rev, 15)
    status = wait_phase(host, rev, {"awaiting-confirm"} | DONE, 60, since)
    if status.get("rev") == rev and status.get("phase") == "awaiting-confirm":
        deploy_ssh(host, "confirm " + rev, 10)
        status = wait_phase(host, rev, DONE, 25, since)
    return {
        k: clean(v) if isinstance(v, str) else v
        for k, v in status.items()
        if k in ("rev", "phase", "target", "previous", "reason", "deadline")
    }


def reserve(target: str) -> None:
    with LOCK:
        now = time.monotonic()
        writes[:] = [(t, k) for t, k in writes if now - t < 3600]
        if len(writes) >= 20 or any(target == k and now - t < 300 for t, k in writes):
            raise Refused("Write rate limited")
        writes.append((now, target))


def audit(event: dict, notify: bool = True) -> bool:
    line = json.dumps(event, separators=(",", ":"))
    print(line, flush=True)
    if not notify:
        return False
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
        if method == "DEPLOY" and dry:
            result["preview"] = deploy_preview(args["host"])
            if "error" in result["preview"]:
                result["error"] = "Host refused the preview: " + str(
                    result["preview"]["error"]
                )
        resume = False
        if method == "DEPLOY" and not dry:
            status = deploy_ssh(args["host"], "status", 10)
            resume = status.get("rev") == args["rev"] and status.get("phase") in ACTIVE
        if not dry:
            if not resume:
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
            outcome = None
            if method == "SSH":
                host_write(op, args)
            elif method == "DEPLOY":
                outcome = deploy_apply(args["host"], args["rev"], not resume)
            else:
                kube(path, method, body)
            result = {"dry_run": False, "action": details}
            if outcome is not None:
                result["outcome"] = outcome
                if outcome.get("phase") not in ("switched", "current"):
                    result["error"] = (
                        "Deploy did not finish as switched. Unless confirmed, the "
                        "host restores its previous system. Check before retrying."
                    )
        event["result"] = "preview" if dry else "applied"
    except Refused as exc:
        result = {"error": str(exc)}
    except (KeyError, ValueError, OSError, TypeError, AttributeError):
        event["result"] = "backend_error"
    # Previews change nothing, so they stay in the log and off the phone.
    write = isinstance(args, dict) and args.get("dry_run", True) is False
    result["notified"] = audit(event, write)
    return {
        "isError": "error" in result,
        "content": [{"type": "text", "text": json.dumps(result)}],
    }
