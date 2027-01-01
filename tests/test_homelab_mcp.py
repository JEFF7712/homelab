import importlib
import subprocess
import sys
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "gitops/homelab-mcp"
with patch.dict(sys.modules), patch.object(sys, "path", [str(APP / "app"), *sys.path]):
    gateway = importlib.import_module("server")
    queries = importlib.import_module("queries")


class GatewayTest(unittest.TestCase):
    def test_invalid_before_io(self) -> None:
        with (
            patch.object(queries, "read") as read,
            patch.object(queries, "metric") as metric,
        ):
            for tool in queries.TOOLS:
                with self.assertRaises(ValueError):
                    queries.run(tool, {"x": ";bad"})
            for tool, args in [
                ("logs", {"host": "nas-01", "since": 0, "unit": "x;bad.service"}),
                ("logs", {"host": "home-pc-01", "since": 0}),
                ("k8s_get", {"kind": "secrets"}),
                (
                    "k8s_get",
                    {"kind": "pods", "namespace": "default", "name": "../secrets"},
                ),
                ("pod_logs", {"namespace": "default", "pod": "p", "tail": True}),
                ("prom_query", {"promql": "up", "range": 604801}),
                ("prom_query", {"promql": "up", "step": 0}),
            ]:
                with self.assertRaises(ValueError):
                    queries.run(tool, args)
            for ns in ("vaultwarden", "identity", "outreach", "automation", "immich"):
                for tool in ("pod_logs", "logs"):
                    with self.assertRaises(ValueError):
                        queries.run(
                            tool,
                            {
                                "namespace": ns,
                                "pod": "p",
                                **({"since": 1, "until": 2} if tool == "logs" else {}),
                            },
                        )
            read.assert_not_called()
            metric.assert_not_called()

    def test_relay_denies_cluster_operations(self) -> None:
        with patch.object(queries, "read") as read:
            for tool, args in [
                ("k8s_get", {"kind": "pods"}),
                (
                    "logs",
                    {
                        "namespace": "automation",
                        "pod": "outreach",
                        "since": 1,
                        "until": 2,
                    },
                ),
            ]:
                with self.assertRaises(ValueError):
                    queries.observe(tool, args)
            read.assert_not_called()

    def test_fixed_host_route(self) -> None:
        with patch.object(queries.hosts.subprocess, "run") as ssh:
            ssh.return_value.returncode = 0
            ssh.return_value.stdout = b"{}"
            queries.run("failed_units", {"host": "homelab-04"})
            argv = ssh.call_args.args[0]
            self.assertIn("-oHostKeyAlias=10.0.30.14", argv)
            self.assertEqual(
                argv[-4:-1], ["-p", "8022", "mcp-reader@observations.homelab-mcp"]
            )
            self.assertFalse(ssh.call_args.kwargs["shell"])
            queries.run("failed_units", {"host": "nas-01"})
            self.assertEqual(ssh.call_args.args[0][-2], "mcp-reader@10.0.30.20")
            with self.assertRaises(ValueError):
                queries.run("failed_units", {"host": "sam-pc"})
            self.assertEqual(ssh.call_count, 2)

    def test_literal_filter(self) -> None:
        with patch.object(
            queries, "read", return_value={"data": {"result": []}}
        ) as read:
            queries.observe(
                "logs",
                {"host": "nas-01", "since": 1, "until": 2, "contains": '"} |= "bad'},
            )
            self.assertNotIn("bad", read.call_args.kwargs["query"])

    def test_every_result(self) -> None:
        for tool in queries.TOOLS:
            result, count = gateway.format_result(
                tool,
                [
                    "Authorization: bearer FAKEVALUE",
                    "eyJabc.abc.FAKEVALUE",
                    "AGE-SECRET-KEY-1FAKEVALUE",
                    "ENC[FAKEVALUE]",
                    "https://user:FAKEVALUE@example.org",
                    "?key=FAKEVALUE",
                    "APP_TOKEN=FAKEVALUE",
                    {"secret": "FAKEVALUE"},
                    "[[/homelab-log]]",
                    "x " * 80000,
                ],
            )
            body = gateway.encode(result)
            self.assertNotIn(b"FAKEVALUE", body)
            self.assertEqual(body.count(b"[[/homelab-log]]"), 1)
            self.assertGreaterEqual(count, 8)
            self.assertTrue(result["_meta"]["truncated"])
            self.assertLess(len(body), 65536)

    def test_cursor_is_bound_and_does_not_rerun(self) -> None:
        claims = {"email": "owner", "client_id": "client"}
        with (
            patch.object(gateway, "run", return_value="abc " * 18000 + "end of page"),
            patch("builtins.print"),
        ):
            first = gateway.invoke(claims, "alerts_active", {})
            cursor = first["_meta"]["cursor"]
            with patch.object(gateway, "run", side_effect=AssertionError):
                args = {"cursor": cursor}
                self.assertTrue(
                    gateway.invoke(
                        {**claims, "client_id": "other"}, "alerts_active", args
                    )["isError"]
                )
                self.assertTrue(
                    gateway.invoke(
                        claims, "alerts_active", {**args, "severity": "critical"}
                    )["isError"]
                )
                second = gateway.invoke(claims, "alerts_active", args)
                self.assertIn("end of page", second["content"][0]["text"])
                self.assertFalse(second["_meta"]["truncated"])
                self.assertTrue(
                    gateway.invoke(claims, "alerts_active", args)["isError"]
                )

    def test_missing_resource_is_named(self) -> None:
        for status, text in ((404, "Not found"), (500, "Backend read failed")):
            failure = urllib.error.HTTPError("", status, "", Message(), None)
            with (
                patch.object(gateway, "run", side_effect=failure),
                patch("builtins.print"),
            ):
                result = gateway.invoke({"email": "owner"}, "ci_pipeline", {"id": 9})
            self.assertTrue(result["isError"])
            self.assertIn(text, result["content"][0]["text"])

    def test_no_token(self) -> None:
        verifier = gateway.AccessVerifier("example.test", {"me"}, "only")
        with self.assertRaises(gateway.AccessDenied):
            verifier.verify(None)

    def test_permissions(self) -> None:
        docs = list(
            yaml.safe_load_all(
                subprocess.check_output(["kubectl", "kustomize", str(APP)])
            )
        )
        log_namespaces = set()
        for obj in docs:
            if obj["kind"] in ("Role", "ClusterRole"):
                for rule in obj["rules"]:
                    self.assertLessEqual(set(rule["verbs"]), {"get", "list"})
                    for resource in rule["resources"]:
                        if resource == "configmaps":
                            self.assertEqual(
                                rule["resourceNames"], ["restore-drill-evidence"]
                            )
                        elif resource != "pods/log":
                            self.assertIn(resource, queries.GROUPS)
            if (
                obj["kind"].endswith("RoleBinding")
                and obj["roleRef"]["name"] == "homelab-mcp-logs"
            ):
                log_namespaces.add(obj["metadata"]["namespace"])
        self.assertEqual(log_namespaces, set(queries.NS))


class SourceTest(unittest.TestCase):
    def test_sources(self) -> None:
        a = {
            "path": "gitops/homelab-mcp/workload.yaml",
            "ref_a": "main",
            "ref_b": "a" * 40,
        }
        with patch.object(queries, "read", side_effect=["old", "new"]) as read:
            for extra in (
                {"path": "gitops/../a.yaml"},
                {"path": "gitops/secrets/file.yaml"},
                {"ref_b": "main?evil"},
            ):
                with self.assertRaises(ValueError):
                    queries.run("config_diff", {**a, **extra})
            read.assert_not_called()
            self.assertIn("+new", queries.run("config_diff", a))
        p = {
            "number": 2,
            "status": "failure",
            "workflows": [
                {"children": [{"state": "failure", "id": 44, "name": "test"}]}
            ],
        }
        tip = {"commit": {"id": "b" * 40}}
        combined = {
            "state": "failure",
            "statuses": [{"context": "ci/woodpecker/push/build", "status": "failure"}],
        }
        with patch.object(
            queries,
            "read",
            side_effect=[tip, combined, [p], p, [{"data": "YQ=="}] * 301],
        ):
            result = queries.run("ci_pipeline", {})
            self.assertEqual(result["tail"], ["a"] * queries.LOG_TAIL)
            self.assertEqual(result["main"]["sha"], "b" * 40)
            self.assertEqual(result["main"]["contexts"][0]["status"], "failure")

    def test_pipeline_prefers_main_tip(self) -> None:
        killed = {
            "number": 5,
            "status": "killed",
            "commit": "b" * 40,
            "workflows": [
                {"children": [{"state": "killed", "id": 7, "name": "build"}]}
            ],
        }
        recent = [killed, {"number": 4, "status": "failure", "commit": "c" * 40}]
        with patch.object(
            queries,
            "read",
            side_effect=[
                {"commit": {"id": "b" * 40}},
                {"state": "failure", "statuses": []},
                recent,
                killed,
                [{"data": "YQ=="}],
            ],
        ) as read:
            result = queries.run("ci_pipeline", {})
        self.assertEqual(result["number"], 5)
        self.assertEqual(result["step"], "build")
        self.assertEqual(read.call_args_list[3].args, ("woodpecker", "/pipelines/5"))
        with patch.object(
            queries,
            "read",
            side_effect=[
                {"commit": {"id": "b" * 40}},
                {"state": "success", "statuses": []},
                [{"number": 3, "status": "success", "commit": "b" * 40}],
            ],
        ):
            result = queries.run("ci_pipeline", {})
        self.assertEqual(result["main"]["state"], "success")
        self.assertIn("No failures", result["message"])
