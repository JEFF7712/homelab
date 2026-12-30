import json
import unittest
from pathlib import Path


class AccessTest(unittest.TestCase):
    def test_owner_and_claude_only(self) -> None:
        path = (
            Path(__file__).resolve().parents[1]
            / "tofu/cloudflare-access/applications.tf.json"
        )
        apps = json.loads(path.read_text())["resource"][
            "cloudflare_zero_trust_access_application"
        ]
        app = apps["homelab_mcp"]
        self.assertEqual(
            app["destinations"], [{"type": "public", "uri": "homelab-mcp.rupan.dev"}]
        )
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
                "allowed_uris": ["https://claude.ai/api/mcp/auth_callback"],
            },
        )
