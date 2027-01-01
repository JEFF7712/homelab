"""Render the homelab-ops app permissions from its targets.json allowlist.

The server, RBAC and admission must agree on which apps a remote agent may
restart, unstick or reconcile. targets.json owns the list; this renders the
cluster side. Run `python -m scripts.homelab_ops_access` after editing it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ROOT / "gitops/homelab-ops/app/targets.json"
OUTPUT = ROOT / "gitops/homelab-ops/apps.yaml"
NAME = "homelab-ops-apps"
CONNECTOR = "system:serviceaccount:homelab-ops:homelab-ops"
STUCK = (
    "has(oldObject.metadata.deletionTimestamp) || oldObject.status.phase == 'Unknown'"
    " || (has(oldObject.status.containerStatuses) &&"
    " oldObject.status.containerStatuses.exists(c, has(c.state.waiting) &&"
    " c.state.waiting.reason == 'CrashLoopBackOff'))"
    " || (has(oldObject.status.initContainerStatuses) &&"
    " oldObject.status.initContainerStatuses.exists(c, has(c.state.waiting) &&"
    " c.state.waiting.reason == 'CrashLoopBackOff'))"
)
OWNED = (
    "request.namespace in variables.apps && has(oldObject.metadata.ownerReferences)"
    " && oldObject.metadata.ownerReferences.exists(o, has(o.controller) &&"
    " o.controller && o.kind == 'ReplicaSet' &&"
    " variables.apps[request.namespace].exists(app,"
    " o.name.matches('^' + app + '-[a-z0-9]+$')))"
)
# A reconcile request is one annotation. Everything else must stay as it was.
REQUEST_ONLY = [
    "dyn(object.spec).all(k, k in dyn(oldObject.spec) &&"
    " dyn(object.spec)[k] == dyn(oldObject.spec)[k])",
    "dyn(oldObject.spec).all(k, k in dyn(object.spec))",
    "has(object.metadata.labels) == has(oldObject.metadata.labels) &&"
    " (!has(object.metadata.labels) ||"
    " object.metadata.labels == oldObject.metadata.labels)",
    "!has(object.metadata.annotations) || object.metadata.annotations.all(k,"
    " k == 'reconcile.fluxcd.io/requestedAt' ||"
    " (has(oldObject.metadata.annotations) &&"
    " k in oldObject.metadata.annotations &&"
    " object.metadata.annotations[k] == oldObject.metadata.annotations[k]))",
    "!has(oldObject.metadata.annotations) || oldObject.metadata.annotations.all(k,"
    " has(object.metadata.annotations) && k in object.metadata.annotations)",
]


def rule(group: str, resource: str, verbs: list[str], names: list[str] | None) -> dict:
    result: dict[str, Any] = {
        "apiGroups": [group],
        "resources": [resource],
        "verbs": verbs,
    }
    if names:
        result["resourceNames"] = names
    return result


def role(namespace: str, rules: list[dict]) -> list[dict]:
    api = "rbac.authorization.k8s.io"
    metadata = {"name": NAME, "namespace": namespace}
    subject = {
        "kind": "ServiceAccount",
        "name": "homelab-ops",
        "namespace": "homelab-ops",
    }
    return [
        {
            "apiVersion": api + "/v1",
            "kind": "Role",
            "metadata": metadata,
            "rules": rules,
        },
        {
            "apiVersion": api + "/v1",
            "kind": "RoleBinding",
            "metadata": dict(metadata),
            "subjects": [subject],
            "roleRef": {"apiGroup": api, "kind": "Role", "name": NAME},
        },
    ]


def policy(name: str, match: dict, checks: list[str], variables: list[dict]) -> list:
    api = "admissionregistration.k8s.io/v1"
    spec: dict[str, Any] = {
        "failurePolicy": "Fail",
        "matchConstraints": {"resourceRules": [match]},
        "matchConditions": [
            {
                "name": "connector",
                "expression": f"request.userInfo.username == '{CONNECTOR}'",
            }
        ],
        "validations": [{"expression": check} for check in checks],
    }
    if variables:
        spec["variables"] = variables
    return [
        {
            "apiVersion": api,
            "kind": "ValidatingAdmissionPolicy",
            "metadata": {"name": name},
            "spec": spec,
        },
        {
            "apiVersion": api,
            "kind": "ValidatingAdmissionPolicyBinding",
            "metadata": {"name": name},
            "spec": {"policyName": name, "validationActions": ["Deny"]},
        },
    ]


def matching(group: str, version: str, resource: str, operation: str) -> dict:
    return {
        "apiGroups": [group],
        "apiVersions": [version],
        "resources": [resource],
        "operations": [operation],
    }


def documents(targets: dict) -> list[dict]:
    docs = []
    for namespace, apps in sorted(targets["deployment"].items()):
        rules = [rule("apps", "deployments", ["get", "patch"], sorted(apps))]
        scalable = targets["scale"].get(namespace)
        if scalable:
            rules.append(rule("apps", "deployments/scale", ["patch"], sorted(scalable)))
        rules += [
            rule("apps", "replicasets", ["get"], None),
            rule("", "pods", ["get", "delete"], None),
        ]
        docs += role(namespace, rules)
    for namespace, names in sorted(targets["kustomization"].items()):
        docs += role(
            namespace,
            [
                rule(
                    "kustomize.toolkit.fluxcd.io",
                    "kustomizations",
                    ["get", "patch"],
                    sorted(names),
                )
            ],
        )
    apps = ", ".join(
        f"'{namespace}': [" + ", ".join(f"'{app}'" for app in sorted(names)) + "]"
        for namespace, names in sorted(targets["deployment"].items())
    )
    docs += policy(
        "homelab-ops-pod",
        matching("", "v1", "pods", "DELETE"),
        [OWNED, STUCK],
        [{"name": "apps", "expression": "{" + apps + "}"}],
    )
    docs += policy(
        "homelab-ops-kustomization",
        matching("kustomize.toolkit.fluxcd.io", "v1", "kustomizations", "UPDATE"),
        REQUEST_ONLY,
        [],
    )
    return docs


def render() -> str:
    body = yaml.safe_dump_all(
        documents(json.loads(TARGETS.read_text())), sort_keys=False, width=100
    )
    return (
        "# yamllint disable\n"
        "# Generated by scripts/homelab_ops_access.py from app/targets.json."
        " Do not edit.\n" + body
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = render()
    if not args.check:
        OUTPUT.write_text(text)
        return 0
    if not OUTPUT.exists() or OUTPUT.read_text() != text:
        print(
            "gitops/homelab-ops/apps.yaml is stale: run python -m scripts.homelab_ops_access",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
