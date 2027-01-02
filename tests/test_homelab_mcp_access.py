import json
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class AccessTest(unittest.TestCase):
    def test_owner_and_known_clients_only(self) -> None:
        path = ROOT / "tofu/cloudflare-access/applications.tf.json"
        apps = json.loads(path.read_text())["resource"][
            "cloudflare_zero_trust_access_application"
        ]
        claude = ["https://claude.ai/api/mcp/auth_callback"]
        chatgpt = [
            "https://chatgpt.com/connector_platform_oauth_redirect",
            "https://chatgpt.com/connector/oauth/*",
        ]
        self.check_app(apps["homelab_mcp"], "homelab-mcp.rupan.dev", chatgpt + claude)
        self.check_app(apps["forgejo_mcp"], "forgejo-mcp.rupan.dev", chatgpt + claude)

    def test_read_server_has_no_public_route(self) -> None:
        config = yaml.safe_load(
            (ROOT / "gitops/cloudflare/ingress-config.yaml").read_text()
        )
        routes = [
            (r.get("path"), r["service"])
            for r in yaml.safe_load(config["data"]["config.yaml"])["ingress"]
            if r.get("hostname") == "homelab-mcp.rupan.dev"
        ]
        self.assertEqual(
            routes, [("^/ops/mcp$", "http://homelab-ops.homelab-ops:8080")]
        )

    def check_app(self, app: dict, domain: str, callbacks: list[str]) -> None:
        self.assertEqual(app["destinations"], [{"type": "public", "uri": domain}])
        self.assertEqual(
            app["policies"],
            [
                {
                    "id": "${cloudflare_zero_trust_access_policy.main_rupan.id}",
                    "precedence": 1,
                }
            ],
        )
        oauth = app["oauth_configuration"]
        self.assertTrue(oauth["enabled"])
        self.assertEqual(oauth["grant"]["access_token_lifetime"], "15m")
        self.assertEqual(
            oauth["dynamic_client_registration"],
            {
                "enabled": True,
                "allow_any_on_localhost": False,
                "allow_any_on_loopback": False,
                "allowed_uris": callbacks,
            },
        )
