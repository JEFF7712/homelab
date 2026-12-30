import importlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "gitops/homelab-ops"
with patch.dict(sys.modules), patch.object(sys, "path", [str(APP / "app"), *sys.path]):
    ops = importlib.import_module("operations")


class OpsTest(unittest.TestCase):
    def setUp(self) -> None:
        ops.writes.clear()
        self.args = {
            "kind": "deployment",
            "name": "homelab-mcp",
            "namespace": "homelab-mcp",
            "reason": "test",
        }
        self.obj = {"metadata": {"resourceVersion": "1", "uid": "id"}}

    def test_every_operation_closed(self) -> None:
        for op in ops.OPS:
            for ns in (*ops.DENIED, "not-allowed"):
                args = {"namespace": ns, "name": "unknown", "reason": "test"}
                if len(ops.OPS[op]) > 1:
                    args["kind"] = ops.OPS[op][0]
                if op == "scale":
                    args["replicas"] = 1
                with self.assertRaises(ops.Refused):
                    ops.validate(op, args)
        for args in (
            {"replicas": 2},
            {"replicas": True},
            {"kind": "secret"},
            {"reason": " "},
            {"dry_run": 0},
            {"name": "not-approved"},
            {"command": "id"},
        ):
            with self.assertRaises(ops.Refused):
                ops.validate("scale", {**self.args, "replicas": 1, **args})

    def test_dry_run_and_audit(self) -> None:
        with (
            patch.object(ops, "kube", return_value=self.obj) as kube,
            patch.object(ops, "audit", return_value=True) as audit,
        ):
            result = ops.invoke("owner", "rollout_restart", self.args)
            self.assertTrue(json.loads(result["content"][0]["text"])["dry_run"])
            kube.assert_called_once_with(
                "/apis/apps/v1/namespaces/homelab-mcp/deployments/homelab-mcp"
            )
            self.assertEqual(audit.call_args.args[0]["result"], "preview")
            self.assertTrue(ops.invoke("owner", "scale", self.args)["isError"])
            self.assertEqual(audit.call_args.args[0]["result"], "refused")

    def test_rate(self) -> None:
        ops.reserve("x")
        with self.assertRaises(ops.Refused):
            ops.reserve("x")
        for i in range(19):
            ops.reserve(str(i))
        with self.assertRaises(ops.Refused):
            ops.reserve("other")

    def test_pod_and_source(self) -> None:
        with self.assertRaises(ops.Refused):
            ops.check_pod("homelab-mcp", {**self.obj, "status": {"phase": "Unknown"}})
        with self.assertRaises(ops.Refused):
            ops.validate(
                "flux_reconcile",
                {
                    "namespace": "observability",
                    "kind": "helmrelease",
                    "name": "ntfy",
                    "with_source": True,
                    "reason": "test",
                },
            )

    def test_scope(self) -> None:
        docs = yaml.safe_load_all(
            subprocess.check_output(["kubectl", "kustomize", str(APP)])
        )
        for obj in docs:
            self.assertNotIn(obj["kind"], ("ClusterRole", "ClusterRoleBinding"))
            if obj["kind"] in ("RoleBinding", "Role"):
                self.assertNotIn(obj["metadata"]["namespace"], ops.DENIED)
            for rule in obj.get("rules", []):
                self.assertLessEqual(
                    set(rule["resources"]),
                    {
                        "deployments",
                        "deployments/scale",
                        "pods",
                        "replicasets",
                        "helmreleases",
                        "cronjobs",
                        "jobs",
                    },
                )
                if ops.TARGETS["force_dry_run"]:
                    self.assertEqual(rule["verbs"], ["get"])

    def test_admission(self) -> None:
        docs = list(yaml.safe_load_all((APP / "admission.yaml").read_text()))
        bindings = {
            obj["spec"]["policyName"]: obj["spec"]
            for obj in docs
            if obj["kind"].endswith("Binding")
        }
        self.assertEqual(len(bindings), 6)
        for obj in docs:
            if obj["kind"].endswith("Binding"):
                continue
            binding = bindings[obj["metadata"]["name"]]
            self.assertEqual(binding["validationActions"], ["Deny"])
            self.assertEqual(obj["spec"]["failurePolicy"], "Fail")
            if "paramKind" in obj["spec"]:
                ref = binding["paramRef"]
                self.assertIn(ref["name"], ops.TARGETS["cronjob"][ref["namespace"]])
                self.assertEqual(ref["parameterNotFoundAction"], "Deny")
