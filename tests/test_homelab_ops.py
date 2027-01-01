import importlib
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from scripts import homelab_ops_access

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
                namespace = obj["metadata"]["namespace"]
                if namespace != "flux-system":
                    self.assertNotIn(namespace, ops.DENIED)
                elif obj["kind"] == "Role":
                    self.assertEqual(
                        [rule["resources"] for rule in obj["rules"]],
                        [["kustomizations"]],
                    )
            for rule in obj.get("rules", []):
                self.assertLessEqual(
                    set(rule["resources"]),
                    {
                        "deployments",
                        "deployments/scale",
                        "pods",
                        "replicasets",
                        "helmreleases",
                        "kustomizations",
                        "cronjobs",
                        "jobs",
                    },
                )
                if rule["resources"] == ["replicasets"]:
                    self.assertEqual(rule["verbs"], ["get"])

    def test_admission(self) -> None:
        docs = list(yaml.safe_load_all((APP / "admission.yaml").read_text()))
        bindings = {
            obj["spec"]["policyName"]: obj["spec"]
            for obj in docs
            if obj["kind"].endswith("Binding")
        }
        self.assertEqual(len(bindings), 5)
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

    def test_pod_agent_deployments(self) -> None:
        expected = {
            "pod-agent-" + suffix
            for suffix in (
                "dashboard",
                "discord-bot",
                "feed",
                "mcp",
            )
        }
        self.assertEqual(set(ops.TARGETS["deployment"]["pod-agent"]), expected)
        for name in expected:
            args = dict(self.args, namespace="pod-agent", name=name)
            ops.validate("rollout_restart", args)
            for replicas in (0, 1):
                ops.validate("scale", dict(args, replicas=replicas))
        with self.assertRaises(ops.Refused):
            ops.validate(
                "rollout_restart",
                dict(self.args, namespace="pod-agent", name="pod-agent-other"),
            )
        with self.assertRaises(ops.Refused):
            ops.validate(
                "run_cronjob_now",
                dict(namespace="pod-agent", name="pod-agent-feed", reason="test"),
            )

    def test_rendered_permissions_are_current(self) -> None:
        self.assertEqual(
            homelab_ops_access.OUTPUT.read_text(), homelab_ops_access.render()
        )

    def test_databases_and_core_services_stay_out(self) -> None:
        for ns, names in ops.TARGETS["deployment"].items():
            self.assertNotIn(ns, {*ops.DENIED, "homelab-ops", "automation"})
            for name in names:
                self.assertNotRegex(
                    name, "mariadb|postgres|valkey|redis|couchdb|meilisearch"
                )
        self.assertFalse(
            set(ops.TARGETS["kustomization"]["flux-system"])
            & {
                "flux-system",
                "secrets",
                "platform",
                "storage",
                "eso",
                "cloudflare",
                "identity",
                "vaultwarden",
                "outreach",
                "homelab-ops",
            }
        )

    def test_apps_restart_but_do_not_scale(self) -> None:
        jellyfin = dict(self.args, namespace="media", name="jellyfin")
        ops.validate("rollout_restart", jellyfin)
        with self.assertRaises(ops.Refused):
            ops.validate("scale", dict(jellyfin, replicas=0))
        with self.assertRaisesRegex(ops.Refused, "jellyfin"):
            ops.validate("rollout_restart", dict(jellyfin, name="nope"))

    def test_kustomizations_only_reconcile(self) -> None:
        args = dict(
            self.args, kind="kustomization", namespace="flux-system", name="media"
        )
        ops.validate("flux_reconcile", args)
        for op, change in (
            ("flux_suspend", {}),
            ("flux_resume", {}),
            ("flux_reconcile", {"name": "secrets"}),
            ("flux_reconcile", {"kind": "helmrelease"}),
            ("flux_reconcile", {"namespace": "media"}),
            ("rollout_restart", {"kind": "deployment"}),
        ):
            with self.assertRaises(ops.Refused):
                ops.validate(op, {**args, **change})

    def test_write_roles(self) -> None:
        rendered = subprocess.check_output(["kubectl", "kustomize", str(APP)])
        for obj in yaml.safe_load_all(rendered):
            if obj["kind"] != "Role":
                continue
            ns = obj["metadata"]["namespace"]
            for rule in obj["rules"]:
                resource = rule["resources"][0]
                self.assertLessEqual(
                    set(rule["verbs"]), {"get", "patch", "create", "delete"}
                )
                if "patch" in rule["verbs"]:
                    kind = (
                        "scale" if resource.endswith("/scale") else resource.rstrip("s")
                    )
                    self.assertEqual(
                        set(rule["resourceNames"]), set(ops.TARGETS[kind][ns])
                    )
                if "create" in rule["verbs"]:
                    self.assertEqual(resource, "jobs")
                    self.assertIn(ns, ops.TARGETS["cronjob"])
                if "delete" in rule["verbs"]:
                    self.assertEqual(resource, "pods")
                    self.assertIn(ns, ops.TARGETS["deployment"])

    def test_write_requires_audit_and_opt_in(self) -> None:
        args = dict(self.args, dry_run=False)
        with (
            patch.object(ops, "kube", return_value=self.obj) as kube,
            patch.object(ops, "audit", return_value=False) as audit,
        ):
            self.assertTrue(ops.invoke("owner", "rollout_restart", args)["isError"])
            self.assertEqual(kube.call_count, 1)
            ops.writes.clear()
            audit.return_value = True
            self.assertFalse(ops.invoke("owner", "rollout_restart", args)["isError"])
            self.assertEqual(kube.call_args.args[1], "PATCH")
            self.assertTrue(ops.invoke("owner", "rollout_restart", args)["isError"])
            self.assertEqual(kube.call_count, 4)

    def test_only_writes_notify(self) -> None:
        with (
            patch.object(ops, "kube", return_value=self.obj),
            patch.object(ops.urllib.request, "build_opener") as opener,
            patch.object(ops.Path, "read_text", return_value="token"),
            patch("builtins.print"),
        ):
            opener.return_value.open.return_value.__enter__.return_value.status = 200
            ops.invoke("owner", "rollout_restart", self.args)
            opener.assert_not_called()
            refused = dict(self.args, name="other", dry_run=False)
            self.assertTrue(ops.invoke("owner", "rollout_restart", refused)["isError"])
            opener.assert_called_once()

    def test_host_operations(self) -> None:
        with (
            patch.object(ops.subprocess, "run") as run,
            patch.object(ops, "audit", return_value=True),
            patch.object(ops, "kube") as kube,
        ):
            for op, field, suffix, verb in (
                ("start_timer", "timer", "timer", "start"),
                ("restart_unit", "unit", "service", "restart"),
            ):
                args = {
                    "host": "adguard-netbird-01",
                    "reason": "verification",
                    field: "immich-external-backup." + suffix,
                }
                for bad in (
                    {field: "immich-external-backup-prune." + suffix},
                    {field: "sshd.service"},
                    {field: "x;bad.timer"},
                    {"host": "nas-01"},
                    {"reason": ""},
                ):
                    self.assertTrue(
                        ops.invoke("owner", op, {**args, **bad, "dry_run": False})[
                            "isError"
                        ]
                    )
                self.assertFalse(ops.invoke("owner", op, args)["isError"])
                run.assert_not_called()
                self.assertFalse(
                    ops.invoke("owner", op, dict(args, dry_run=False))["isError"]
                )
                self.assertEqual(run.call_args.args[0][-1], verb + " " + args[field])
                run.reset_mock()
            kube.assert_not_called()
