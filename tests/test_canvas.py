"""Homelab side of the Canvas cache: token helper, manifests, vendored source.

The application and its tests live in JEFF7712/canvas-mcp; homelab runs a
vendored copy of a tagged release (scripts/canvas_vendor.py), so these tests
cover only what homelab owns and that the copy matches its record.
"""

import datetime as dt
import hashlib
import json
import unittest
from pathlib import Path

import yaml

from scripts import canvas_token, canvas_vendor

ROOT = Path(__file__).resolve().parents[1]
CANVAS = ROOT / "gitops/canvas"
APP = CANVAS / "app"


class TokenScriptTests(unittest.TestCase):
    def test_secret_shape(self) -> None:
        secret = json.loads(canvas_token.render_secret("abc", dt.date(2026, 12, 29)))
        self.assertEqual(
            secret["metadata"], {"name": "canvas-api-token", "namespace": "canvas"}
        )
        self.assertEqual(
            secret["stringData"], {"token": "abc", "expires": "2026-12-29"}
        )

    def test_kustomization_listing_is_idempotent(self) -> None:
        text = "kind: Kustomization\nresources:\n  - a.yaml\n  - b.yaml\n"
        once = canvas_token.list_secret(text, "canvas-api-token.sops.yaml")
        self.assertTrue(once.endswith("  - b.yaml\n  - canvas-api-token.sops.yaml\n"))
        self.assertEqual(
            canvas_token.list_secret(once, "canvas-api-token.sops.yaml"), once
        )

    def test_expiry_defaults_to_the_policy_cap(self) -> None:
        today = dt.date(2026, 11, 29)
        self.assertEqual(canvas_token.parse_expiry("", today), dt.date(2026, 12, 29))
        with self.assertRaises(ValueError):
            canvas_token.parse_expiry("2026-11-01", today)


class VendoredSourceTests(unittest.TestCase):
    """The ConfigMap code is an exact copy of a tagged canvas-mcp release."""

    def test_vendored_files_match_their_release_record(self) -> None:
        record = json.loads((CANVAS / "SOURCE.json").read_text())
        self.assertEqual(record["repository"], "JEFF7712/canvas-mcp")
        self.assertRegex(record["tag"], canvas_vendor.TAG)
        self.assertRegex(record["commit"], r"^[0-9a-f]{40}$")
        on_disk = {
            f"{folder}/{path.name}": hashlib.sha256(path.read_bytes()).hexdigest()
            for folder in ("app", "vendor")
            for path in sorted((CANVAS / folder).glob("*"))
            if path.is_file()
        }
        self.assertEqual(
            on_disk,
            {entry["path"]: entry["sha256"] for entry in record["files"]},
            "gitops/canvas/app or vendor differs from its release: change "
            "JEFF7712/canvas-mcp, tag it, then run `just canvas-vendor <tag>`",
        )

    def test_default_source_is_the_public_mirror(self) -> None:
        self.assertEqual(
            canvas_vendor.DEFAULT_SOURCE, "https://github.com/JEFF7712/canvas-mcp.git"
        )


class ManifestTests(unittest.TestCase):
    def test_configmap_ships_every_app_module(self) -> None:
        kustomization = yaml.safe_load((CANVAS / "kustomization.yaml").read_text())
        generators = {g["name"]: g for g in kustomization["configMapGenerator"]}
        shipped = {Path(f).name for f in generators["canvas-code"]["files"]}
        self.assertEqual(shipped, {p.name for p in APP.glob("*.py")})
        # Every vendored wheel is listed in the manifest with its digest.
        # Fetch entries (PDFium, too large for a ConfigMap) are downloaded by
        # the sync worker and pinned by the same digest.
        vendor = CANVAS / "vendor"
        manifest = json.loads((vendor / "manifest.json").read_text())
        vendored = [d for d in manifest if not d.get("fetch")]
        deps = {Path(f).name for f in generators["canvas-dependencies"]["files"]}
        self.assertEqual(deps, {"manifest.json"} | {d["filename"] for d in vendored})
        for dependency in vendored:
            digest = hashlib.sha256((vendor / dependency["filename"]).read_bytes())
            self.assertEqual(digest.hexdigest(), dependency["sha256"])
        for dependency in manifest:
            if dependency.get("fetch"):
                self.assertTrue(
                    dependency["url"].startswith("https://files.pythonhosted.org/")
                )
                self.assertRegex(dependency["sha256"], "^[0-9a-f]{64}$")

    def test_mcp_container_reads_the_dependency_manifest(self) -> None:
        workload = list(yaml.safe_load_all((CANVAS / "workload.yaml").read_text()))
        [deployment] = [d for d in workload if d and d["kind"] == "Deployment"]
        containers = deployment["spec"]["template"]["spec"]["containers"]
        [mcp] = [c for c in containers if c["name"] == "mcp-http"]
        mounts = {m["mountPath"]: m for m in mcp["volumeMounts"]}
        self.assertEqual(mounts["/deps"]["name"], "dependencies")
        self.assertTrue(mounts["/deps"]["readOnly"])

    def test_pod_has_no_api_access_and_only_metrics_ingress(self) -> None:
        docs = list(yaml.safe_load_all((CANVAS / "workload.yaml").read_text()))
        [deployment] = [d for d in docs if d["kind"] == "Deployment"]
        self.assertFalse(
            deployment["spec"]["template"]["spec"]["automountServiceAccountToken"]
        )
        policy = yaml.safe_load((CANVAS / "network-policy.yaml").read_text())
        metrics, mcp = policy["spec"]["ingress"]
        self.assertEqual(metrics["ports"], [{"protocol": "TCP", "port": 9464}])
        self.assertEqual(mcp["ports"], [{"protocol": "TCP", "port": 8080}])
        # The tunnel pods only: the LAN gateway shares their namespace.
        [source] = mcp["from"]
        self.assertEqual(source["podSelector"], {"matchLabels": {"app": "cloudflared"}})

    def test_http_mcp_container_cannot_write_the_cache(self) -> None:
        docs = list(yaml.safe_load_all((CANVAS / "workload.yaml").read_text()))
        [deployment] = [d for d in docs if d["kind"] == "Deployment"]
        containers = deployment["spec"]["template"]["spec"]["containers"]
        [http] = [c for c in containers if c["name"] == "mcp-http"]
        mounts = {m["name"]: m for m in http["volumeMounts"]}
        self.assertTrue(mounts["data"]["readOnly"])
        self.assertNotIn("credentials", mounts)

    def test_notifications_are_configured_explicitly(self) -> None:
        # Upstream leaves notifications off unless CANVAS_NTFY_URL is set.
        docs = list(yaml.safe_load_all((CANVAS / "workload.yaml").read_text()))
        [deployment] = [d for d in docs if d["kind"] == "Deployment"]
        [sync] = [
            c
            for c in deployment["spec"]["template"]["spec"]["containers"]
            if c["name"] == "canvas"
        ]
        env = {e["name"]: e.get("value") for e in sync["env"]}
        self.assertEqual(
            env["CANVAS_NTFY_URL"],
            "http://ntfy-ntfy.observability.svc.cluster.local/canvas",
        )


if __name__ == "__main__":
    unittest.main()
