import importlib
import subprocess
import sys
import time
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
    views = importlib.import_module("views")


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
            self.assertEqual(
                read.call_args.kwargs["query"],
                '{hostname="nas-01",component="system-journal"} |= "\\"} |= \\"bad"',
            )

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
        self.assertIn("main has not failed", result["message"])

    def test_config_diff_names_missing_files(self) -> None:
        missing = urllib.error.HTTPError("", 404, "", Message(), None)
        args = {"path": "gitops/a.yaml", "ref_a": "a" * 40, "ref_b": "main"}
        with patch.object(queries, "read", side_effect=["old", missing, {}]):
            self.assertIn("+++ /dev/null", queries.run("config_diff", args))
        for effects, text in (
            ([missing, {}, missing, {}], "neither"),
            ([missing, missing], "not a commit"),
        ):
            with patch.object(queries, "read", side_effect=effects):
                with self.assertRaisesRegex(queries.BadInput, text):
                    queries.run("config_diff", args)


class ViewsTest(unittest.TestCase):
    def test_errors_say_what_to_change(self) -> None:
        now = int(time.time())
        for tool, args, text in (
            ("host_overview", {"host": "sam-pc"}, "k8s_get kind=nodes"),
            ("k8s_get", {"kind": "pods", "namespace": "immich"}, "private"),
            ("app_diag", {"name": "beets-nightly"}, "namespace"),
            ("app_diag", {"name": "identity"}, "private"),
            (
                "k8s_describe",
                {"kind": "nodes", "namespace": "default", "name": "x"},
                "Leave out namespace",
            ),
            ("k8s_describe", {"kind": "pods", "name": "x"}, "needs its namespace"),
            ("logs", {"since": now - 60}, "host or namespace"),
            ("logs", {"since": now - 90000, "namespace": "media"}, "24 hours"),
            ("alert_rule", {}, "Missing: alertname"),
        ):
            with self.assertRaisesRegex(queries.BadInput, text):
                queries.run(tool, args)

    def test_namespace_logs_leave_out_private_apps(self) -> None:
        now = int(time.time())
        stream = {
            "stream": {"pod": "beets-1-x"},
            "values": [["2000000000", "two"], ["1000000000", "one"]],
        }
        with patch.object(
            queries, "read", return_value={"data": {"result": [stream]}}
        ) as read:
            args = {"namespace": "media", "workload": "beets", "since": now - 60}
            result = queries.observe("logs", args)
        query = read.call_args.kwargs["query"]
        self.assertIn('pod=~"beets(-.*)?"', query)
        for prefix in queries.PRIVATE_PODS:
            self.assertRegex(query, f'pod!~"[^"]*{prefix}')
        self.assertEqual([e["message"] for e in result["entries"]], ["two", "one"])
        self.assertEqual(result["entries"][0]["pod"], "beets-1-x")

    def test_log_groups(self) -> None:
        rows = [
            {"time": str(n), "message": f"open /a/{n}: denied {n}"} for n in range(5)
        ] + [{"time": "9", "message": "Fatal: canceled"}]
        result = views.log_entries(rows, 10, True, False)
        self.assertEqual([g["count"] for g in result["groups"]], [5, 1])

    def test_events_merge_pods_of_one_workload(self) -> None:
        items = [
            {
                "when": str(9 - n),
                "firstTimestamp": str(3 + n),
                "reason": "Unhealthy",
                "message": f"dial 10.0.0.{n}",
                "count": 2,
                "involvedObject": {
                    "kind": "Pod",
                    "namespace": "media",
                    "name": f"sonarr-6f8d84bb79-kzt7{n}",
                },
            }
            for n in range(3)
        ]
        (group,) = views.event_groups(items)["groups"]
        self.assertEqual((group["count"], group["last"], group["first"]), (6, "9", "3"))

    def test_backup_overdue_comes_from_its_own_alert(self) -> None:
        def sample(dataset: str, value: int) -> dict:
            name = "x_backup_last_success_timestamp_seconds"
            return {
                "metric": {"__name__": name, "dataset": dataset},
                "value": [0, str(value)],
            }

        rule = {
            "name": "Stale",
            "query": "time() - x_backup_last_success_timestamp_seconds > 9",
            "alerts": [{"state": "firing", "labels": {"dataset": "old"}}],
        }
        result = views.backups([sample("new", 7200), sample("old", 0)], [rule], 10800)
        self.assertEqual([r["dataset"] for r in result["firing"]], ["old"])
        fresh = result["backups"][1]
        self.assertEqual((fresh["age_hours"], fresh["alerts"]), (1.0, {"Stale": "ok"}))

    def test_overview_reports_a_broken_source(self) -> None:
        with (
            patch.object(queries, "read", side_effect=OSError),
            patch.object(queries.hosts, "query", return_value={"health": "DEGRADED"}),
        ):
            result = queries.health_overview()
        self.assertEqual(result["problems"], {"zfs": ["DEGRADED"]})
        self.assertIn("alerts", result["could_not_check"])
        self.assertEqual(result["ok"], [])

    def test_timers_are_durations(self) -> None:
        now = time.time()
        row = {
            "next": (now + 90) * 1e6,
            "last": (now - 30) * 1e6,
            "unit": "a.timer",
            "activates": "a.service",
        }
        with patch.object(queries.hosts.subprocess, "run") as ssh:
            ssh.return_value.returncode = 0
            ssh.return_value.stdout = gateway.encode({"timers": [row]})
            (timer,) = queries.run("timers", {"host": "nas-01"})["timers"]
        self.assertAlmostEqual(timer["seconds_until_next"], 90, delta=2)
        self.assertAlmostEqual(timer["seconds_since_last"], 30, delta=2)
