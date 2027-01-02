from typing import Any


def condition(item: dict[str, Any], kind: str) -> dict[str, Any]:
    return next(
        (
            c
            for c in item.get("status", {}).get("conditions", [])
            if c.get("type") == kind
        ),
        {},
    )


def kustomization_summary(item: dict[str, Any]) -> dict[str, Any]:
    ready = condition(item, "Ready")
    namespaces = sorted(
        {
            entry["id"].split("_")[0]
            for entry in item.get("status", {}).get("inventory", {}).get("entries", [])
            if entry.get("id", "").split("_")[0]
        }
    )
    return {
        "name": item["metadata"]["name"],
        "ready": ready.get("status") == "True",
        "message": ready.get("message", ""),
        "revision": item.get("status", {}).get("lastAppliedRevision", ""),
        "path": item.get("spec", {}).get("path", ""),
        "namespaces": namespaces,
    }


def workload_summary(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for item in items:
        kind = item["kind"]
        status = item.get("status", {})
        if kind == "DaemonSet":
            desired = status.get("desiredNumberScheduled", 0)
            ready = status.get("numberReady", 0)
        else:
            desired = item.get("spec", {}).get("replicas", 1)
            ready = status.get("readyReplicas", 0)
        rows.append(
            {
                "workload": f"{kind}/{item['metadata']['name']}",
                "namespace": item["metadata"]["namespace"],
                "ready": f"{ready}/{desired}",
                "healthy": ready >= desired,
            }
        )
    return rows


def pod_problems(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    problems = []
    for pod in items:
        phase = pod.get("status", {}).get("phase", "")
        if phase == "Succeeded":
            continue
        for container in pod.get("status", {}).get("containerStatuses", []) or []:
            state = container.get("state", {})
            waiting = state.get("waiting", {})
            last = container.get("lastState", {}).get("terminated", {})
            if container.get("ready") and container.get("restartCount", 0) == 0:
                continue
            problems.append(
                {
                    "pod": pod["metadata"]["name"],
                    "namespace": pod["metadata"]["namespace"],
                    "container": container["name"],
                    "phase": phase,
                    "ready": bool(container.get("ready")),
                    "restarts": container.get("restartCount", 0),
                    "reason": waiting.get("reason")
                    or state.get("terminated", {}).get("reason", ""),
                    "last_exit": last.get("reason", ""),
                    "last_exit_at": last.get("finishedAt")
                    or state.get("terminated", {}).get("finishedAt", ""),
                }
            )
    return problems


def job_problems(
    cronjobs: list[dict[str, Any]], jobs: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """CronJobs whose newest owned Job failed, matching CronJobLastRunFailed."""
    by_cron: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for job in jobs:
        ns = job.get("metadata", {}).get("namespace", "")
        for owner in job.get("metadata", {}).get("ownerReferences") or []:
            if owner.get("kind") == "CronJob" and owner.get("name"):
                by_cron.setdefault((ns, owner["name"]), []).append(job)
    failures: list[dict[str, str]] = []
    for cron in cronjobs:
        if cron.get("spec", {}).get("suspend"):
            continue
        ns = cron["metadata"]["namespace"]
        name = cron["metadata"]["name"]
        owned = by_cron.get((ns, name), [])
        if not owned:
            continue
        latest = max(
            owned,
            key=lambda j: j.get("metadata", {}).get("creationTimestamp", ""),
        )
        failed_cond = condition(latest, "Failed")
        if failed_cond.get("status") == "True":
            failures.append(
                {
                    "namespace": ns,
                    "cronjob": name,
                    "job": latest["metadata"]["name"],
                    "reason": failed_cond.get("reason", "Failed"),
                    "message": failed_cond.get("message", "")[:200],
                    "failed_at": failed_cond.get("lastTransitionTime", ""),
                    "last_success": cron.get("status", {}).get(
                        "lastSuccessfulTime", "never"
                    ),
                }
            )
    return failures


def running_images(items: list[dict[str, Any]]) -> dict[str, set[str]]:
    images: dict[str, set[str]] = {}
    for pod in items:
        for container in pod.get("status", {}).get("containerStatuses", []) or []:
            reference = container.get("image", "")
            image_id = container.get("imageID", "")
            digest = image_id.rsplit("@", 1)[-1] if "@" in image_id else ""
            if reference.startswith("registry.rupan.dev/") and digest:
                repository = reference.removeprefix("registry.rupan.dev/")
                repository = repository.split("@")[0].rsplit(":", 1)[0]
                images.setdefault(repository, set()).add(digest)
    return images
